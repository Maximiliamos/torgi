"""Vertrades (arest.vertrades.ru) fail-closed source contract.

All Vertrades-specific catalogue, pagination, identity, per-lot detail, price,
status and enrichment rules live here so the source can be reviewed without
changing shared ETP parser code. Production wiring is intentionally external.
"""
from __future__ import annotations

import asyncio
import hashlib
from bankrotai.connectors.etp_sources.pagination import page_evidence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any, TYPE_CHECKING
from urllib.parse import parse_qs, urljoin, urlparse, urlsplit

from bs4 import BeautifulSoup

from bankrotai.domain import NormalizedLot
from bankrotai.connectors.etp_sources.status_normalization import _vertrades_status

if TYPE_CHECKING:
    from bankrotai.connectors.etp_sources.common import EtpSourceProfile, HtmlEtpConnector

SOURCE_ID = "vertrades.ru"
CATALOGUE_URL = "https://arest.vertrades.ru/bidding"
DETAIL_HOST = "arest.vertrades.ru"
_MAX_HTML = 2_000_000
_MAX_CATALOGUE_PROPERTY_LOTS = 1_000
_PROPERTY = re.compile(
    r"(?:недвижим|земельн|участок|квартир|комнат|помещени|здани|"
    r"гараж|машино.?мест|жилой дом|склад|торговый центр|сооружени|"
    r"доля в праве на|апартамент)",
    re.I,
)
_CADASTRE = re.compile(r"(?<!\d)(\d{2}:\d{1,3}:\d{5,9}:\d{1,9})(?!\d)")
_DECIMAL = re.compile(r"^\s*(\d[\d \u00a0\u202f]*)(?:[.,](\d{1,2}))?\s*$")
_CATALOGUE_PRICE_TAIL = re.compile(
    r"(?P<amount>\d[\d \u00a0\u202f]*(?:[.,]\d{2}))\s*$"
)
_CATALOGUE_LOT_PREFIX = re.compile(
    r"^\s*ЛОТ\s*№?\s*\d+\s*(?:\([^)]*\))?\s*",
    re.I,
)
_TRADE = re.compile(r"^(\d{1,9})\s*[-–—]\s*(АП|АЗ)$", re.I)
_HEADER = re.compile(r"^Сведения\s+по\s+лоту\s*№\s*(\d{1,6})$", re.I)
_PROCEDURE = re.compile(
    r"идентификационный\s+номер\s*:?\s*([0-9]{1,12}\s*[-–—]\s*[А-ЯA-Z]{1,12})",
    re.I,
)
_AREA = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:кв\.?\s*м|м[²2])", re.I)
_ADDRESS = re.compile(
    r"Адрес\s*:\s*(.+?)(?=\s+(?:Начальная\s+цена|Задаток|Ограничения|"
    r"Обременения|Собственник|Продается|Продаётся)\s*:|$)",
    re.I,
)
_STATUS_LABEL = re.compile(r"^Статус\s+торгов\s+по\s+лоту\b", re.I)
_TITLE_LABEL = re.compile(
    r"^Краткие\s+сведения\s+об\s+имуществе\s*\(наименование\s+лота\)",
    re.I,
)
_DESCRIPTION_LABEL = re.compile(
    r"^[CС]ведения\s+об\s+арестованном\s+имуществе,\s*реализуемом\s+на\s+торгах",
    re.I,
)
_PRICE_LABEL = re.compile(r"^Начальная\s+цена\s+продажи\s+имущества\b", re.I)
_DEPOSIT_LABEL = re.compile(r"^Размер\s+задатка\b", re.I)
_DATE = r"(\d{2}\.\d{2}\.\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)"
_FIELD_BOUNDARY = re.compile(
    r"^(?:Валюта|Обременения|Начальная\s+цена\s+продажи\s+имущества|"
    r"Величина\s+повышения\s+начальной\s+цены|Размер\s+задатка|"
    r"Сведения\s+по\s+лоту\s*№)",
    re.I,
)

class VertradesCardError(ValueError):
    """Provider HTML does not prove the requested individual lot."""

@dataclass(frozen=True, slots=True)
class VertradesLotSection:
    external_id: str
    provider_id: str
    procedure_number: str
    lot_number: int
    title: str
    description: str
    initial_price_rub: Decimal
    status_text: str
    deposit_rub: Decimal | None
    address: str | None
    cadastral_number: str | None
    area_sqm: float | None
    application_start_at: datetime | None
    application_deadline: datetime | None
    auction_at: datetime | None

