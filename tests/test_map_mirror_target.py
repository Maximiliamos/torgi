from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, ProcessedLot, SourceLot
from bankrotai.services.map_view import build_map_lot_detail

GIS = "https://torgi.gov.ru/new/public/lots/lot/21000004310000003552_10/(lotInfo:info)?fromRec=false"
TRADE = "https://torgi.cdtrf.ru/trades/395441"
FAB = "https://www.fabrikant.ru/v2/trades/procedure/"


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as active:
        yield active


def add(session, system, url, external, **extra):
    fields = dict(source_system=system, external_id=external, source_url=url,
                  cadastral_number="76:23:010101:54213", start_price=Decimal("585000"))
    lot = ProcessedLot(**fields, source=system, title=external, description="", category="garage",
                       auction_status="active")
    session.add(lot)
    session.flush()
    canonical = CanonicalLot(canonical_key=external, legacy_processed_lot_id=lot.id,
                             title=external, category="garage")
    session.add(canonical)
    session.flush()
    row = SourceLot(**fields, processed_lot_id=lot.id, canonical_lot_id=canonical.id,
                    application_deadline=datetime(2026, 12, 29, 18), **extra)
    session.add(row)
    session.flush()
    return lot, row


@pytest.mark.parametrize("system,url,link", [
    ("cdtrf.ru", TRADE, TRADE),
    ("fabrikant.ru", FAB + "lot/view/19cen88/9WJKU", FAB + "view/19cen88"),
    ("torgi.gov.ru", GIS, GIS),
    ("m-ets.ru", "https://m-ets.ru/246322-2", "https://m-ets.ru/246322"),
    ("nistp.ru", "https://nistp.ru/bankrot/trade_view.php?trade_nid=123",
     "https://nistp.ru/bankrot/trade_view.php?trade_nid=123"),
])
def test_unique_platform_match(session, system, url, link):
    native, row = add(session, system, url, "torgi_gov:21000004310000003552_10" if url == GIS else "native")
    mirror, _ = add(session, "torgi-russia.ru", "https://example.test/lot/123", "mirror",
                    etp_url=link, raw_data={"gis_torgi_url": GIS} if url == GIS else {})
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] == native.id
    assert native.duplicate_of_id is None and mirror.duplicate_of_id is None
    row.application_deadline += timedelta(days=1)
    session.flush()
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] is None


def test_rad_requires_the_same_verified_lot_not_just_the_same_property(session):
    base = "https://sales.lot-online.ru/e-auction/auctionLotProperty.xhtml?parm="
    native, source = add(session, "lot-online.ru", "https://catalog.lot-online.ru/", "native")
    mirror, _ = add(session, "torgi-russia.ru", "https://example.test/lot/1", "mirror",
                    etp_url=base + "lotUnid%3D960000548283%3Bmode%3Djust")
    for number, expected in [("960000548244", None), ("960000548283", native.id)]:
        source.raw_data = {"primary_auction_identity_verified": True,
                           "primary_auction_url": base + f"lotUnid={number};mode=just"}
        session.flush()
        assert build_map_lot_detail(session, mirror.id)["publication_target_id"] == expected


@pytest.mark.parametrize("conflict", ["procedure", "archive", "assets", "price", "ambiguous", "lot", "gis"])
def test_do_not_collapse_unproven_sales(session, conflict):
    url = FAB + "lot/view/abc/123"
    native, _ = add(session, "fabrikant.ru", url, "first")
    mirror, row = add(session, "torgi-russia.ru", "https://example.test/lot/1", "mirror",
                      etp_url=FAB + "view/abc")
    if conflict == "procedure":
        row.etp_url = FAB + "view/xyz"
    elif conflict == "archive":
        native.is_archived = True
    elif conflict == "assets":
        native.cadastral_numbers = ["76:23:010101:54214"]
    elif conflict == "price":
        native.start_price += Decimal("1")
    elif conflict == "ambiguous":
        add(session, "fabrikant.ru", FAB + "lot/view/abc/456", "second")
    elif conflict == "lot":
        row.etp_url = FAB + "lot/view/abc/456"
    else:
        row.raw_data = {"gis_torgi_url": GIS}
    session.flush()
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] is None

@pytest.mark.parametrize("case", ["match", "nav", "bad_nav", "no_cad", "rounded", "rad", "other_room", "wrong_deadline",
                                  "wrong_price", "conflict", "ambiguous", "other_assets", "wrong_gis"])
