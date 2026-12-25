"""Read-only catalogue discovery across the user-selected 20 ETPs plus two extras.

A listing candidate is *not* a validated auction lot. Full source completeness,
status reconciliation and ingestion are deliberately disabled until per-site
contracts and exact detail records can be checked together on Home Windows.

Existing direct sources M-ETS and Lot-online are represented in this matrix but
are not scraped twice by this module. No third-party aggregators are queried.
"""
from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, urljoin, urlparse, urlsplit

import requests
from bs4 import BeautifulSoup

from bankrotai.services.source_access_guard import source_access_block_reason


PROPERTY_WORDS = re.compile(
    r"(?:недвижим|земельн|участок|квартир|комнат|помещени|здани|"
    r"гараж|машино.?мест|жилой дом|склад|торговый центр|сооружени|"
    r"доля в праве на|апартамент)",
    re.IGNORECASE,
)
CADASTRE = re.compile(r"(?<!\d)\d{2}:\d{1,3}:\d{5,9}:\d{1,9}(?!\d)")
TRADE_ID = re.compile(r"\b\d{3,9}-(?:ОАОФ|ОТПП|ЗТПП|ОКОФ|ОКЗФ)\b", re.IGNORECASE)
LOT_SECTIONS = re.compile(r"Лот\s*№\s*(\d{1,5})\s*[:.\-]\s*", re.IGNORECASE)
DECIMAL = re.compile(r"^\s*(\d[\d \u00a0\u202f]*)(?:[.,](\d{1,2}))?\s*$")
MARKERS = frozenset({"published", "active", "closed", "unknown"})
MAX_RESPONSE_BYTES = 2_000_000


@dataclass(frozen=True, slots=True)
class EtpProfile:
    source_id: str
    name: str
    catalogue_url: str
    strategy: str
    note: str = ""


