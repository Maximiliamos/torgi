import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.map_auction_dates import MapAuctionDateRefresh, date_refresh_specs
from bankrotai.torgi_russia_detail_fields import extract_detail_property_address
from bankrotai.torgi_russia_status import public_auction_status
from test_gis_batch_persistence import make_lot, sessions


def test_unpunctuated_apartment_address_is_a_building_locator():
    assert extract_detail_property_address(
        "квартира расположенная по адресу г. Екатеринбург ул. Техническая д. 144 кв. 74"
    ) == "г. Екатеринбург, ул. Техническая, д. 144"
    assert extract_detail_property_address(
        "Квартира, адрес (местонахождение): г. Мурино, ул. Лесная, д. 8, кв. 123"
    ) == "г. Мурино, ул. Лесная, д. 8"


@pytest.mark.parametrize("text", [
    "С имуществом можно ознакомиться по адресу г. Клин, ул. Лесная, д. 12",
    "Квартира. Приём заявок по адресу: г. Омск, ул. Лесная, д. 2",
    "Для осмотра по адресу: г. Омск, ул. Лесная, д. 7",
    "Квартира по адресу: г. Омск, д. 1 и дом по адресу: г. Омск, д. 2",
])
def test_reject_organizer_and_ambiguous_addresses(text):
    assert extract_detail_property_address(text) is None


def test_closing_applications_is_not_closing_a_sale():
    assert public_auction_status("Приём заявок окончен") != "closed"
    assert public_auction_status("Торги не состоялись") == "closed"


@pytest.mark.parametrize("explicit_terminal", [True, False])
def test_exact_card_only_never_enumerates_other_lots_or_links(explicit_terminal):
    factory = sessions()
    with factory() as db:
        for number in (7315786, 7315787):
            lot = make_lot(f"torgi-russia:{number}", "torgi-russia.ru")
            lot.source_url = lot.lot_url = f"https://xn----etbpba5admdlad.xn--p1ai/lot/{number}"
            persist_lot(db, lot)
        db.commit()
    calls = []

    async def enrich(item):
        calls.append(item.external_id)
        item.application_deadline = datetime(2026, 12, 4, 16)
        item.auction_status = "closed"
        item.raw_data = dict(detail_external_id=item.external_id, detail_identity_verified=True,
                             torgi_russia_url=item.lot_url)
        if explicit_terminal:
            # TorgiRussiaDetails.as_dict() carries the scoped parsed status,
            # not just the in-memory normalized attribute on the template.
            item.raw_data["auction_status"] = "closed"
        return item

    connector = SimpleNamespace(capabilities={"detail_enrichment"}, enrich_lot=enrich)
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: connector, interval=0,
        include_unmapped=True, refresh_closures=True, exact_torgi_russia_ids=["torgi-russia:7315786"])
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, date_refresh_specs(factory, include_unmapped=True)))
    assert calls == ["torgi-russia:7315786"]
    assert result["closed_publications"] == int(explicit_terminal)
    with factory() as db:
        first, second = db.scalars(select(SourceLot).order_by(SourceLot.id)).all()
        assert first.application_deadline == datetime(2026, 12, 4, 16)
        assert first.is_archived is explicit_terminal and not second.is_archived
    with pytest.raises(ValueError):
        MapAuctionDateRefresh(factory, exact_torgi_russia_ids=[])


def test_rural_location_stops_before_boundary_terms():
    from bankrotai.services.geo_feature_precision import expected_locality_name
    location = "Россия, Ростовская область, х. Селим, Луговая, дом 1"
    text = "Земельный участок, долевая собственность 1/3, " + location + " Границы участков не определены."
    assert extract_detail_property_address(text) == location
    assert expected_locality_name(location) == "селим"
    assert extract_detail_property_address("Осмотр по согласованию, " + location) is None