def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def _soup(html: str | bytes) -> BeautifulSoup:
    """Decode legacy provider HTML without trusting a stale charset declaration."""
    if isinstance(html, bytes):
        try:
            decoded = html.decode("utf-8")
        except UnicodeDecodeError:
            probe = BeautifulSoup(html, "html.parser")
            decoded = html.decode(probe.original_encoding or "windows-1251", errors="replace")
        return BeautifulSoup(decoded, "html.parser")
    return BeautifulSoup(html, "html.parser")


def _safe_url(href: str) -> str:
    absolute = urljoin(CATALOGUE_URL, href.strip())
    parsed = urlsplit(absolute)
    if (
        parsed.scheme != "https"
        or parsed.hostname != DETAIL_HOST
        or parsed.port is not None
        or parsed.username
        or parsed.password
        or parsed.fragment
        or not parsed.path.startswith("/")
    ):
        raise VertradesCardError("external_or_unsafe_provider_url")
    return absolute


def _safe_catalogue_lot_url(href: str, *, lot_number: int) -> tuple[str, str]:
    absolute = urljoin(CATALOGUE_URL, href.strip())
    parsed = urlsplit(absolute)
    expected_fragment = f"lot-{lot_number}"
    if (
        parsed.scheme != "https"
        or parsed.hostname != DETAIL_HOST
        or parsed.port is not None
        or parsed.username
        or parsed.password
        or parsed.path != "/showTrades"
        or parsed.fragment != expected_fragment
    ):
        raise VertradesCardError("invalid_catalogue_lot_url")
    canonical = parsed._replace(fragment="").geturl()
    return canonical, _provider_id(canonical)

def _catalogue_money(value: str) -> float | None:
    match = _DECIMAL.fullmatch(value.strip())
    if not match:
        return None
    raw = re.sub(r"[\s\u00a0\u202f]", "", match.group(1))
    if match.group(2):
        raw += "." + match.group(2)
    try:
        amount = float(raw)
    except ValueError:
        return None
    return amount if 0 < amount < 1e15 else None

def _catalogue_title_and_price(value: str) -> tuple[str, float]:
    text = _clean(value)
    match = _CATALOGUE_PRICE_TAIL.search(text)
    if not match:
        raise VertradesCardError("missing_or_invalid_catalogue_initial_price")
    price = _catalogue_money(match.group("amount"))
    if price is None:
        raise VertradesCardError("missing_or_invalid_catalogue_initial_price")
    title = _clean(_CATALOGUE_LOT_PREFIX.sub("", text[:match.start()]))
    if not title:
        raise VertradesCardError("missing_catalogue_lot_title")
    return title, price


def _catalogue_datetime(value: str) -> datetime | None:
    text = _clean(value)
    if not text:
        return None
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise VertradesCardError("invalid_catalogue_datetime")


def _provider_id(detail_url: str) -> str:
    parsed = urlparse(detail_url)
    values = parse_qs(parsed.query).get("id", [])
    if (
        parsed.scheme != "https"
        or parsed.hostname != DETAIL_HOST
        or parsed.path != "/showTrades"
        or len(values) != 1
        or not re.fullmatch(r"[1-9]\d{0,11}", values[0])
    ):
        raise VertradesCardError("invalid_shared_procedure_detail_url")
    return values[0]


def catalogue_page_url(page: int) -> str:
    if page < 1:
        raise ValueError("Vertrades page must be >= 1")
    return CATALOGUE_URL if page == 1 else f"{CATALOGUE_URL}?page={page}"


def has_next_catalogue_page(html: str | bytes, page: int) -> bool:
    """Treat only a same-origin explicit page+1 control as proof of continuation."""
    if page < 1:
        raise ValueError("Vertrades page must be >= 1")
    soup = _soup(html)
    for anchor in soup.select("a[href]"):
        try:
            url = _safe_url(str(anchor.get("href") or ""))
        except VertradesCardError:
            continue
        parsed = urlparse(url)
        if parsed.path != "/bidding":
            continue
        values = parse_qs(parsed.query).get("page", [])
        expected = str(page + 1)
        if values == [expected] or values == [str(page), expected]:
            return True
    return False


def parse_filter_form_contract(html: str | bytes) -> dict[str, object]:
    """Return structural form metadata only; never field values."""
    soup = _soup(html)
    candidates = []
    for form in soup.find_all("form"):
        text = " ".join(form.stripped_strings).lower()
        if "№ торгов" in text or "наименование лота" in text:
            candidates.append(form)
    if len(candidates) != 1:
        raise VertradesCardError("catalogue_filter_form_missing_or_ambiguous")
    form = candidates[0]
    method = str(form.get("method") or "get").strip().lower()
    if method not in {"get", "post"}:
        raise VertradesCardError("catalogue_filter_form_method_unexpected")
    action = _safe_url(str(form.get("action") or "/bidding"))
    parsed = urlparse(action)
    if parsed.path != "/bidding":
        raise VertradesCardError("catalogue_filter_form_action_unexpected")
    names = sorted({
        str(node.get("name")).strip()
        for node in form.select("[name]")
        if str(node.get("name") or "").strip()
    })
    if not names:
        raise VertradesCardError("catalogue_filter_form_has_no_named_fields")
    return {"method": method, "action_path": parsed.path, "field_names": names}