# Precise starting URLs are provider-owned. Some root pages do not expose a
# catalogue; these profiles have explicit unsupported strategy (not fake data).
PROFILES: tuple[EtpProfile, ...] = (
    EtpProfile("m-ets.ru", "МЭТС",
               "https://m-ets.ru/search?q=eyJzZWFyY2hfY2F0ZWdvcnkiOiIzNiwzNCwzOSwzNywzOCwyOCw0MSJ9",
               "existing",
               "Official canonical m-ets.ru detail corrected; search HTML not yet verified "
               "(two supplied files were homepage snapshots); no pagination or archival"),
    EtpProfile("lot-online.ru", "РАД / Lot-online", "https://lot-online.ru/", "existing",
               "Already in nationwide ingestion; do not double-count"),
    EtpProfile("cdtrf.ru", "Центр дистанционных торгов",
               "https://torgi.cdtrf.ru/", "cdtrf_cards",
               "SSR catalogue + Nuxt detail parser; pagination JS/API not yet verified"),
    EtpProfile("nistp.ru", "Новые информационные сервисы",
               "https://nistp.ru/?lot_description=&trade_number=&lot_number=&trade_org=&arbitr_info=&debtor_info=&app_start_from=&app_start_to=&app_end_from=&app_end_to=&view_type=lot&pagenum=",
               "nistp_lot_rows",
               "Browser-confirmed GET lot-mode rows (not trade-mode procedures)"),
    EtpProfile("alfalot.ru", "Альфалот",
               "https://etp.alfalot.ru/app/LotList/page?LotList.pageNum.lots=0&lotFilterState.activeFilter=SUPCOMING&lotFilterType.activeFilter=SSALE",
               "alfalot_lots", "Public upcoming-sale lots; current/paused require separate pages"),
    EtpProfile("rts-tender.ru", "РТС-тендер (имущественные торги)",
               "https://it2.rts-tender.ru/v2/grid/trades/all", "rts_grid_cards",
               "Public Angular lot cards; mix arrest, nonstationary rights and other sections; "
               "lot details in rts_property_public.py, API/pagination unverified"),
    EtpProfile("roseltorg.ru", "Росэлторг / 178-ФЗ",
               "https://178fz.roseltorg.ru/", "research",
               "Confirmed public privatization section; find accessible sale listings"),
    EtpProfile("sberbank-ast.ru", "Сбербанк-АСТ — продажа имущества",
               "https://www.sberbank-ast.ru/ESGoodsList.html", "research",
               "Verified UTP PurchaseView details; bankruptcy landing navigates to ESGoodsList "
               "with a browser localStorage sourceTerm filter, not a verified HTTP listing"),
    EtpProfile("fabrikant.ru", "Фабрикант",
               "https://www.fabrikant.ru/procedure/search/sales?section_ids%5B%5D=6",
               "links", "Public bankruptcy-sale search; candidate extraction remains conservative"),
    EtpProfile("arbbitlot.ru", "АРБбитЛот", "https://torgi.arbbitlot.ru/", "links",
               "Public auctions/view pages; listing routes require confirmation"),
    EtpProfile("etpu.ru", "Уральская ЭТП", "https://bankrupt.etpu.ru/public/purchases-all/", "table_lots",
               "Public per-lot table"),
    EtpProfile("sistematorg.com", "Система Торг", "https://sistematorg.com/tradelist.php", "trade_rows",
               "Public trade table containing embedded numbered lots"),
    EtpProfile("centerr.ru", "Центр реализации", "https://bankrupt.centerr.ru/public/purchases-all/", "table_lots",
               "Public per-lot table"),
    EtpProfile("aukcioncenter.ru", "Аукцион-центр", "https://aukcioncenter.ru/etp/trade/list.html?show=current", "trade_rows",
               "Public trade table; confirm detail URLs"),
    EtpProfile("etp-profit.ru", "Профит",
               "https://old.etp-profit.ru/etp/trade/list.html?procurementMethod=any"
               "&processStatus=BID_SUBMISSION&eventSubmit_doList=%CF%EE%E8%F1%EA", "trade_rows",
               "Legacy public trade list filtered to bid submission"),
    EtpProfile("ausib.ru", "Аукционы Сибири", "https://ausib.ru/", "research",
               "Public catalogue route not yet established"),
    EtpProfile("vertrades.ru", "Вердиктъ", "https://arest.vertrades.ru/bidding",
               "verdict_lots", "Public property/asset arrest auction table; bankruptcy is a separate section"),
    EtpProfile("utender.ru", "uTender", "https://utender.ru/", "research",
               "Public catalogue route not yet established"),
    EtpProfile("rus-on.ru", "RUSSIA OnLine", "https://rus-on.ru/bankrot/trade_list.php", "trade_rows",
               "Public bankruptcy trade register"),
    EtpProfile("akosta.info", "А-КОСТА", "https://www.akosta.info/akosta/lots.xhtml", "research",
               "Use the dedicated public JSF acceptance catalogue connector"),
    EtpProfile("electro-torgi.ru", "Electro-torgi", "https://bankrotstvo.electro-torgi.ru/", "research",
               "Confirm current public trade list route"),
    EtpProfile("zakazrf.ru", "ЗаказРФ (банкротство)", "https://bankrot.zakazrf.ru/public/purchases-all/", "table_lots",
               "Public per-lot table"),
    EtpProfile("utpl.ru", "Объединённая торговая площадка", "https://bankrupt.utpl.ru/public/purchases-all/", "table_lots",
               "Public per-lot table"),
)
PROFILE_BY_ID = {p.source_id: p for p in PROFILES}


class EtpCatalogError(ValueError):
    """Provider page does not prove a safe source observation."""


def safe_url(profile: EtpProfile, href: str) -> str:
    """Resolve on the provider's *exact* host, disallow host/path bypasses."""
    base = urlsplit(profile.catalogue_url)
    absolute = urljoin(profile.catalogue_url, href.strip())
    parsed = urlsplit(absolute)
    if (parsed.scheme != "https" or parsed.hostname != base.hostname
            or parsed.port is not None or parsed.username or parsed.password
            or parsed.fragment or not parsed.path.startswith("/")):
        raise EtpCatalogError("External or non-HTTPS source link is not allowed")
    return absolute


