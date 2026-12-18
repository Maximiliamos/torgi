from __future__ import annotations

from datetime import datetime
import re
from typing import Any
from urllib.parse import urljoin, urlsplit, parse_qs

from bs4 import BeautifulSoup

from bankrotai.scraper_contracts import parse_money


ENDED_DETAIL_MARKERS = (
    "торги завершены",
    "торги не состоялись",
    "торги состоялись",
    "торги отменены",
    "лот снят с торгов",
)
ACTIVE_DETAIL_MARKERS = (
    "идут торги",
    "прием заявок",
    "приём заявок",
)


def tbankrot_detail_id(url: str) -> str | None:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in {"tbankrot.ru", "www.tbankrot.ru"}
            or parsed.path.rstrip("/") != "/item"):
        return None
    values = parse_qs(parsed.query, keep_blank_values=True).get("id", [])
    return values[0] if len(values) == 1 and re.fullmatch(r"[0-9]+", values[0]) else None


def parse_tbankrot_detail_html(html: str, page_url: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.select_one("#lot_info")
    identity_verified = False
    observed_id = None
    title = description = address = None
    cadastral_numbers: list[str] = []
    if panel is not None:
        requested = tbankrot_detail_id(page_url)
        observed = panel.get("data-id") or panel.get("data-rel")
        if not requested or str(observed) != requested:
            raise ValueError("TBankrot detail identity mismatch")
        identity_verified = True
        observed_id = f"tbankrot:{requested}"
        heading = soup.select_one(".lot_head h1")
        title = re.sub(r"^Торги\s*№\s*\d+\s*[-–—]\s*", "", heading.get_text(" ", strip=True)) if heading else None
        text_node = panel.select_one(".lot_text")
        description = text_node.get_text(" ", strip=True) if text_node else None
        address_node = panel.select_one(".lot_address_line .value")
        address = address_node.get_text(" ", strip=True) if address_node else None
        from bankrotai.extractors import extract_cadastral_numbers
        cadastral_numbers = extract_cadastral_numbers(description or "")
        soup = panel
    # A property description can quote an earlier attempt. It is not a
    # current lifecycle status or source of auction timestamps.
    structured = BeautifulSoup(str(soup), "html.parser")
    for node in structured.select(".lot_text, .recommendations, .related_lots"):
        node.decompose()
    status_node = structured.select_one(".lot_status, .lot-status, [data-lot-status]")
    page_text = (status_node or structured).get_text(" ", strip=True).casefold()
    if "торги приостановлены" in page_text:
        auction_status = "paused"
    elif any(token in page_text for token in ENDED_DETAIL_MARKERS):
        auction_status = "closed"
    elif "идут торги" in page_text:
        auction_status = "active"
    elif re.search(r"при[её]м заявок\s+(?:заверш[её]н|окончен|не производится)", page_text):
        auction_status = "unknown"
    elif any(token in page_text for token in ACTIVE_DETAIL_MARKERS):
        auction_status = "active"
    else:
        auction_status = "unknown"

    def labelled_price(selector: str, *labels: str) -> float | None:
        node = soup.select_one(selector)
        if node is not None:
            value = parse_money(node.get_text(" ", strip=True))
            if value is not None:
                return value
        for block in soup.select(".price_info > div, .price_info .price, .lot_prices > div"):
            text_value = block.get_text(" ", strip=True)
            lowered = text_value.casefold()
            if any(label in lowered for label in labels):
                return parse_money(text_value)
        return None

    def scoped_amount(*labels: str) -> float | None:
        values: set[float] = set()
        for label in soup.select(".price_info .cur_price .h6, .lot_prices .h6"):
            title_text = label.get_text(" ", strip=True).strip(" :").casefold()
            if title_text not in labels:
                continue
            row = label.parent
            if row is None or len(row.select(".h6")) != 1:
                continue
            for amount in row.select(".green, .red, .semibold, .sum"):
                value = parse_money(amount.get_text(" ", strip=True))
                if value is not None and value > 0:
                    values.add(value)
        return values.pop() if len(values) == 1 else None

    image_urls: list[str] = []
    for node in soup.select("img, [style*='background-image']"):
        candidates = [node.get(key) for key in ("data-src", "data-lazy-src", "src")]
        style = str(node.get("style") or "")
        candidates.extend(re.findall(r"url\(['\"]?([^)'\"\"]+)", style, flags=re.IGNORECASE))
        for candidate in candidates:
            if not candidate:
                continue
            url = urljoin(page_url, str(candidate).strip())
            lowered = url.casefold()
            classes = " ".join(node.get("class") or []).casefold()
            if (
                "/img/blur/" in lowered
                or "only_biz" in classes
                or not lowered.startswith(("http://", "https://"))
            ):
                continue
            if url not in image_urls:
                image_urls.append(url)

    def labelled_datetime(*labels: str) -> datetime | None:
        text_value = structured.get_text(" ", strip=True)
        joined = "|".join(re.escape(label) for label in labels)
        match = re.search(
            rf"(?:{joined})\s*[:\-]?\s*(\d{{1,2}}\.\d{{1,2}}\.\d{{2,4}})"
            r"\s+(?:в\s*)?(\d{1,2}:\d{2})\b",
            text_value,
            re.IGNORECASE,
        )
        if not match:
            return None
        raw_date = match.group(1)
        raw_time = match.group(2)
        for fmt in ("%d.%m.%y %H:%M", "%d.%m.%Y %H:%M"):
            try:
                return datetime.strptime(f"{raw_date} {raw_time}", fmt)
            except ValueError:
                pass
        return None

    return {
        "detail_identity_verified": identity_verified,
        "detail_external_id": observed_id,
        "title": title,
        "description": description,
        "address": address,
        "cadastral_numbers": cadastral_numbers,
        "start_price": labelled_price(
            ".price_info .start_price .sum",
            "начальная цена",
            "стартовая цена",
        ),
        # The provider also puts «Шаг аукциона» and «Задаток» inside
        # .cur_price. Their colors/classes do not identify price semantics.
        "current_price": scoped_amount("текущая цена"),
        "auction_step_amount": scoped_amount("шаг аукциона"),
        "deposit_amount": scoped_amount("задаток", "размер задатка"),
        "minimum_price": labelled_price(
            ".price_info .min_price .semibold",
            "минимальная цена",
        ),
        "application_start_at": labelled_datetime(
            "дата начала приема заявок", "дата начала приёма заявок", "начало приема заявок",
            "начало приёма заявок", "начало подачи заявок",
        ),
        "deposit_deadline": labelled_datetime("срок внесения задатка", "окончание внесения задатка"),
        "published_at": labelled_datetime("дата публикации", "дата размещения извещения"),
        "application_deadline": labelled_datetime(
            "дата окончания заявок",
            "дата окончания приема заявок",
            "дата окончания приёма заявок",
            "окончание приема заявок",
            "окончание приёма заявок",
            "прием заявок до",
            "приём заявок до",
        ),
        "auction_at": labelled_datetime(
            "дата проведения",
            "дата торгов",
            "начало торгов",
        ),
        "image_urls": image_urls,
        "auction_status": auction_status,
        "detail_url": page_url,
    }
