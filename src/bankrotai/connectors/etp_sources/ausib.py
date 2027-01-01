"""Read individual AUSIB lots from the public loader declared by its own page."""
from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

from bankrotai.connectors.base import ConnectorPage
from bankrotai.connectors.etp_sources.common import (
    HtmlEtpConnector, SourceAccessError, SourceSchemaError, _category, _clean, _parse_soup, parse_listing_html,
)
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address
from bankrotai.business_time import MOSCOW
from bankrotai.connectors.etp_sources.status_normalization import _status
from bankrotai.connectors.transient_http import request_with_retries

BASE = "https://ausib.ru"
LOADER = BASE + "/etp/trade/inner-view-lots.html"
_IDENTITY = re.compile(r"ausib\.ru:([1-9]\d{5,12}):([1-9]\d{0,4})")
_CLOCK = re.compile(r"\d{2}\.\d{2}\.\d{4}\s+\d{2}:\d{2}(?::\d{2})?")
_CAD = re.compile(r"(?<![\d:])\d{2}:\d{2}:\d{6,7}:\d{1,10}\b")
_LABELS = frozenset({"начало предоставления заявок на участие", "окончание предоставления заявок на участие",
    "форма проведения торгов и подачи предложений", "начало подачи предложений о цене имущества",
    "предмет торгов", "классификатор имущества", "начальная цена продажи имущества", "статус торгов"})


def _fields(node):
    fields: dict[str, str] = {}
    for row in node.select("tr"):
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) != 2 or any(c.select_one("table") for c in cells):
            continue
        key = _clean(cells[0].get_text(" ", strip=True)).casefold().replace("ё", "е").rstrip(":")
        if re.fullmatch(r"[сc]ведения об имуществе .*должника, .*описание", key):
            key = "описание имущества"
        elif key not in _LABELS:
            continue
        value = _clean(cells[1].get_text(" ", strip=True))
        if key in fields and fields[key] != value:
            raise SourceSchemaError("ausib.ru: conflicting labelled fields")
        fields[key] = value
    return fields


def _date(value):
    match = _CLOCK.fullmatch(value or "")
    if not match:
        return None
    return datetime.strptime(match.group(), "%d.%m.%Y %H:%M:%S" if match.group().count(":") == 2 else "%d.%m.%Y %H:%M")


def _price(value):
    match = re.fullmatch(r"\s*([\d\s\xa0\u202f]+(?:[,.]\d{1,2})?)\s*руб\.?\s*(?:,.*)?", value or "", re.I)
    if not match:
        raise SourceSchemaError("ausib.ru: missing or ambiguous individual initial price")
    return float(re.sub(r"\s", "", match.group(1)).replace(",", "."))


def detail_url(trade, number):
    return BASE + "/trade/view/purchase/general.html?" + urlencode({"id": trade, "lotNumber": number}) + f"#lotNumber{number}"


def _schedule(lot_table):
    schedules = []
    for table in lot_table.select("table"):
        rows = [r for r in table.select("tr") if r.find_parent("table") is table]
        if not rows:
            continue
        headers = [_clean(c.get_text(" ", strip=True)).casefold().replace("ё", "е")
                   for c in rows[0].find_all(["td", "th"], recursive=False)]
        names = ("дата начала приема заявок", "дата окончания приема заявок", "цена на периоде, руб.")
        if not all(name in headers for name in names):
            continue
        indexes = [headers.index(name) for name in names]
        periods: list[dict[str, Any]] = []
        for row in rows[1:]:
            cells = row.find_all(["td", "th"], recursive=False)
            if len(cells) != len(headers):
                raise SourceSchemaError("ausib.ru: malformed public-offer period row")
            values = [_clean(cells[i].get_text(" ", strip=True)) for i in indexes]
            start, end = _date(values[0]), _date(values[1])
            price = _price(values[2] + " руб")
            if not start or not end or start >= end or price <= 0:
                raise SourceSchemaError("ausib.ru: invalid public-offer period")
            # Explicit offsets keep the shared UTC pricing/expiry jobs from
            # shifting a Moscow boundary by three hours.
            item = {"starts_at": start.replace(tzinfo=MOSCOW).isoformat(),
                    "ends_at": end.replace(tzinfo=MOSCOW).isoformat(),
                    "price": price, "source_timezone": "Europe/Moscow", "source_currency": "RUB"}
            if periods and periods[-1]["ends_at"] > item["starts_at"]:
                raise SourceSchemaError("ausib.ru: overlapping public-offer periods")
            periods.append(item)
        schedules.append(periods)
    if len(schedules) != 1 or not schedules[0]:
        raise SourceSchemaError("ausib.ru: exact public-offer schedule is absent or ambiguous")
    return schedules[0]


