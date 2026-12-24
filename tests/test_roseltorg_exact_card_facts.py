import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bankrotai.connectors.etp_sources.common import SourceSchemaError
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.map_auction_dates import MapAuctionDateRefresh, date_refresh_specs
from bankrotai.services.map_property_eligibility import map_property_eligible
from bankrotai.services.roseltorg_exact_card_facts import apply_roseltorg_rental
from bankrotai.services.source_eligibility_evidence import FLAG, PROOF
from test_gis_batch_persistence import make_lot, sessions
from test_roseltorg_lots import card


NATIVE = '22000054510000000149'
EXTERNAL = f'roseltorg.ru:{NATIVE}-1'
URL = f'https://www.roseltorg.ru/procedure/{NATIVE}/1'


def native_card(*, rental=True):
    return (card().replace('SALE-12', NATIVE)
            .replace('Покупка', 'Аренда' if rental else 'Покупка')
            .replace('Нежилое помещение</h1>', 'Нежилое помещение</h1>'
                     '<div class="lot-sidebar__desc">Конкурс (Аренда, безвозмездное пользование, '
                     'доверительное управление имуществом, иные договоры, продажа имущества ФГУП)</div>')
            .replace('Публикация извещения', 'Дата и время начала приема заявок')
            .replace('11.12.26 20:00', '12.12.26 08:30')
            .replace('25.01.27 15:00', '14.01.27 10:00')
            .replace('Проведение торгов', 'Рассмотрение заявок до')
            .replace('03.02.27 10:00', '14.01.27 23:59'))


def fixture(monkeypatch, *, rental=True):
    factory = sessions()
    with factory() as s:
        lot = make_lot(EXTERNAL, 'roseltorg.ru')
        lot.source_url = lot.lot_url = URL
        persist_lot(s, lot)
        s.flush()
        p = s.scalar(select(ProcessedLot))
        p.current_geo_lat, p.current_geo_lon = 55.5, 37.5
        s.commit()
    c = connector_registry.create('roseltorg.ru')

    def request(method, url, **kwargs):
        assert method == 'get' and url == URL
        return SimpleNamespace(content=native_card(rental=rental).encode())

    monkeypatch.setattr(c, '_read_request', request)
    return factory, c


@pytest.mark.parametrize('refresh_facts', [False, True])
def test_exact_rental_only_changes_eligibility_in_opted_in_refresh(monkeypatch, refresh_facts):
    factory, c = fixture(monkeypatch)
    specs = date_refresh_specs(factory, include_unmapped=True)
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: c, interval=0,
                                    include_unmapped=True, refresh_closures=refresh_facts,
                                    refresh_card_facts=refresh_facts)
    run = service.create_run(triggered_by='test', trigger_type='auction_dates', total_sources=1)
    result = asyncio.run(service.run(run, specs))
    assert result['sources'][0]['items_failed'] == 0
    with factory() as s:
        row = s.scalar(select(SourceLot)); p = s.scalar(select(ProcessedLot))
        assert not row.is_archived and not p.is_archived and row.is_active
        assert p.auction_status == 'active' and float(p.start_price) == 500000
        assert (p.current_geo_lat, p.current_geo_lon) == (55.5, 37.5)
        assert row.auction_at is None  # application review is not an auction
        assert row.application_deadline == datetime(2027, 1, 14, 10)
        assert (row.raw_data.get(FLAG) is False) is refresh_facts
        if refresh_facts:
            evidence = row.raw_data[PROOF]
            assert evidence['external_id'] == EXTERNAL and evidence['source_url'] == URL
            assert evidence['reason'] == 'explicit_rental_transaction'
            assert len(evidence['detail_evidence_sha256']) == 64
            assert not map_property_eligible({'source_sale_eligible': row.raw_data[FLAG], 'category': p.category})


def test_generic_contest_description_and_other_publications_cannot_exclude(monkeypatch):
    factory, c = fixture(monkeypatch, rental=False)
    lot = asyncio.run(c.fetch_lot(EXTERNAL))
    assert lot.auction_type.startswith('Конкурс') and lot.raw_data['typeTransaction'] == 'SALE'
    with factory() as s:
        row = s.scalar(select(SourceLot))
        assert not apply_roseltorg_rental(s, source_id=row.id, detail=lot, fetched_at=datetime.now(timezone.utc), run_id=None)
        assert row.raw_data.get(FLAG) is not False
    monkeypatch.setattr(c, '_read_request', lambda *_a, **_kw: SimpleNamespace(
        content=native_card().replace('data-feature-favorite-lots-lot-number="1"',
                                      'data-feature-favorite-lots-lot-number="2"').encode()))
    with pytest.raises(SourceSchemaError):
        asyncio.run(c.fetch_lot(EXTERNAL))


def test_newer_observation_or_wrong_url_cannot_exclude(monkeypatch):
    factory, c = fixture(monkeypatch)
    lot = asyncio.run(c.fetch_lot(EXTERNAL))
    fetched_at = datetime.now(timezone.utc)
    with factory() as s:
        row = s.scalar(select(SourceLot))
        row.last_seen_at = (fetched_at + timedelta(seconds=1)).replace(tzinfo=None)
        assert not apply_roseltorg_rental(s, source_id=row.id, detail=lot, fetched_at=fetched_at, run_id=None)
        row.last_seen_at = (fetched_at - timedelta(seconds=1)).replace(tzinfo=None)
        lot.source_url = URL.rsplit('/', 1)[0] + '/2'
        assert not apply_roseltorg_rental(s, source_id=row.id, detail=lot, fetched_at=fetched_at, run_id=None)
        assert row.raw_data.get(FLAG) is not False