def _clean(text: str, max_len: int = 700) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:max_len]


def _money(text: str) -> float | None:
    match = DECIMAL.fullmatch(text.strip())
    if not match:
        return None
    value = float(re.sub(r"[\s\u00a0\u202f]", "", match.group(1))
                  + ("." + match.group(2) if match.group(2) else ""))
    return value if value > 0 else None


def _candidate(profile: EtpProfile, *, trade: str, lot: str, title: str,
               url: str, price: float | None, status: str) -> dict:
    if not trade or not lot or not PROPERTY_WORDS.search(title):
        raise EtpCatalogError("Missing trade/lot identity or not property")
    canonical = safe_url(profile, url)
    match = CADASTRE.search(title)
    return {
        "source": profile.source_id,
        "external_id": f"{trade}:{lot}",
        "trade": trade,
        "lot": lot,
        "title": _clean(title),
        "catalogue_detail_link": canonical,
        "cadastral_number": match.group(0) if match else None,
        "listing_price_rub": price,
        "source_status_text": _clean(status, 80),
        "evidence": "public_catalogue_only",
        "verified_detail": False,
        "ready_for_ingestion": False,
    }


def _first_provider_link(profile: EtpProfile, cells: list) -> str:
    for cell in cells:
        for anchor in cell.select("a[href]"):
            try:
                return safe_url(profile, anchor["href"])
            except (EtpCatalogError, ValueError):
                continue
    raise EtpCatalogError("No first-party detail link in source row")