def catalogue_structure_summary(html: str | bytes) -> dict[str, int]:
    """Return non-sensitive structural counts for fail-closed live diagnostics."""
    soup = _soup(html)
    summary = {
        "table_rows": 0,
        "rows_with_10_cells": 0,
        "div_procedure_rows": 0,
        "div_asset_lot_rows": 0,
        "div_status_rows": 0,
        "trade_code_rows": 0,
        "numeric_lot_rows": 0,
        "property_text_rows": 0,
        "show_trades_id_rows": 0,
    }

    for tr in soup.select("tr"):
        summary["table_rows"] += 1
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 10:
            continue
        summary["rows_with_10_cells"] += 1
        trade_text = _clean(cells[0].get_text(" ", strip=True))
        lot_text = _clean(cells[1].get_text(" ", strip=True))
        title = _clean(cells[3].get_text(" ", strip=True))
        if _TRADE.fullmatch(trade_text):
            summary["trade_code_rows"] += 1
        if re.fullmatch(r"[1-9]\d{0,4}", lot_text):
            summary["numeric_lot_rows"] += 1
        if _PROPERTY.search(title):
            summary["property_text_rows"] += 1
        links = (
            cells[3].select("a[href]")
            + cells[0].select("a[href]")
            + cells[1].select("a[href]")
        )
        if any(
            _is_vertrades_detail_href(str(anchor.get("href") or ""))
            for anchor in links
        ):
            summary["show_trades_id_rows"] += 1

    for procedure in soup.select("div.row"):
        trade_node = procedure.find("p", class_="contests_num", recursive=False)
        if trade_node is None:
            continue
        rows_groups = procedure.find_all("div", class_="rows_lot", recursive=False)
        if len(rows_groups) != 2:
            continue
        summary["div_procedure_rows"] += 1
        if _TRADE.fullmatch(_clean(trade_node.get_text(" ", strip=True))):
            summary["trade_code_rows"] += 1

        asset_rows = rows_groups[0].find_all("div", class_="row_lot", recursive=False)
        status_rows = rows_groups[1].find_all("div", class_="row_lot", recursive=False)
        summary["div_asset_lot_rows"] += len(asset_rows)
        summary["div_status_rows"] += len(status_rows)

        for lot_row in asset_rows:
            number_node = lot_row.find("p", class_="contests-lot-number", recursive=False)
            asset_node = lot_row.find("p", class_="contests_lot", recursive=False)
            if number_node is not None and re.fullmatch(
                r"[1-9]\d{0,4}", _clean(number_node.get_text(" ", strip=True))
            ):
                summary["numeric_lot_rows"] += 1
            if asset_node is None:
                continue
            asset_text = _clean(asset_node.get_text(" ", strip=True))
            try:
                title, _ = _catalogue_title_and_price(asset_text)
            except VertradesCardError:
                title = asset_text
            if _PROPERTY.search(title):
                summary["property_text_rows"] += 1
            if any(
                _is_vertrades_detail_href(str(anchor.get("href") or ""))
                for anchor in asset_node.select("a[href]")
            ):
                summary["show_trades_id_rows"] += 1

    return summary


def _is_vertrades_detail_href(href: str) -> bool:
    absolute = urljoin(CATALOGUE_URL, href.strip())
    parsed = urlsplit(absolute)
    if parsed.fragment and not re.fullmatch(r"lot-[1-9]\d{0,4}", parsed.fragment):
        return False
    try:
        _provider_id(_safe_url(parsed._replace(fragment="").geturl()))
    except VertradesCardError:
        return False
    return True