def parse_lots(profile, general, fragment, *, trade, page=1, selected_number=None, observed_at=None):
    """Keep every price/status/cadastre inside its numbered lot table."""
    if not re.fullmatch(r"[1-9]\d{5,12}", str(trade)):
        raise SourceSchemaError("ausib.ru: invalid trade identity")
    main, lots = _parse_soup(general), _parse_soup(fragment)
    scripts = " ".join(s.get_text() for s in main.select("script:not([src])"))
    if not re.search(r"changeLotsPage\(\s*" + re.escape(str(trade)) + r"\s*,\s*1\s*,", scripts):
        raise SourceSchemaError("ausib.ru: general page does not bind the requested lot loader")
    if not re.search(r"время\s+московское", main.get_text(" ", strip=True), re.I):
        raise SourceSchemaError("ausib.ru: source clock is not established")
    procedure = _fields(main)
    start = _date(procedure.get("начало предоставления заявок на участие"))
    deadline = _date(procedure.get("окончание предоставления заявок на участие"))
    if start and deadline and start > deadline:
        raise SourceSchemaError("ausib.ru: inverted application interval")
    kind = procedure.get("форма проведения торгов и подачи предложений", "")
    public_offer = bool(re.search(r"публичн\w*\s+предлож", kind, re.I))
    auction = None if public_offer else _date(procedure.get("начало подачи предложений о цене имущества"))
    tables = lots.select("table[id^=lotNumber]")
    if not tables:
        raise SourceSchemaError("ausib.ru: numbered lot tables are absent")
    callbacks = re.findall(r"changeLotsPage\(\s*['\"]?(\d+)['\"]?\s*,\s*(\d+)\s*(?:,|\))", lots.decode())
    if any(t != str(trade) for t, _ in callbacks):
        raise SourceSchemaError("ausib.ru: pagination belongs to another trade")
    pages = {int(p) for _, p in callbacks}
    controls = re.findall(r"Страницы\s*:\s*\[([^\]]*)\]", lots.get_text(" ", strip=True), re.I)
    selected = lots.select(".paginatorSelectedPage")
    if selected:
        observed = selected[0].get_text(strip=True)
        if len(selected) != 1 or not re.fullmatch(r"[1-9]\d{0,3}", observed):
            raise SourceSchemaError("ausib.ru: unexpected selected individual-lot page")
        # A lotNumber lookup jumps to the owner's page. Catalogue walks must
        # still prove exactly the requested page. The numbered table and its
        # heading are independently verified below for either request.
        if selected_number is not None:
            page = int(observed)
        elif observed != str(page):
            raise SourceSchemaError("ausib.ru: unexpected selected individual-lot page")
    if len(controls) != 1 or str(page) not in re.findall(r"\b\d+\b", controls[0]):
        raise SourceSchemaError("ausib.ru: individual-lot pagination proof is absent")
    displayed_pages = {int(p) for p in re.findall(r"\b\d+\b", controls[0])}
    if any(p > page for p in displayed_pages) and page + 1 not in pages:
        raise SourceSchemaError("ausib.ru: unrecognized next-page control")
    if any(p > page + 1 for p in pages) and page + 1 not in pages:
        raise SourceSchemaError("ausib.ru: non-contiguous individual-lot pagination")
    result, seen = [], set()
    evidence = hashlib.sha256(general + b"\n" + fragment).hexdigest()
    for table in tables:
        number_match = re.fullmatch(r"lotNumber([1-9]\d{0,4})", str(table.get("id")))
        if not number_match or number_match.group(1) in seen:
            raise SourceSchemaError("ausib.ru: ambiguous individual lot identity")
        number = number_match.group(1)
        seen.add(number)
        if selected_number is not None and number != str(selected_number):
            continue
        fields = _fields(table)
        subject = fields.get("предмет торгов", "")
        heading = table.find("thead", recursive=False)
        heading_text = _clean(heading.get_text(" ", strip=True)) if heading else ""
        title_match = re.fullmatch(r"Лот\s*№\s*" + number + r"\s*:\s*(.+)", heading_text, re.I)
        if "№" in heading_text and not title_match:
            raise SourceSchemaError("ausib.ru: lot heading and table identity disagree")
        if not subject and title_match:
            subject = title_match.group(1)
        if not subject:
            raise SourceSchemaError("ausib.ru: individual subject is absent")
        # The description immediately follows the subject header on this template.
        own_text = _clean(table.get_text(" ", strip=True))
        classification = fields.get("классификатор имущества", "")
        category = _category(subject + " " + classification + " " + own_text)
        price = _price(fields.get("начальная цена продажи имущества"))
        raw_status = fields.get("статус торгов")
        if not raw_status:
            raise SourceSchemaError("ausib.ru: individual status is absent")
        status = _status("торги " + raw_status)
        if raw_status.casefold() == "в стадии проведения":
            status = "active"
        external_id = f"ausib.ru:{trade}:{number}"
        try:
            schedule = _schedule(table) if public_offer else None
        except SourceSchemaError as exc:
            # Exact numbered table and procedure identity were verified above.
            # Keep the failure fatal, but allow a later bounded native-card
            # investigation without rewalking the entire live catalogue.
            raise SourceSchemaError(
                f"{exc}; exact_lot={external_id}; loader_page={page}; evidence_sha256={evidence}"
            ) from exc
        active = None
        if schedule:
            from bankrotai.services.price_schedule import active_schedule_period
            now = observed_at or datetime.now(timezone.utc)
            now = now.astimezone(timezone.utc).replace(tzinfo=None) if now.tzinfo else now
            active = active_schedule_period(schedule, now=now)
        cadastres = list(dict.fromkeys(_CAD.findall(own_text)))
        # Inspection instructions may point to a different office or city.
        # Only the subject and labelled property description supply addresses.
        addresses = set()
        for text in (subject, fields.get("описание имущества", "")):
            text = re.sub(r"(?i)по адресу\s+(?=[а-яё0-9])", "по адресу: ", text)
            address = extract_address(text)
            if address:
                addresses.add(address)
        property_address = next(iter(addresses)) if len(addresses) == 1 and len(cadastres) <= 1 else None
        raw = {"detail_identity_verified": True, "detail_external_id": external_id,
               "detail_enrichment_status": "success", "detail_enrichment_version": 1,
               "source_status": raw_status, "source_auction_process": kind,
               "detail_evidence_sha256": evidence, "trade_id": str(trade), "lot_number": int(number),
               "cadastral_numbers": cadastres, "reconcile_missing": False,
               "complete_source_inventory": False, "safe_for_archival": False}
        item = NormalizedLot(external_id=external_id, source="ausib", source_system="ausib.ru",
            title=subject[:500], description=own_text, category=category, region_slug=None,
            region_name=None, address=property_address, cadastral_number=cadastres[0] if len(cadastres) == 1 else None, vin=None, area=None,
            start_price=price, current_price=float(active[0]) if active else None, auction_status=status,
            lot_url=detail_url(trade, number), source_url=detail_url(trade, number), detail_level="detail",
            application_start_at=start, application_deadline=deadline, auction_at=auction,
            auction_type=kind or None, auction_timezone="Europe/Moscow", raw_data=raw,
            public_offer_schedule=schedule, next_price_reduction_at=active[1] if active else None,
            next_interval_price=float(active[2]) if active and active[2] is not None else None,
            platform_name=profile.platform_name, platform_code=profile.platform_code)
        from bankrotai.services.exact_primary_nonproperty import verified_primary_nonproperty
        if verified_primary_nonproperty(item) == "vehicle":
            item.category = "vehicle"
        raw["detail_observed_fields"] = [name for name in (
            "application_start_at", "application_deadline", "auction_at", "start_price",
            "cadastral_number", "address", "auction_status") if getattr(item, name) is not None]
        result.append(item)
    if selected_number is not None and len(result) != 1:
        raise SourceSchemaError("ausib.ru: requested numbered lot was not returned")
    return result, page + 1 in pages


