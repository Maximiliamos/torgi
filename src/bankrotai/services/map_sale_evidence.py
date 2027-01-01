"""Read-only source evidence used to compare sales at the same map point."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import unquote

from bankrotai.business_time import MOSCOW
from bankrotai.services.bidexpert_gis_evidence import bidexpert_official_source_url
from bankrotai.services.linked_timing import GIS
from bankrotai.services.map_procedure import procedure


def coincident_bidexpert_rows(session) -> set[int]:
    """Find catalogue cards for which a missing source link blocks grouping."""
    from sqlalchemy import select
    from bankrotai.db import ProcessedLot, SourceLot

    from bankrotai.services.geo_building_projection import public_geo_projection_condition

    p = ProcessedLot
    positions = select(p.current_geo_lat, p.current_geo_lon).where(
        p.current_geo_lat.is_not(None), p.current_geo_lon.is_not(None), public_geo_projection_condition(p),
        p.is_archived.is_(False), p.duplicate_of_id.is_(None))
    official = {(round(x, 6), round(y, 6)) for x, y in session.execute(
        positions.where(p.source_system == "torgi.gov.ru"))}
    bids = positions.add_columns(SourceLot.id).join(SourceLot, SourceLot.processed_lot_id == p.id).where(
        p.source_system == "bidexpert.ru", SourceLot.source_system == p.source_system,
        SourceLot.external_id == p.external_id)
    return {i for x, y, i in session.execute(bids) if (round(x, 6), round(y, 6)) in official}


def sale_evidence(lot, source):
    if source is None or lot.id != source.processed_lot_id:
        return None
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    system = source.source_system
    gis = None
    deadline = source.application_deadline
    price = source.start_price
    if system == "bidexpert.ru":
        gis = bidexpert_official_source_url(source)
        if raw.get("catalogue_template") == "rendered-card-v1" and not raw.get("date_conflicts"):
            # Compare the displayed UTC minute with GIS only. Do not copy
            # catalogue fields into the published price or schedule.
            clock = re.match(r"Подача заявок до:\s*(\d{2}-\d{2}-\d{4}, \d{2}:\d{2})\b",
                             str(raw.get("catalogue_deadline_text") or ""))
            if clock:
                try:
                    wall = datetime.strptime(clock[1], "%d-%m-%Y, %H:%M")
                    local = wall.replace(tzinfo=timezone.utc).astimezone(MOSCOW).replace(tzinfo=None)
                    if deadline in (None, wall, local):
                        deadline = local
                except ValueError:
                    pass
            if price is None:
                try:
                    value = Decimal(str(raw.get("catalogue_display_price")))
                    if value.is_finite() and 0 < value < 10**15:
                        price = value
                except InvalidOperation:
                    pass
    elif system == "torgi.gov.ru":
        gis = source.source_url
    elif system == "torgi-russia.ru":
        gis = raw.get("gis_torgi_url")
    match = GIS.fullmatch(str(gis or ""))
    ref = "_".join(match.groups()) if match else None
    if system == "roseltorg.ru":
        ros_trade = re.fullmatch(r"https://www\.roseltorg\.ru/procedure/(\d{20})/([1-9]\d*)/?",
                                 source.source_url or "")
        if ros_trade:
            ref = "_".join(ros_trade.groups())
    if system == "torgi.gov.ru" and source.external_id != f"torgi_gov:{ref}":
        ref = None
    rad = None
    if system == "torgi-russia.ru":
        rad = source.etp_url
    elif system == "lot-online.ru" and raw.get("primary_auction_identity_verified") is True:
        rad = raw.get("primary_auction_url")
    rad_id = re.fullmatch(r"https://sales\.lot-online\.ru/e-auction/auctionLotProperty\.xhtml"
                          r"\?parm=lotUnid=([0-9]+);mode=just", unquote(str(rad or "")))
    assets = {lot.cadastral_number, source.cadastral_number}
    if isinstance(lot.cadastral_numbers, list):
        assets.update(v for v in lot.cadastral_numbers if isinstance(v, str))
    # Some ETPs index only the first property (e.g. house without its land).
    # These providers store the entire auction page, including neighbouring
    # lots, in the description. Use the individual structured lot instead.
    page_text = system in {"arbbitlot.ru", "etpu.ru", "centerr.ru"} and raw.get("individual_lot_identity_verified")
    if system == "centerr.ru" and raw.get("detail_identity_verified") is True:
        # CenterR detail.description is the isolated property name, up to 5000 chars.
        page_text = False
    if system == "etpu.ru" and page_text and isinstance(raw.get("lot_cadastres"), list):
        assets.update(v for v in raw["lot_cadastres"] if isinstance(v, str))
    scoped = raw.get("cadastral_numbers")
    trusted = (page_text is True and system == "arbbitlot.ru" and raw.get("lot_number")
               and isinstance(scoped, list) and scoped and all(isinstance(v, str) and
               re.fullmatch(r"\d{1,2}:\d{1,2}:\d{4,10}:\d+", v) for v in scoped)
               and source.cadastral_number in scoped)
    if trusted and isinstance(scoped, list):
        # Even the heading can contain the first sibling's description.
        assets = set(scoped)
    for text in ("" if trusted else source.title or "", "" if page_text else source.description or ""):
        for hit in re.finditer(r"(?<!\d)\d{1,2}:\d{1,2}:\d{4,10}:\d+(?!\d)", text):
            # Catalogue titles may be clipped in the middle of the last number.
            if hit.end() == len(text) and len(text) >= 500 and not (
                    system in {"cdtrf.ru", "centerr.ru"} and 500 < len(text) < 5000) and hit[0] not in assets:
                continue
            assets.add(hit[0])
    trade, number = procedure(source, raw)
    return {
        "procedure": trade,
        "lot_number": number,
        "assets": sorted(v for v in assets if v and re.fullmatch(r"\d{1,2}:\d{1,2}:\d{4,10}:\d+", v)),
        "gis": ref,
        "rad": rad_id[1] if rad_id else None,
        "deadline": deadline.isoformat(timespec="minutes") if deadline else None,
        "auction": source.auction_at.isoformat(timespec="minutes") if source.auction_at else None,
        "price": str(price) if price is not None else None,
    }
