"""Source-scoped timeline, Moscow civil dates and asset address for Torgi Russia."""
from __future__ import annotations

from datetime import datetime
import re
from bs4 import BeautifulSoup
from bankrotai.torgi_russia_address import property_location


def is_public_offer(*values: object) -> bool:
    for value in values:
        if isinstance(value, dict):
            if is_public_offer(value.get("title"), value.get("name"), value.get("code")):
                return True
            continue
        if re.search(r"публичн\w*\s+предложен|public[ _-]?offer|closepublicoffer", str(value or ""), re.I):
            return True
    return False


def detail_stage_fields(data: dict) -> dict:
    value = data.get("stages")
    stages = value if isinstance(value, dict) else {}
    return {
        "application_start_at": stages.get("begin_bid_time"),
        "application_deadline": stages.get("end_bid_time"),
        "auction_at": (
            None if is_public_offer(data.get("trade_form"), data.get("trade_type"), data.get("trade_type_title"))
            else stages.get("begin_offer_time") or data.get("begin_offer_time")
        ),
        "auction_end_at": stages.get("end_offer_time"),
    }


def _is_auxiliary_lot_card(node) -> bool:
    for parent in (node, *getattr(node, "parents", ())):
        if getattr(parent, "name", None) == "noindex":
            return True
        classes = parent.get("class", []) if hasattr(parent, "get") else []
        if any(
            re.search(r"(?:recommend|similar|related|suggest|card-item)", str(value), re.I)
            for value in (classes if isinstance(classes, list) else [classes])
        ):
            return True
    return False


def collect_primary_detail_labels(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """Keep duplicate statements, so conflicts are visible rather than overwritten."""
    labels: list[tuple[str, str]] = []
    for row in soup.select(".lot-data__text"):
        if _is_auxiliary_lot_card(row):
            continue
        label_node = row.select_one("span")
        if label_node is not None:
            label = label_node.get_text(" ", strip=True).rstrip(":").casefold()
            prefix = label_node.get_text(" ", strip=True)
            value = row.get_text(" ", strip=True)
            if value.startswith(prefix):
                value = value[len(prefix):].strip()
        else:
            value = row.get_text(" ", strip=True)
            label, separator, value = value.partition(":")
            if not separator:
                continue
            label = label.strip().casefold()
            value = value.strip()
        if label and value:
            labels.append((label, value))
    labels.extend(_timeline_entries(soup))
    return labels


def collect_timeline_labels(soup: BeautifulSoup) -> dict[str, str]:
    return dict(reversed(_timeline_entries(soup)))


def _timeline_entries(soup: BeautifulSoup) -> list[tuple[str, str]]:
    labels: list[tuple[str, str]] = []
    timeline_date = re.compile(
        r"^\d{2}\.\d{2}\.\d{4}\s*,?\s*(?:в\s+)?\d{1,2}:\d{2}(?::\d{2})?(?:\s*\(МСК\))?$", re.I
    )
    lifecycle_markers = (
        "приема заявок",
        "приёма заявок",
        "подачи заявок",
        "проведения аукциона",
        "предложений о цене",
        "ценовых предложений",
        "дата торгов",
        "дата аукциона",
        "проведения торгов",
    )
    for container in soup.find_all(["div", "li"]):
        if _is_auxiliary_lot_card(container):
            continue
        paragraphs = container.find_all("p", recursive=False)
        if len(paragraphs) < 2:
            continue
        value = paragraphs[0].get_text(" ", strip=True)
        label = paragraphs[1].get_text(" ", strip=True).rstrip(":").casefold()
        if len(paragraphs) == 2 and timeline_date.fullmatch(label):
            value, label = label, value.rstrip(":").casefold()
        if (
            timeline_date.fullmatch(value)
            and any(marker in label for marker in lifecycle_markers)
        ):
            labels.append((label, value))

    return labels


def parse_detail_datetime(value: str | None) -> datetime | None:
    if not value:
        return None

    raw = str(value).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}T", raw):
        from bankrotai.business_time import to_moscow_datetime
        return to_moscow_datetime(raw)

    # Next.js payload timestamps are already expressed in source-local
    # Moscow civil time and contain no UTC offset.
    for pattern in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
    ):
        try:
            return datetime.strptime(raw, pattern)
        except ValueError:
            pass

    timed = re.fullmatch(r"(\d{2}\.\d{2}\.\d{4})\s*,?\s*(?:в\s+)?(\d{1,2}:\d{2}:\d{2})(?:\s*\(МСК\))?", raw, re.I)
    if timed:
        try:
            return datetime.strptime(" ".join(timed.groups()), "%d.%m.%Y %H:%M:%S")
        except ValueError:
            return None
    match = re.search(
        r"\d{2}\.\d{2}\.\d{4}"
        r"(?:\s*,?\s*[вВ]?\s*\d{1,2}:\d{2})?",
        raw,
    )
    if not match:
        return None

    normalized = re.sub(r",\s*", " ", match.group(0))
    normalized = re.sub(r"\s+[вВ]\s*", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()

    try:
        return datetime.strptime(normalized, "%d.%m.%Y %H:%M")
    except ValueError:
        return None  # A date without time is not proof of a midnight deadline.



def extract_detail_property_address(description: str) -> str | None:
    return property_location(description)


def catalogue_dates(item: dict) -> tuple[datetime | None, datetime | None, datetime | None]:
    # The catalogue is itself lot-scoped. Preserve explicit clocks
    # even if enrichment is skipped, delayed or unavailable.
    stage_fields = detail_stage_fields(item)
    start = parse_detail_datetime(stage_fields["application_start_at"])
    deadline = parse_detail_datetime(stage_fields["application_deadline"])
    auction = parse_detail_datetime(stage_fields["auction_at"])
    if start and deadline and start > deadline:
        start = deadline = None
    return start, deadline, auction


def catalogue_trade_form(form: object, legacy_type: object) -> str | None:
    """Prefer the explicit form over the site's market/section taxonomy."""
    if isinstance(form, str) and form.strip():
        return form.strip()[:100]
    if isinstance(legacy_type, dict):
        legacy_type = legacy_type.get("title") or legacy_type.get("name") or legacy_type.get("id")
    return str(legacy_type or "").strip() or None