class AusibConnector(HtmlEtpConnector):
    safe_for_reconciliation = False
    detail_enrichment_version = 1
    capabilities = frozenset({"search", "fetch_lot", "healthcheck", "detail_enrichment"})

    def _read_request(self, method, url, **kwargs):
        parsed = urlsplit(url)
        public_paths = {"/etp/trade/list.html", "/trade/view/purchase/general.html", "/etp/trade/inner-view-lots.html"}
        if (method.lower() != "get" or parsed.scheme != "https" or parsed.netloc != "ausib.ru"
                or parsed.path not in public_paths):
            raise SourceSchemaError("ausib.ru: request is outside the public GET contract")
        if self.profile.blocked_reason:
            raise SourceAccessError(self.profile.blocked_reason)
        filtered = getattr(self, "acceptance_only", False) and parsed.path == "/etp/trade/list.html"
        if filtered:
            kwargs["params"] = {**(kwargs.get("params") or {}), "processStatus": "BID_SUBMISSION"}
        kwargs["allow_redirects"] = False
        response = request_with_retries(self.session, method, url, delays=self.RETRY_DELAYS_SECONDS, **kwargs)
        location = response.headers.get("Location")
        actual = response.url or url
        actual_url = urlsplit(actual)
        if (response.status_code == 302 and response.cookies and location
                and actual_url.scheme == "https" and actual_url.netloc == "ausib.ru"
                and actual_url.path in public_paths and urljoin(actual, location) == actual):
            # The public site issues an anonymous cookie and redirects to the
            # identical HTTPS URL. Replay that GET once with the same Session;
            # never follow another destination or derive a cookie ourselves.
            response = request_with_retries(self.session, method, url, delays=self.RETRY_DELAYS_SECONDS, **kwargs)
        response = self._check_response(response)
        # The provider can return its blocking interstitial with status 200.
        # This is not an empty catalogue or a healthy recovery, and it does
        # not authorize additional requests, navigation or cookie replay.
        if response.status_code == 200 and b"gorizontal-vertikal" in response.content[:65536]:
            page = _parse_soup(response.content)
            robots = page.select_one('meta[name="robots"]')
            if (page.title is None and robots is not None
                    and {"noindex", "noarchive"} <= set(re.split(r"[,\s]+", str(robots.get("content")).lower()))
                    and not page.select_one('a[href*="/trade/view/purchase/general.html"]')):
                raise SourceAccessError("ausib.ru: access limited by provider access interstitial (HTTP 200)")
        if filtered:
            from bankrotai.connectors.etp_sources.acceptance import verify_selected
            verify_selected(response, "processStatus", "BID_SUBMISSION")
        return response

    async def _read(self, url, **kwargs):
        if self.profile.blocked_reason:
            raise SourceAccessError(self.profile.blocked_reason)
        return await asyncio.to_thread(self._read_request, "get", url,
            timeout=self.timeout, allow_redirects=False, **kwargs)

    async def _trade(self, trade, *, selected_number=None):
        response = await self._read(BASE + "/trade/view/purchase/general.html", params={"id": trade})
        general = response.content
        items: list[NormalizedLot] = []
        seen: set[str] = set()
        fingerprints: set[str] = set()
        for page in range(1, 1001):
            fragment = (await self._read(LOADER, params={"perspective": "inline", "id": trade,
                "page": page, "lotNumber": selected_number or ""})).content
            digest = hashlib.sha256(fragment).hexdigest()
            if digest in fingerprints:
                raise SourceSchemaError("ausib.ru: repeated individual-lot page")
            fingerprints.add(digest)
            batch, has_next = parse_lots(self.profile, general, fragment, trade=trade,
                page=page, selected_number=selected_number)
            if any(l.external_id in seen for l in batch):
                raise SourceSchemaError("ausib.ru: repeated individual lot across pages")
            seen.update(l.external_id for l in batch)
            items.extend(batch)
            if selected_number is not None or not has_next:
                return items
        raise SourceSchemaError("ausib.ru: individual-lot page budget exhausted before source end")

    async def search(self, filters, cursor=None):
        procedures = await super().search(filters, cursor)
        from bankrotai.services.ingestion_quarantine import MAX_QUARANTINED_RECORDS_PER_PAGE, quarantine_sample

        items = []
        rejected: list[dict[str, str | None]] = []
        reasons: dict[str, int] = {}
        missing = "ausib.ru: numbered lot tables are absent"
        for procedure in procedures.items:
            trade = procedure.external_id.removeprefix("ausib.ru:")
            try:
                items.extend(await self._trade(trade))
            except SourceSchemaError as exc:
                # Only independently bound schedule gaps can recur on one page.
                schedule_error = re.fullmatch(
                    r"ausib\.ru: exact public-offer schedule is absent or ambiguous; "
                    rf"exact_lot=ausib\.ru:{re.escape(trade)}:\d+; loader_page=\d+; evidence_sha256=[a-f0-9]{{64}}",
                    str(exc),
                )
                if not schedule_error and (rejected or str(exc) not in {missing, "ausib.ru: inverted application interval"}):
                    raise
                if len(rejected) >= MAX_QUARANTINED_RECORDS_PER_PAGE or any(
                    sample["external_id"] == procedure.external_id for sample in rejected
                ):
                    raise
                reason = str(exc)
                reasons[reason] = reasons.get(reason, 0) + 1
                rejected.append(quarantine_sample(procedure, reason=reason))
        if rejected and not items:
            raise SourceSchemaError(next(iter(reasons)))
        quarantine = ({"quarantined_records": len(rejected), "quarantine_reasons": reasons,
                       "quarantine_samples": rejected} if rejected else {})
        return ConnectorPage(items=items, next_cursor=procedures.next_cursor,
            metadata={**procedures.metadata, **quarantine, "items_on_page": len(items),
                      "procedure_count": len(procedures.items), "individual_lot_identity_verified": True})

    async def fetch_lot(self, external_id):
        match = _IDENTITY.fullmatch(external_id)
        if not match:
            raise SourceSchemaError("ausib.ru: trade and numbered lot are required")
        return (await self._trade(match.group(1), selected_number=match.group(2)))[0]


def probe_public_catalogue(*, timeout_seconds=5.0):
    """Verify actual public catalogue content, rather than a cookie-less HEAD."""
    from bankrotai.connectors.etp_sources.profiles import PROFILES
    from bankrotai.services.source_resilience import classify_source_error

    class Probe(AusibConnector):
        profile = next(p for p in PROFILES if p.source_id == "ausib.ru")

    connector = Probe(timeout=float(timeout_seconds))
    try:
        response = connector._request(1)
        procedures = parse_listing_html(connector.profile, response.content, page=1)
        if not procedures:
            raise SourceSchemaError("ausib.ru: no verified public catalogue procedures")
        return {"success": True, "source_system": "ausib.ru", "http_status": response.status_code,
                "catalogue_procedures": len(procedures), "verified_details": 0,
                "complete_source_inventory": False, "safe_for_archival": False}
    except Exception as exc:
        failure = classify_source_error(exc)
        return {"success": False, "source_system": "ausib.ru", "error": str(exc),
                "classification": failure.to_dict()}
    finally:
        connector.session.close()