def test_display_only_catalogue_match(session, case):
    notice = "21000004310000003552"
    identity = notice + "_10"
    text = "Помещение 46, назначение: нежилое, общей площадью 9,5 кв. м, этаж - 1, расположенное по адресу: г. Ярославль, ул. Бахвалова, д. 3а."
    official, source = add(session, "torgi.gov.ru", GIS, "torgi_gov:" + identity)
    source.raw_data = {"source": "torgi_gov_json", "raw": {
        "id": identity, "noticeNumber": notice, "lotNumber": "11" if case == "wrong_gis" else "10",
        "biddEndTime": "2026-12-29T15:00:00+00:00"}}
    official.description = source.description = text
    if case == "rounded":
        official.start_price = source.start_price = Decimal("585000.30")
    if case == "rad":
        mirror, row = add(session, "lot-online.ru", "https://catalog.lot-online.ru/", "lot-online:12",
                          raw_data={"detail_identity_verified": True, "detail_external_id": "lot-online:12"})
    else:
        mirror, row = add(session, "bidexpert.ru", "https://bidexpert.ru/bids/lot/?n=123", "bidexpert:123")
        row.start_price = mirror.start_price = None
        row.application_deadline = None
        row.raw_data = {"catalogue_template": "rendered-card-v1",
                        "catalogue_display_price": 585001 if case == "wrong_price" else 585000,
                        "catalogue_deadline_text": "Подача заявок до: 29-12-2026, 15:00 (4 дня)"}
    mirror.description = row.description = text.replace("46", "47") if case == "other_room" else text
    if case == "no_cad":
        official.cadastral_number = source.cadastral_number = row.cadastral_number = mirror.cadastral_number = None
    if case == "other_assets":
        mirror.cadastral_number = "76:23:010101:54214"
    if case == "wrong_deadline":
        source.application_deadline += timedelta(minutes=1)
    if case == "conflict":
        row.raw_data = {**row.raw_data, "geo_gis_lot_id": notice + "_11"}
    if case in {"nav", "bad_nav"}:
        row.raw_data = {**row.raw_data, "bidexpert_gis_navigation_v1": {
            "bidexpert_id": row.external_id, "gis_id": official.external_id if case == "nav" else "other"}}
    if case == "ambiguous":
        other, extra = add(session, "torgi.gov.ru", GIS.replace("_10", "_11"), "torgi_gov:" + notice + "_11")
        other.description = extra.description = text
        extra.raw_data = {"raw": {**source.raw_data["raw"], "id": notice + "_11", "lotNumber": "11"}}
    session.flush()
    payload = build_map_lot_detail(session, mirror.id)
    expected = official.id if case in {"match", "nav", "no_cad", "rounded", "rad"} else None
    assert payload["publication_target_id"] == expected
    if case != "rad":
        assert payload["start_price"] is None and row.application_deadline is None

@pytest.mark.parametrize("system,platform,link", [
    ("etp-profit.ru", "https://etp-profit.ru/oaof/23679/lots/41812", "https://etp-profit.ru/oaof/23679"),
    ("sistematorg.com", "https://sistematorg.com/trade_view.php?trade_nid=67558",
     "https://sistematorg.com/trade_view.php?trade_nid=67558"),
    ("ausib.ru", "https://ausib.ru/trade/view/purchase/general.html?id=104712041&lotNumber=1#lotNumber1",
     "https://ausib.ru/trade/view/purchase/general.html?id=104712041"),
])
def test_additional_procedure_routes(session, system, platform, link):
    native, _ = add(session, system, platform, "native")
    mirror, row = add(session, "torgi-russia.ru", "https://example.test/lot/123", "mirror", etp_url=link)
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] == native.id
    row.etp_url += "1"
    session.flush()
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] is None


def test_registry_requires_platform_procedure_and_lot_number(session):
    lot, source = add(session, "cdtrf.ru", TRADE, "native", title="Лот №9 - жилое помещение",
                      procedure_number="395441")
    mirror, _ = add(session, "fedresurs.ru", "https://fedresurs.ru/biddings/example", "registry",
                    raw_data={"bidding": {"number": "395441", "tradePlace": {"name": "Центр дистанционных торгов"}},
                              "lot_number": 9})
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] == lot.id
    source.title = "Лот №90 - жилое помещение"
    session.flush()
    assert build_map_lot_detail(session, mirror.id)["publication_target_id"] is None

def test_sale_evidence_reads_full_inventory_without_using_neighbouring_lots(session):
    lot, source = add(session, "cdtrf.ru", TRADE, "native")
    source.description = "Дом 76:23:010101:54213 и участок 76:23:010101:54214"
    session.flush()
    assert build_map_lot_detail(session, lot.id)["sale_evidence"]["assets"] == [
        "76:23:010101:54213", "76:23:010101:54214"]
    other, row = add(session, "arbbitlot.ru", "https://torgi.arbbitlot.ru/public/auctions/lots/view/1/", "other",
                     raw_data={"individual_lot_identity_verified": True})
    row.description = source.description
    session.flush()
    assert build_map_lot_detail(session, other.id)["sale_evidence"]["assets"] == ["76:23:010101:54213"]


def test_coincident_review_only_considers_bidexpert_at_official_point(session):
    from bankrotai.services.map_sale_evidence import coincident_bidexpert_rows
    native, _ = add(session, "torgi.gov.ru", GIS, "torgi_gov:21000004310000003552_10")
    mirror, row = add(session, "bidexpert.ru", "https://bidexpert.ru/bids/lot/?n=123", "bidexpert:123")
    for p in (native, mirror):
        p.current_geo_lat, p.current_geo_lon = 57.6, 39.8
    session.flush()
    assert coincident_bidexpert_rows(session) == {row.id}
    native.is_archived = True
    session.flush()
    assert coincident_bidexpert_rows(session) == set()