def _parse_div_catalogue(
    soup: BeautifulSoup, *, page: int, limit: int,
) -> list[NormalizedLot]:
    from bankrotai.connectors.etp_sources.common import _category

    lots: list[NormalizedLot] = []
    seen: set[str] = set()

    procedures = []
    for row in soup.select("div.row"):
        trade_node = row.find("p", class_="contests_num", recursive=False)
        if trade_node is None:
            continue
        if trade_node.select_one("a[href*='showTrades']") is None:
            if any(_PROPERTY.search(node.get_text(" ", strip=True)) for node in row.select(".contests_lot")):
                raise VertradesCardError("missing_div_procedure_url_for_property")
            continue
        procedures.append(row)
    if not procedures:
        return []

    for procedure in procedures:
        trade_node = procedure.find("p", class_="contests_num", recursive=False)
        assert trade_node is not None
        trade_text = _clean(trade_node.get_text(" ", strip=True))
        trade_match = _TRADE.fullmatch(trade_text)
        if not trade_match:
            raise VertradesCardError("invalid_div_catalogue_trade_identity")
        trade = f"{trade_match.group(1)}-{trade_match.group(2).upper()}"

        procedure_urls: list[tuple[str, str]] = []
        for anchor in trade_node.select("a[href]"):
            try:
                url = _safe_url(str(anchor.get("href") or ""))
                provider = _provider_id(url)
            except VertradesCardError:
                continue
            procedure_urls.append((url, provider))
        if len(procedure_urls) != 1:
            raise VertradesCardError("missing_or_ambiguous_div_procedure_url")
        procedure_url, procedure_provider = procedure_urls[0]

        rows_groups = procedure.find_all("div", class_="rows_lot", recursive=False)
        if len(rows_groups) != 2:
            raise VertradesCardError("div_catalogue_rows_lot_contract_changed")

        asset_rows = rows_groups[0].find_all("div", class_="row_lot", recursive=False)
        status_rows = rows_groups[1].find_all("div", class_="row_lot", recursive=False)
        if not asset_rows or len(asset_rows) != len(status_rows):
            raise VertradesCardError("div_catalogue_asset_status_alignment_failed")

        for asset_row, status_row in zip(asset_rows, status_rows, strict=True):
            number_node = asset_row.find(
                "p", class_="contests-lot-number", recursive=False
            )
            asset_node = asset_row.find("p", class_="contests_lot", recursive=False)
            status_node = status_row.find("p", class_="contests-status", recursive=False)
            start_nodes = status_row.find_all(
                "p", class_="contests_start", recursive=False
            )
            auction_node = status_row.find(
                "p", class_="contests_start-date", recursive=False
            )
            if (
                number_node is None
                or asset_node is None
                or status_node is None
                or len(start_nodes) != 2
                or auction_node is None
            ):
                raise VertradesCardError("div_catalogue_lot_shape_changed")

            lot_text = _clean(number_node.get_text(" ", strip=True))
            if not re.fullmatch(r"[1-9]\d{0,4}", lot_text):
                raise VertradesCardError("invalid_div_catalogue_lot_number")
            lot_number = int(lot_text)

            asset_text = _clean(asset_node.get_text(" ", strip=True))
            if not _PROPERTY.search(asset_text):
                continue
            from bankrotai.connectors.etp_sources.vertrades_catalogue_fields import catalogue_asset_fields
            title, price = catalogue_asset_fields(asset_node)

            # Require lot identity only after the positive property gate.
            asset_urls: list[tuple[str, str]] = []
            for anchor in asset_node.select("a[href]"):
                try:
                    url, provider = _safe_catalogue_lot_url(
                        str(anchor.get("href") or ""),
                        lot_number=lot_number,
                    )
                except VertradesCardError:
                    continue
                asset_urls.append((url, provider))

            # Repeated anchors are allowed only for one unique procedure identity.
            provider_ids = {provider for _, provider in asset_urls}
            if not provider_ids:
                raise VertradesCardError("missing_div_lot_url")
            if len(provider_ids) != 1:
                raise VertradesCardError("ambiguous_div_lot_provider_identity")
            provider_id = next(iter(provider_ids))
            if provider_id != procedure_provider:
                raise VertradesCardError("div_catalogue_procedure_lot_identity_mismatch")

            # Canonical detail URL is procedure-level after lot identity proof.
            detail_url = procedure_url

            source_status = _clean(status_node.get_text(" ", strip=True))
            if not source_status:
                raise VertradesCardError("missing_div_catalogue_status")
            normalized_status = _vertrades_status(source_status)

            application_start = _catalogue_datetime(
                start_nodes[0].get_text(" ", strip=True)
            )
            application_deadline = _catalogue_datetime(
                start_nodes[1].get_text(" ", strip=True)
            )
            auction_at = _catalogue_datetime(
                auction_node.get_text(" ", strip=True)
            )

            external_id = f"{SOURCE_ID}:{provider_id}:{lot_number}"
            if external_id in seen:
                raise VertradesCardError("duplicate_individual_lot_identity_on_page")
            seen.add(external_id)

            cadastre = _CADASTRE.search(title)
            area = _AREA.search(title)
            address = _ADDRESS.search(title)

            lots.append(NormalizedLot(
                external_id=external_id,
                source="vertrades",
                source_system=SOURCE_ID,
                title=title[:500],
                description=title[:5000],
                category=_category(title),
                region_slug=None,
                region_name=None,
                address=_clean(address.group(1))[:500] if address else None,
                cadastral_number=cadastre.group(1) if cadastre else None,
                vin=None,
                area=float(area.group(1).replace(",", ".")) if area else None,
                start_price=price,
                current_price=None,
                auction_status=normalized_status,
                lot_url=detail_url,
                source_url=detail_url,
                detail_level="search",
                raw_data={
                    "listing_page": page,
                    "trade_id": trade,
                    "lot_number": str(lot_number),
                    "catalogue_source_status_text": source_status,
                    "catalogue_contract": "div_rows_lot_v2",
                    "complete_source_inventory": False,
                    "safe_for_archival": False,
                    "reconcile_missing": False,
                },
                platform_name="Вердиктъ",
                platform_code="vertrades",
                application_start_at=application_start,
                application_deadline=application_deadline,
                auction_at=auction_at,
            ))
            if len(lots) > limit:
                raise VertradesCardError("catalogue_property_rows_exceed_limit")

    return lots


