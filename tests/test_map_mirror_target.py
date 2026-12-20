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