def _parse_lot_tables(profile: EtpProfile, soup: BeautifulSoup, limit: int) -> list[dict]:
    items = []
    for tr in soup.select("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 9:
            continue
        trade = _clean(cells[0].get_text(" ", strip=True))
        lot = _clean(cells[2].get_text(" ", strip=True))
        title = _clean(cells[3].get_text(" ", strip=True))
        if not re.fullmatch(r"\d{4,12}", trade) or not re.fullmatch(r"\d{1,5}", lot):
            continue
        try:
            link = _first_provider_link(profile, cells[3:4] + cells[:3])
            items.append(_candidate(
                profile, trade=trade, lot=lot, title=title, url=link,
                price=_money(cells[4].get_text(" ", strip=True)),
                status=cells[8].get_text(" ", strip=True),
            ))
        except EtpCatalogError:
            continue
        if len(items) >= limit:
            break
    return items


def _parse_nistp_lot_rows(profile: EtpProfile, soup: BeautifulSoup, limit: int) -> list[dict]:
    """NISTP view_type=lot: one asset per 7-column public catalogue row.

    The trade URL may repeat across many rows. Its lot number is part of the
    stable identity; price and status come from columns 4 and 7 of *that row*.
    """
    items: list[dict] = []
    for observed in _nistp_lot_observations(profile, soup, limit=limit):
        if not observed["is_property"]:
            continue
        items.append(_candidate(
            profile,
            trade=observed["trade"],
            lot=observed["lot"],
            title=observed["title"],
            url=observed["catalogue_detail_link"],
            price=observed["listing_price_rub"],
            status=observed["source_status_text"],
        ))
    return items


def _nistp_lot_observations(
    profile: EtpProfile, soup: BeautifulSoup, *, limit: int,
) -> list[dict]:
    """Return every structurally valid NISTP lot row, including non-property assets."""
    items: list[dict] = []
    for tr in soup.select("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) != 7:
            continue
        trade = _clean(cells[0].get_text(" ", strip=True))
        if not TRADE_ID.fullmatch(trade):
            continue
        asset_text = _clean(cells[2].get_text(" ", strip=True), 6000)
        parts = list(LOT_SECTIONS.finditer(asset_text))
        if len(parts) != 1:
            continue
        title = asset_text[parts[0].end():]
        try:
            url = _first_provider_link(profile, cells[:3])
            provider_ids = parse_qs(urlparse(url).query).get("trade_nid", [])
            if len(provider_ids) != 1 or not re.fullmatch(r"[1-9]\d{0,11}", provider_ids[0]):
                continue
            lot = parts[0].group(1)
            items.append({
                "source": profile.source_id,
                "external_id": f"{trade}:{lot}",
                "provider_external_id": f"{profile.source_id}:{provider_ids[0]}:{lot}",
                "provider_id": provider_ids[0],
                "trade": trade,
                "lot": lot,
                "title": _clean(title),
                "catalogue_detail_link": url,
                "listing_price_rub": _money(cells[3].get_text(" ", strip=True)),
                "source_status_text": _clean(cells[6].get_text(" ", strip=True), 80),
                "is_property": bool(PROPERTY_WORDS.search(title)),
            })
        except EtpCatalogError:
            continue
        if len(items) >= limit:
            break
    return items


def parse_nistp_lot_observations(
    profile: EtpProfile, html: str, *, limit: int = 100,
) -> list[dict]:
    """Public structural observations used to prove pagination without ingesting vehicles."""
    if profile.source_id != "nistp.ru" or profile.strategy != "nistp_lot_rows":
        raise EtpCatalogError("NISTP lot observations require the NISTP profile")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be 1..100")
    return _nistp_lot_observations(
        profile, BeautifulSoup(html, "html.parser"), limit=limit,
    )


def _parse_trade_tables(profile: EtpProfile, soup: BeautifulSoup, limit: int) -> list[dict]:
    items = []
    for tr in soup.select("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 3:
            continue
        text = _clean(tr.get_text(" ", strip=True), 12_000)
        match = TRADE_ID.search(text)
        if not match:
            continue
        pieces = list(LOT_SECTIONS.finditer(text))
        if not pieces:
            continue
        try:
            link = _first_provider_link(profile, cells)
        except EtpCatalogError:
            continue
        for index, part in enumerate(pieces):
            end = pieces[index + 1].start() if index + 1 < len(pieces) else len(text)
            title = text[part.end():end]
            try:
                items.append(_candidate(
                    profile, trade=match.group(0), lot=part.group(1), title=title,
                    url=link, price=None, status="unknown",
                ))
            except EtpCatalogError:
                continue
            if len(items) >= limit:
                return items
    return items


def _parse_provider_links(profile: EtpProfile, soup: BeautifulSoup, limit: int) -> list[dict]:
    """Conservative candidates only when an explicit trade/lot ID is visible."""
    items = []
    for anchor in soup.select("a[href]"):
        text = _clean(anchor.get_text(" ", strip=True))
        match_trade = TRADE_ID.search(text)
        match_lot = LOT_SECTIONS.search(text)
        if not match_trade or not match_lot:
            continue
        try:
            items.append(_candidate(
                profile, trade=match_trade.group(0), lot=match_lot.group(1),
                title=text[match_lot.end():], url=anchor["href"],
                price=None, status="unknown",
            ))
        except EtpCatalogError:
            continue
        if len(items) >= limit:
            break
    return items



ALFALOT_ID = re.compile(r"(?P<trade>[0-9A-Z/]{7,30})\.lot(?P<lot>\d{1,5})(?:\.lot\d{1,5})?", re.IGNORECASE)



def _parse_verdict_lots(profile: EtpProfile, soup: BeautifulSoup, limit: int) -> list[dict]:
    """Public arrest-asset register: [trade, lot, debtor, asset, price, ..., status]."""
    items = []
    for tr in soup.select("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 10:
            continue
        trade = _clean(cells[0].get_text(" ", strip=True))
        lot = _clean(cells[1].get_text(" ", strip=True))
        title = _clean(cells[3].get_text(" ", strip=True))
        if not re.fullmatch(r"\d{3,14}", trade) or not re.fullmatch(r"\d{1,5}", lot):
            continue
        try:
            link = _first_provider_link(profile, cells[3:4] + cells[:2])
            items.append(_candidate(
                profile, trade=trade, lot=lot, title=title,
                url=link, price=_money(cells[4].get_text(" ", strip=True)),
                status=cells[-1].get_text(" ", strip=True),
            ))
        except EtpCatalogError:
            continue
        if len(items) >= limit:
            break
    return items


def _parse_alfalot_lots(profile: EtpProfile, soup: BeautifulSoup, limit: int) -> list[dict]:
    """Parse official upcoming-sales listing; no assumption about full coverage."""
    items = []
    for tr in soup.select("tr"):
        description = _clean(tr.get_text(" ", strip=True), 4500)
        identity = ALFALOT_ID.search(description)
        if not identity or not PROPERTY_WORDS.search(description):
            continue
        card_url = None
        for link in tr.select("a[href]"):
            href = str(link["href"])
            if "/LotCard/page" not in href or "LotCard.lotEntity=" not in href:
                continue
            try:
                card_url = safe_url(profile, href)
            except EtpCatalogError:
                continue
            break
        if not card_url:
            continue
        try:
            items.append(_candidate(
                profile, trade=identity.group("trade"), lot=identity.group("lot"),
                title=description[identity.end():], url=card_url,
                price=None, status="unknown",
            ))
        except EtpCatalogError:
            continue
        if len(items) >= limit:
            break
    return items


def parse_catalogue(profile: EtpProfile, html: str, *, limit: int = 30) -> list[dict]:
    if profile.strategy not in {"trade_rows", "nistp_lot_rows", "table_lots", "links", "alfalot_lots", "verdict_lots", "cdtrf_cards", "rts_grid_cards"}:
        raise EtpCatalogError("No verified HTML extractor for this source")
    if not 1 <= limit <= 100:
        raise ValueError("limit must be 1..100")
    soup = BeautifulSoup(html, "html.parser")
    if profile.strategy == "cdtrf_cards":
        from bankrotai.connectors.registry.cdtrf_public import parse_catalogue as parse_cdtrf

        # Each catalog card is an observation about a trade, not a proven lot.
        # Stable trade_lot_id is only available after Nuxt detail decoding.
        source = parse_cdtrf(html, limit=limit)
        return [
            {
                "source": profile.source_id,
                "trade": item["trade_id"],
                "lot": None,
                "external_id": None,
                "title": item["title"],
                "catalogue_detail_link": item["detail_url"],
                "listing_price_rub": item["initial_price_rub"],
                "source_status_text": item["source_status_text"],
                "evidence": "cdtrf_catalogue_trade_not_lot",
                "verified_detail": False,
                "ready_for_ingestion": False,
            }
            for item in source["page_observations"]
        ]
    if profile.strategy == "rts_grid_cards":
        from bankrotai.connectors.registry.rts_property_public import parse_grid as parse_rts

        observed = parse_rts(html, limit=limit)
        return [
            {
                "source": profile.source_id, "external_id": item["external_id"],
                "trade": item["notice_number"], "lot": item["lot_number"],
                "title": item["title"], "catalogue_detail_link": item["detail_url"],
                "listing_price_rub": item["listing_price_rub"],
                "source_status_text": item["source_status_text"],
                "regulation": item["regulation"],
                "notice_url": item["notice_url"],
                "evidence": "rts_saved_angular_grid_unverified_detail",
                "verified_detail": False, "ready_for_ingestion": False,
            }
            for item in observed["property_candidates"]
        ]
    if profile.strategy == "nistp_lot_rows":
        rows = _parse_nistp_lot_rows(profile, soup, limit)
    elif profile.strategy == "table_lots":
        rows = _parse_lot_tables(profile, soup, limit)
    elif profile.strategy == "alfalot_lots":
        rows = _parse_alfalot_lots(profile, soup, limit)
    elif profile.strategy == "verdict_lots":
        rows = _parse_verdict_lots(profile, soup, limit)
    elif profile.strategy == "trade_rows":
        rows = _parse_trade_tables(profile, soup, limit)
    else:
        rows = _parse_provider_links(profile, soup, limit)
    unique: dict[str, dict] = {}
    for item in rows:
        original = unique.get(item["external_id"])
        if profile.strategy == "nistp_lot_rows" and original is not None and any(
            original.get(field) != item.get(field)
            for field in ("listing_price_rub", "cadastral_number", "source_status_text")
        ):
            raise EtpCatalogError("NISTP conflicting catalogue rows for one trade/lot ID")
        unique.setdefault(item["external_id"], item)
    return list(unique.values())[:limit]


def fetch_catalogue(profile: EtpProfile, *, session: requests.Session,
                    timeout: tuple[int, int] = (5, 20)) -> str:
    """Exactly one provider-owned HTTPS page, no redirects and no auth."""
    if profile.source_id == "electro-torgi.ru":
        raise EtpCatalogError("Electro source requires the separately authorized quota-controlled browser")
    safe_url(profile, profile.catalogue_url)
    response = session.get(
        profile.catalogue_url, timeout=timeout,
        headers={"User-Agent": "TORGI-direct-etp-catalogue-pilot/0.1",
                 "Accept": "text/html"},
        allow_redirects=False,
    )
    if response.status_code in (401, 403, 429):
        raise EtpCatalogError(f"HTTP {response.status_code}: access/rate limit; stop")
    if response.status_code in (301, 302, 303, 307, 308):
        raise EtpCatalogError("Site redirect requires approved canonical URL")
    response.raise_for_status()
    if "text/html" not in response.headers.get("Content-Type", "").lower():
        raise EtpCatalogError("Expected a public HTML catalogue")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise EtpCatalogError("Public response exceeded 2 MB")
    if profile.source_id == "etp-profit.ru":
        selected = BeautifulSoup(response.content, "html.parser").select(
            'select[name="processStatus"] option[selected]'
        )
        if len(selected) != 1 or selected[0].get("value") != "BID_SUBMISSION":
            raise EtpCatalogError("Legacy Profit catalogue lost its acceptance filter")
    return response.text


def batch_probe(*, session: requests.Session, ids: tuple[str, ...] | None = None,
                limit: int = 30, delay_seconds: float = 1.0,
                access_guard=None) -> dict:
    """One guarded GET per candidate site, one combined review matrix; no raw HTML stored."""
    guard = access_guard or source_access_block_reason
    if not 1 <= limit <= 100 or delay_seconds < 0.5:
        raise ValueError("Unsafe batch probe limits")
    requested = ids or tuple(PROFILE_BY_ID)
    if len(set(requested)) != len(requested) or any(x not in PROFILE_BY_ID for x in requested):
        raise ValueError("Unknown or duplicate source ID")
    results: list[dict[str, object]] = []
    for index, sid in enumerate(requested):
        p = PROFILE_BY_ID[sid]
        if index:
            time.sleep(delay_seconds)
        if p.strategy == "existing":
            results.append({
                "source": sid, "status": "existing_connector",
                "note": p.note, "candidates": [],
            })
            continue
        if p.strategy == "research":
            results.append({
                "source": sid, "status": "needs_public_catalogue_contract",
                "catalogue_url": p.catalogue_url,
                "note": p.note, "candidates": [],
            })
            continue
        block_reason = guard(sid)
        if block_reason:
            results.append({
                "source": sid, "status": "blocked_access_gate",
                "catalogue_url": p.catalogue_url,
                "block_reason": str(block_reason)[:160], "candidates": [],
            })
            continue
        try:
            html = fetch_catalogue(p, session=session)
            candidates = parse_catalogue(p, html, limit=limit)
            results.append({
                "source": sid, "status": "candidates_unverified" if candidates else "no_matches_or_changed_html",
                "catalogue_url": p.catalogue_url,
                "note": p.note, "candidates": candidates,
            })
        except (requests.RequestException, EtpCatalogError, ValueError) as exc:
            results.append({
                "source": sid, "status": "blocked_or_parser_error",
                "catalogue_url": p.catalogue_url,
                "error_type": type(exc).__name__, "candidates": [],
            })
    return {
        "mode": "readonly_multi_etp_catalogue_pilot",
        "expected_source_count": len(PROFILES),
        "queried_source_count": len(requested),
        "source_completeness_proven": False,
        "can_reconcile_missing_or_archive": False,
        "can_publish_to_map": False,
        "database_mutations": 0,
        "sources": results,
    }