def parse_catalogue_page(
    html: str | bytes, *, page: int = 1, limit: int = 100,
) -> list[NormalizedLot]:
    """Parse property rows from the mixed official arrested-property register."""
    if not 1 <= limit <= _MAX_CATALOGUE_PROPERTY_LOTS:
        raise ValueError(
            "Vertrades catalogue limit must be "
            f"1..{_MAX_CATALOGUE_PROPERTY_LOTS}"
        )
    if page < 1:
        raise ValueError("Vertrades page must be >= 1")
    soup = _soup(html)

    if soup.select_one("p.contests_num") is not None:
        return _parse_div_catalogue(soup, page=page, limit=limit)

    lots: list[NormalizedLot] = []
    seen: set[str] = set()
    for tr in soup.select("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 10:
            continue
        trade_text = _clean(cells[0].get_text(" ", strip=True))
        lot_text = _clean(cells[1].get_text(" ", strip=True))
        title = _clean(cells[3].get_text(" ", strip=True))
        trade_match = _TRADE.fullmatch(trade_text)
        if not trade_match or not re.fullmatch(r"[1-9]\d{0,4}", lot_text):
            continue
        if not _PROPERTY.search(title):
            continue
        links = (
            cells[3].select("a[href]")
            + cells[0].select("a[href]")
            + cells[1].select("a[href]")
        )
        candidates: dict[str, str] = {}
        for anchor in links:
            try:
                candidate = _safe_url(str(anchor.get("href") or ""))
                candidate_provider = _provider_id(candidate)
            except VertradesCardError:
                continue
            candidates[candidate_provider] = candidate
        if len(candidates) != 1:
            raise VertradesCardError("missing_or_ambiguous_legacy_property_identity")
        provider_id, detail_url = next(iter(candidates.items()))
        trade = f"{trade_match.group(1)}-{trade_match.group(2).upper()}"
        external_id = f"{SOURCE_ID}:{provider_id}:{int(lot_text)}"
        if external_id in seen:
            raise VertradesCardError("duplicate_individual_lot_identity_on_page")
        seen.add(external_id)
        price = _catalogue_money(cells[4].get_text(" ", strip=True))
        if price is None:
            raise VertradesCardError("missing_or_invalid_catalogue_initial_price")
        source_status = _clean(cells[-1].get_text(" ", strip=True))
        normalized_status = _vertrades_status(source_status)
        cadastre = _CADASTRE.search(title)
        from bankrotai.connectors.etp_sources.common import _category
        lots.append(NormalizedLot(
            external_id=external_id,
            source="vertrades",
            source_system=SOURCE_ID,
            title=title[:500],
            description=title[:5000],
            category=_category(title),
            region_slug=None,
            region_name=None,
            address=None,
            cadastral_number=cadastre.group(1) if cadastre else None,
            vin=None,
            area=None,
            start_price=price,
            current_price=None,
            auction_status=normalized_status,
            lot_url=detail_url,
            source_url=detail_url,
            detail_level="search",
            raw_data={
                "listing_page": page,
                "trade_id": trade,
                "lot_number": str(int(lot_text)),
                "catalogue_source_status_text": source_status,
                "catalogue_contract": "legacy_table_v1",
                "complete_source_inventory": False,
                "safe_for_archival": False,
                "reconcile_missing": False,
            },
            platform_name="Вердиктъ",
            platform_code="vertrades",
        ))
        if len(lots) > limit:
            raise VertradesCardError("catalogue_property_rows_exceed_limit")
    return lots


def _lines(html: str | bytes) -> list[str]:
    if len(html) > _MAX_HTML:
        raise VertradesCardError("vertrades_detail_page_too_large")
    soup = _soup(html)
    for node in soup(["script", "style"]):
        node.decompose()
    return [_clean(x) for x in soup.get_text("\n").splitlines() if _clean(x)]


def _one_labeled(
    lines: list[str], label: re.Pattern[str], *, required: bool,
    multiline: bool = False,
) -> str | None:
    values: list[str] = []
    for index, line in enumerate(lines):
        match = label.match(line)
        if not match:
            continue
        inline = _clean(line[match.end():].lstrip(" :-–—"))
        value = inline
        cursor = index + 1
        if not value and cursor < len(lines):
            value = lines[cursor]
            cursor += 1
        if value and multiline:
            parts = [value]
            while cursor < len(lines) and not _FIELD_BOUNDARY.match(lines[cursor]):
                parts.append(lines[cursor])
                cursor += 1
            value = _clean(" ".join(parts))
        if value:
            values.append(_clean(value))
    unique = list(dict.fromkeys(values))
    if len(unique) > 1:
        raise VertradesCardError("ambiguous_individual_lot_field")
    if not unique:
        if required:
            raise VertradesCardError("missing_individual_lot_field")
        return None
    return unique[0]


def _money(value: str | None, *, required: bool) -> Decimal | None:
    if not value:
        if required:
            raise VertradesCardError("missing_individual_lot_money")
        return None
    match = re.search(r"(?<!\d)(\d[\d\s\u00a0\u202f]*)(?:[.,](\d{1,2}))?(?!\d)", value)
    if not match:
        if required:
            raise VertradesCardError("invalid_individual_lot_money")
        return None
    whole = re.sub(r"[\s\u00a0\u202f]", "", match.group(1))
    cents = (match.group(2) or "0").ljust(2, "0")
    try:
        amount = Decimal(f"{whole}.{cents}")
    except InvalidOperation as exc:
        raise VertradesCardError("invalid_individual_lot_money") from exc
    if not amount.is_finite() or not (Decimal("0") < amount < Decimal("1e15")):
        raise VertradesCardError("invalid_individual_lot_money")
    return amount


def _datetime_after(text: str, label: str) -> datetime | None:
    match = re.search(label + r"\s*:?\s*" + _DATE, text, re.I)
    if not match:
        return None
    raw = match.group(1)
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _procedure_number(text: str) -> str:
    found = [
        re.sub(r"[-–—]", "-", _clean(m.group(1)).replace(" ", "")).upper()
        for m in _PROCEDURE.finditer(text)
    ]
    found = list(dict.fromkeys(found))
    if len(found) != 1:
        raise VertradesCardError("missing_or_ambiguous_procedure_number")
    return found[0]


def get_vertrades_lot(
    html: str | bytes, *, provider_id: str, lot_number: int,
) -> VertradesLotSection:
    if not re.fullmatch(r"[1-9]\d{0,11}", provider_id):
        raise VertradesCardError("invalid_provider_id")
    if not 1 <= lot_number <= 999_999:
        raise VertradesCardError("invalid_lot_number")

    lines = _lines(html)
    full_text = " ".join(lines)
    procedure = _procedure_number(full_text)
    headings = [
        (idx, int(match.group(1)))
        for idx, line in enumerate(lines)
        if (match := _HEADER.fullmatch(line))
    ]
    if not headings:
        raise VertradesCardError("no_numbered_lot_sections")
    counts: dict[int, int] = {}
    for _, number in headings:
        counts[number] = counts.get(number, 0) + 1
    if counts.get(lot_number, 0) != 1:
        raise VertradesCardError(
            "duplicate_requested_lot_section"
            if counts.get(lot_number, 0) > 1
            else "requested_lot_missing_in_trade_card"
        )

    target_index = next(i for i, (_, number) in enumerate(headings) if number == lot_number)
    start = headings[target_index][0]
    end = headings[target_index + 1][0] if target_index + 1 < len(headings) else len(lines)
    section = lines[start:end]

    status = _one_labeled(section, _STATUS_LABEL, required=True)
    title = _one_labeled(section, _TITLE_LABEL, required=True)
    price_text = _one_labeled(section, _PRICE_LABEL, required=True)
    assert status is not None and title is not None and price_text is not None
    description = _one_labeled(
        section, _DESCRIPTION_LABEL, required=False, multiline=True,
    ) or title
    price = _money(price_text, required=True)
    deposit = _money(_one_labeled(section, _DEPOSIT_LABEL, required=False), required=False)
    assert price is not None

    asset_text = _clean(title + " " + description)
    cadastre = _CADASTRE.search(asset_text)
    area = _AREA.search(asset_text)
    address = _ADDRESS.search(description)

    return VertradesLotSection(
        external_id=f"{SOURCE_ID}:{provider_id}:{lot_number}",
        provider_id=provider_id,
        procedure_number=procedure,
        lot_number=lot_number,
        title=title[:500],
        description=description[:5000],
        initial_price_rub=price,
        status_text=status[:120],
        deposit_rub=deposit,
        address=_clean(address.group(1))[:500] if address else None,
        cadastral_number=cadastre.group(1) if cadastre else None,
        area_sqm=float(area.group(1).replace(",", ".")) if area else None,
        application_start_at=_datetime_after(
            full_text, r"Начало\s+предоставления\s+заявок\s+на\s+участие",
        ),
        application_deadline=_datetime_after(
            full_text, r"Окончание\s+предоставления\s+заявок\s+на\s+участие",
        ),
        auction_at=_datetime_after(
            full_text, r"Начало\s+подачи\s+предложений\s+о\s+цене\s+имущества",
        ),
    )


async def fetch_vertrades_lot(
    connector: "HtmlEtpConnector", external_id: str,
) -> NormalizedLot:
    from bankrotai.connectors.etp_sources.common import (
        SourceSchemaError, _category, _safe_provider_url,
    )

    match = re.fullmatch(r"vertrades\.ru:([1-9]\d{0,11}):([1-9]\d{0,5})", external_id)
    if not match:
        raise SourceSchemaError("vertrades.ru: invalid per-lot external_id")
    provider_id, lot_text = match.groups()
    detail_url = _safe_provider_url(
        connector.profile, f"https://arest.vertrades.ru/showTrades?id={provider_id}",
    )
    response = await asyncio.to_thread(
        connector._read_request, "get", detail_url,
        timeout=connector.timeout, allow_redirects=False,
    )
    try:
        section = get_vertrades_lot(
            response.content, provider_id=provider_id, lot_number=int(lot_text),
        )
    except ValueError as exc:
        raise SourceSchemaError(f"vertrades.ru: {exc}") from exc
    if section.external_id != external_id:
        raise SourceSchemaError("vertrades.ru: fetched individual lot identity mismatch")
    normalized_status = _vertrades_status(section.status_text)
    intake_ended = bool(re.fullmatch(
        r"при[её]м\s+заявок\s+(?:заверш[её]н|окончен)", section.status_text.strip(), re.I,
    ))
    if normalized_status == "unknown" and not intake_ended:
        raise SourceSchemaError("vertrades.ru: unrecognized explicit lot status")
    return NormalizedLot(
        external_id=section.external_id,
        source="vertrades",
        source_system=SOURCE_ID,
        title=section.title,
        description=section.description,
        category=_category(section.title + " " + section.description),
        region_slug=None,
        region_name=None,
        address=section.address,
        cadastral_number=section.cadastral_number,
        vin=None,
        area=section.area_sqm,
        start_price=float(section.initial_price_rub),
        current_price=None,
        auction_status=normalized_status,
        lot_url=detail_url,
        source_url=detail_url,
        detail_level="detail",
        raw_data={
            "provider_procedure_id": section.provider_id,
            "trade_id": section.procedure_number,
            "lot_number": str(section.lot_number),
            "individual_lot_identity_verified": True,
            "detail_start_price_verified": True,
            "detail_status_verified": normalized_status != "unknown",
            "applications_closed": intake_ended,
            "lot_status_text": section.status_text,
            "detail_dates_verified": (
                section.application_deadline is not None or section.auction_at is not None
            ),
            "complete_source_inventory": False,
            "safe_for_archival": False,
            "reconcile_missing": False,
        },
        platform_name=connector.profile.platform_name,
        platform_code=connector.profile.platform_code,
        procedure_number=section.procedure_number,
        deposit_amount=float(section.deposit_rub) if section.deposit_rub is not None else None,
        application_start_at=section.application_start_at,
        application_deadline=section.application_deadline,
        auction_at=section.auction_at,
    )


async def enrich_vertrades_lot(
    connector: "HtmlEtpConnector", listing: NormalizedLot,
) -> NormalizedLot:
    from bankrotai.connectors.etp_sources.common import SourceSchemaError
    from bankrotai.connectors.etp_sources.source_specific import apply_detail

    if listing.source_system != SOURCE_ID:
        raise SourceSchemaError("vertrades.ru: cross-source listing cannot be enriched")
    detail = await fetch_vertrades_lot(connector, listing.external_id)
    listed_trade = str((listing.raw_data or {}).get("trade_id") or "")
    if listed_trade and listed_trade != detail.procedure_number:
        raise SourceSchemaError("vertrades.ru: procedure code mismatch")
    listed_lot = str((listing.raw_data or {}).get("lot_number") or "")
    if listed_lot and listed_lot != str((detail.raw_data or {}).get("lot_number") or ""):
        raise SourceSchemaError("vertrades.ru: lot number mismatch")
    if listing.cadastral_number and detail.cadastral_number:
        if listing.cadastral_number != detail.cadastral_number:
            raise SourceSchemaError("vertrades.ru: listing and detail cadastre differ")
    if listing.start_price is not None and detail.start_price is not None:
        a = Decimal(str(listing.start_price))
        b = Decimal(str(detail.start_price))
        if not a.is_finite() or not b.is_finite() or abs(a - b) > Decimal("0.01"):
            raise SourceSchemaError("vertrades.ru: listing and individual detail price differ")

    enriched = apply_detail(listing, detail, version=connector.detail_enrichment_version)
    if detail.raw_data.get("applications_closed") and enriched.auction_status != "closed":
        # Intake is over, but the result of the auction has not been published.
        enriched.auction_status = "unknown"
    enriched.deposit_amount = detail.deposit_amount
    enriched.application_start_at = detail.application_start_at
    raw = dict(enriched.raw_data or {})
    raw.update(detail.raw_data)
    raw["detail_enrichment_status"] = "success"
    raw["detail_enrichment_version"] = connector.detail_enrichment_version
    enriched.raw_data = raw
    return enriched



def connector_type(profile: "EtpSourceProfile") -> type["HtmlEtpConnector"]:
    """Build the registered Vertrades connector without modifying generic ETP rules."""
    from bankrotai.connectors.base import ConnectorHealth, ConnectorPage
    from bankrotai.connectors.etp_sources.common import (
        EtpSearchFilters,
        HtmlEtpConnector,
        SourceSchemaError,
    )

    class VertradesConnector(HtmlEtpConnector):
        detail_enrichment_version = 2
        capabilities = frozenset({
            "search", "fetch_lot", "healthcheck", "detail_enrichment",
        })

        async def search(self, filters: Any, cursor: str | None = None) -> ConnectorPage:
            normalized = (
                filters
                if isinstance(filters, EtpSearchFilters)
                else EtpSearchFilters(**(filters or {}))
            )
            page = max(1, int(cursor or normalized.page))
            response = await asyncio.to_thread(self._request, page)
            fingerprint = hashlib.sha256(response.content).hexdigest()
            if page > 1 and fingerprint in {
                value
                for number, value in self._page_fingerprints.items()
                if number < page
            }:
                raise SourceSchemaError(
                    f"{SOURCE_ID}: repeated catalogue page content at page {page}"
                )
            self._page_fingerprints[page] = fingerprint
            try:
                lots = parse_catalogue_page(
                    response.content,
                    page=page,
                    limit=_MAX_CATALOGUE_PROPERTY_LOTS,
                )
                has_next = has_next_catalogue_page(response.content, page)
            except VertradesCardError as exc:
                raise SourceSchemaError(f"{SOURCE_ID}: {exc}") from exc
            if not lots:
                raise SourceSchemaError(
                    f"{SOURCE_ID}: no property lots matched verified catalogue schema "
                    f"on page {page}"
                )
            return ConnectorPage(
                items=lots,
                next_cursor=str(page + 1) if has_next else None,
                metadata={
                "catalogue_pagination": page_evidence(SOURCE_ID, response.content, page, str(page+1) if has_next else None, None, len(lots)),
                    "source": SOURCE_ID,
                    "page": page,
                    "items_on_page": len(lots),
                    "total_items": None,
                    "complete_source_inventory": False,
                    "safe_for_archival": False,
                    "reconcile_missing": False,
                    "maturity": self.profile.status,
                    "response_url": response.url,
                },
            )

        async def fetch_lot(self, external_id: str) -> NormalizedLot:
            return await fetch_vertrades_lot(self, external_id)

        async def enrich_lot(self, lot: NormalizedLot) -> NormalizedLot:
            return await enrich_vertrades_lot(self, lot)

        async def healthcheck(self) -> ConnectorHealth:
            try:
                response = await asyncio.to_thread(self._request, 1)
                lots = parse_catalogue_page(
                    response.content,
                    page=1,
                    limit=_MAX_CATALOGUE_PROPERTY_LOTS,
                )
            except Exception as exc:
                return ConnectorHealth(
                    "degraded", str(exc), {"source": SOURCE_ID}
                )
            status = "ok" if lots else "degraded"
            return ConnectorHealth(
                status,
                f"matched {len(lots)} verified public property lots",
                {
                    "source": SOURCE_ID,
                    "detail_contract": "shared_procedure_exact_lot_section",
                    "safe_for_archival": False,
                    "reconcile_missing": False,
                    "production_enabled": False,
                },
            )

    VertradesConnector.profile = profile
    VertradesConnector.__name__ = "VertradesConnector"
    VertradesConnector.__qualname__ = "VertradesConnector"
    return VertradesConnector
