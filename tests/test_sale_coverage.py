"""Дополнительные проверки требований для Maximiliamos/torgi.

Выполнить в корне проекта с установленными requirements-dev.lock и пакетом проекта.
PYTHONPATH=src python -m pytest -q /path/to/test_torgi_audit.py
В PowerShell сначала установить $env:PYTHONPATH="src".
Только синтетические данные и SQLite в памяти. Сетевые запросы запрещены.
Красный тест обозначает расхождение с целевым поведением. Для новой схемы
объектов и отдельного слоя сбора проверки следует перенести на их границы.
"""

import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.connectors.registry import connector_registry
from bankrotai.db import Base, ProcessedLot
from bankrotai.domain import NormalizedLot
from bankrotai.services.detail_freshness import refresh_detail_evidence
from bankrotai.services.geo_backfill import geocoding_progress
from bankrotai.services.geo_feature_precision import property_number, normalize_house
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

A, B = "76:23:050309:1108", "76:23:050309:2209"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Внешний запрос запрещён в этом наборе проверок")

    monkeypatch.setattr("socket.socket.connect", reject)


def listing(source, key, **kwargs):
    lot = NormalizedLot(
        source=source,
        source_system=source,
        external_id=key,
        title="Квартира",
        description="",
        category="apartment",
        address=None,
        cadastral_number=None,
        area=None,
        region_slug=None,
        region_name=None,
        vin=None,
        start_price=None,
        current_price=None,
        auction_status="active",
        lot_url=None,
        source_url=None,
        detail_level="list",
        raw_data={},
    )
    return replace(lot, **kwargs)


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Продажа квартиры целиком", True),
        ("Право аренды земельного участка", False),
        ("Продажа квартиры целиком, доли отсутствуют", True),
        ("Продажа здания, объект культурного наследия", False),
        ("Продажа 1/2 доли в праве собственности на квартиру", False),
        ("Продажа здания, договор аренды действует до 2030 года", True),
        ("Автомобиль с местом осмотра у здания", False),
    ],
)
def test_capture_before_investment_filters(title, expected):
    item = listing(
        "bidexpert.ru", "bidexpert:12345", title=title, category="real_estate"
    )
    assert is_sale_real_estate_lot(item) is expected


@pytest.mark.parametrize("kind,code", [("Покупка", "SALE"), ("Аренда", "RENT")])
def test_roseltorg_transaction_and_multicad_are_preserved(monkeypatch, kind, code):
    c = connector_registry.create("roseltorg.ru")
    html = f"""<div class="lot__content"><div data-feature-favorite-lots-procedure-number="SALE-12"
        data-feature-favorite-lots-lot-number="1"></div>
        <h1 class="lot__title-text">Нежилое помещение</h1><a class="lot__category">{kind}</a>
        <span class="field-copyable">{A}, {B}</span>
        <div class="lot-sidebar__price"><div class="lot-price__title">Начальная цена</div>
        <div class="lot-sidebar__price-nums">100 000,00 ₽</div></div>
        <div class="lot-sidebar__status--acceptance">Прием заявок</div></div>
        <div><div><span class="data-table__title">Дата и время окончания приема заявок</span></div>
        <div class="data-table__info">25.01.27 15:00 (МСК)</div></div>"""
    monkeypatch.setattr(
        c, "_read_request", lambda *a, **kw: SimpleNamespace(content=html.encode())
    )
    key = "roseltorg.ru:SALE-12-1"
    direct = asyncio.run(c.fetch_lot(key))
    assert is_sale_real_estate_lot(direct) is (code == "SALE")
    assert direct.raw_data["typeTransaction"] == code
    if code == "SALE":
        assert direct.cadastral_number is None and direct.raw_data[
            "cadastral_numbers"
        ] == [A, B]
    item = listing("roseltorg.ru", key, cadastral_number=A)
    asyncio.run(refresh_detail_evidence(item, c, asyncio.Semaphore(1)))
    assert (
        is_sale_real_estate_lot(item),
        item.cadastral_number,
        item.raw_data.get("cadastral_numbers"),
        item.raw_data.get("typeTransaction"),
    ) == (code == "SALE", None, [A, B], code)


def test_profit_periods_survive_enrichment(monkeypatch):
    c = connector_registry.create("etp-profit.ru")
    key = "etp-profit.ru:otpp-24154-42387"
    url = "https://etp-profit.ru/otpp/24154/lots/42387"
    begin, end = "14.12.2026 14:00:00", "27.01.2027 14:00:00"
    fields = {
        "Наименование лота": f"Участок {A} и дом {B}",
        "Тип имущества": "Земельные участки",
        "Начальная цена продажи имущества": "222 750.00 руб.",
        "Начало приема заявок": begin,
        "Окончание приема заявок": end,
        "Статус торгов по лоту": "объявлен",
    }
    html = f'<link rel="canonical" href="{url}">(МСК)' + "".join(
        f'<div class="table_row"><div>{k}</div><div>{v}</div></div>'
        for k, v in fields.items()
    )
    html += f"""<table><tr><th>№</th><th>Начало периода</th><th>Окончание периода</th>
        <th>Цена на периоде, руб.</th></tr><tr><td>1</td><td>{begin}</td><td>{end}</td>
        <td>222 750.00</td></tr></table>"""
    monkeypatch.setattr(
        c, "_read_request", lambda *a, **kw: SimpleNamespace(content=html.encode())
    )
    direct = asyncio.run(c.fetch_lot(key))
    assert direct.public_offer_schedule and direct.auction_at is None
    item = listing("etp-profit.ru", key, cadastral_number=A)
    asyncio.run(refresh_detail_evidence(item, c, asyncio.Semaphore(1)))
    assert (
        item.cadastral_number,
        item.raw_data.get("cadastral_numbers"),
        item.public_offer_schedule,
    ) == (None, [A, B], direct.public_offer_schedule)


def test_missing_pager_is_not_catalogue_end(monkeypatch):
    c = connector_registry.create("etp-profit.ru")
    html = '<div><a href="/oaof/24154/lots/42387">Квартира, г. Ярославль</a></div>'
    monkeypatch.setattr(
        c,
        "_request",
        lambda p: SimpleNamespace(content=html.encode(), url=c.profile.listing_url),
    )
    page = asyncio.run(c.search({}))
    assert len(page.items) == 1
    assert page.next_cursor or page.metadata.get("catalogue_pagination") == "unknown"


def test_tbankrot_missing_fields_still_trigger_detail(monkeypatch):
    c = connector_registry.create("tbankrot.ru")
    item = listing(
        "tbankrot.ru",
        "tbankrot:123",
        lot_url="https://tbankrot.ru/item?id=123",
        start_price=100000,
        application_deadline=datetime(2027, 1, 2),
        auction_at=datetime(2027, 1, 4),
    )
    calls = []

    def fetch(url):
        calls.append(url)
        return {
            "detail_identity_verified": True,
            "detail_external_id": item.external_id,
            "address": "г. Ярославль, ул. Свердлова, д. 5",
            "cadastral_numbers": [A],
        }

    monkeypatch.setattr(c.client, "fetch_detail_fields", fetch)
    asyncio.run(c.enrich_lot(item))
    assert calls and item.address and item.cadastral_number == A


def test_lot_online_no_arbitrary_primary(monkeypatch):
    c = connector_registry.create("lot-online.ru")
    item = listing("lot-online.ru", "lot-online:123")
    monkeypatch.setattr(
        c.client, "fetch_detail_fields", lambda *a, **kw: {"cadastral_numbers": [A, B]}
    )
    asyncio.run(c.enrich_lot(item))
    assert item.cadastral_number is None and item.raw_data["cadastral_numbers"] == [
        A,
        B,
    ]


def test_geo_total_includes_list_only(monkeypatch):
    monkeypatch.setattr(
        "bankrotai.services.geo_backfill.network_health_snapshot", lambda: {}
    )
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(
            ProcessedLot(
                external_id="list-only",
                source="test",
                source_system="test",
                title="Комплекс имущества",
                description="",
                category="commercial",
                auction_status="active",
                cadastral_number=None,
                cadastral_numbers=[A, B],
                address=None,
            )
        )
        db.commit()
        progress = geocoding_progress(db)
        # Отдельный показатель всех продаж тоже допустим при разделении двух метрик.
        assert progress.get("all_sales_total", progress["total"]) == 1, {
            k: progress.get(k)
            for k in ("total", "geocoded", "percent", "deferred_bad_input")
        }


def test_building_suffix_is_not_lost():
    assert property_number("с. Маклино, ул. Центральная, д. 77-А") == normalize_house(
        "77А"
    )


def test_cadastral_marker_is_inside_concave_plot():
    from bankrotai.services.geo_geometry import centroid_from_geometry

    # Г-образный участок. Северо-восточный прямоугольник за пределами объекта.
    ring = [
        [39.0, 57.0],
        [39.04, 57.0],
        [39.04, 57.01],
        [39.01, 57.01],
        [39.01, 57.04],
        [39.0, 57.04],
        [39.0, 57.0],
    ]
    lat, lon = centroid_from_geometry({"type": "Polygon", "coordinates": [ring]})
    assert lat is not None and lon is not None
    assert 39.0 <= lon <= 39.04 and 57.0 <= lat <= 57.04
    assert lon <= 39.01 or lat <= 57.01, (lat, lon)


def test_changed_detail_identity_never_becomes_a_fresh_observation():
    class ChangedIdentity:
        detail_enrichment_version = 1

        async def enrich_lot(self, item):
            return replace(item, external_id="other", address="Чужой адрес")

    item = listing("etp-profit.ru", "etp-profit.ru:oaof-24154-42387")
    with pytest.raises(ValueError):
        asyncio.run(
            refresh_detail_evidence(item, ChangedIdentity(), asyncio.Semaphore(1))
        )
    assert item.address is None and "detail_fetched_at" not in item.raw_data


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Кадастровый номер 76 : 23 : 050309 : 1108", [A]),
        ("Строка с лишней цифрой 176:23:050309:1108", []),
        ("Дом 76:23:050309:1108 и участок 76:23:050309:2209", [A, B]),
    ],
)
def test_common_cadastre_boundaries(text, expected):
    from bankrotai.extractors import extract_cadastral_numbers

    assert extract_cadastral_numbers(text) == expected


def test_work_cache_key_changes_with_nspdmps_policy(monkeypatch):
    from bankrotai.services.geo_backfill import GeoWorkItem, _work_key

    item = GeoWorkItem(
        1, A, [A], None, "Участок", "Описание", "Ярославская область", "76"
    )
    monkeypatch.setenv("GEO_BULK_NSPDMPS_FALLBACK", "false")
    first = _work_key(item)
    monkeypatch.setenv("GEO_BULK_NSPDMPS_FALLBACK", "true")
    assert first != _work_key(item)


def test_manifest_detects_identity_replay_and_cursor_loop():
    from bankrotai.services.sale_evidence import Walk
    from bankrotai.connectors.base import ConnectorPage

    walk = Walk("etp-profit.ru")
    page = ConnectorPage([listing("etp-profit.ru", "same")], "2", {"body_sha256": "abc"})
    walk.page(None, page)
    with pytest.raises(RuntimeError, match="cycle"):
        walk.page("2", page)
    with pytest.raises(RuntimeError, match="repeated"):
        walk.page("2", ConnectorPage(page.items, "3", {"body_sha256": "other"}))


def test_evidence_subtracts_holes_and_does_not_connect_polygons():
    from bankrotai.services.geo_geometry import centroid_from_geometry
    outer = [[38, 56], [42, 56], [42, 60], [38, 60]]
    hole = [[39, 57], [41, 57], [41, 59], [39, 59]]
    second = [[45, 52], [46, 52], [46, 53], [45, 53]]
    lat, lon = centroid_from_geometry({"type": "MultiPolygon", "coordinates": [[outer, hole], [second]]})
    assert 38 < lon < 42 and 56 < lat < 60
    assert not (39 <= lon <= 41 and 57 <= lat <= 59)


def test_independent_reference_and_chain_required():
    from bankrotai.services.sale_audit import compare_reference
    page = {"cursor": None, "next": None, "pagination": "terminal",
            "rows": [{"id": "a", "outcome": "accepted"}, {"id": "b", "outcome": "excluded_share_or_heritage"}]}
    assert compare_reference([page], ["a"])["verified"]
    assert not compare_reference([page], ["a", "b"])["verified"]
    assert not compare_reference([{**page, "cursor": "3"}], ["a"])["verified"]
    assert not compare_reference([{**page, "pagination": "unknown"}], ["a"])["verified"]
    assert not compare_reference([], [])["verified"]


def test_two_attachment_pages_keep_lot_boundary_and_detect_changed_file(monkeypatch):
    from bankrotai.services import sale_resolution as worker
    monkeypatch.setattr(worker, "inspect_page", lambda blob, page: (f"Лот №1 Участок {A}\nЛот №2 Здание {B}", "ocr", 2))
    facts = {"documents": [{"scope": "noticeAttachments", "lot": 2, "fileId": "abc"}]}
    output = {}
    assert worker.document_step(facts, output, lambda _: b"original")
    with pytest.raises(ValueError, match="document_changed"):
        worker.document_step(facts, output, lambda _: b"replacement")
    assert not worker.document_step(facts, output, lambda _: b"original")
    assert [p["numbers"] for p in output["pages"]] == [[B], [B]]
    assert all(p["state"] == "review" for p in output["pages"])


def test_two_assets_observed_separately():
    from bankrotai.services.sale_evidence import facts_for
    from bankrotai.services.sale_resolution import locate
    from bankrotai.geo import CadastralObjectResult
    sample = listing("torgi.gov.ru", "id", address="г. Ярославль, д. 77-А",
                     raw_data={"cadastral_numbers": [A, B]})
    facts = facts_for(sample)
    assert all(v["address"] is None for v in facts["objects"])
    def exact(**kw):
        return CadastralObjectResult(kw["cadastral_number"], cadastral_number=A,
            lat=57.6, lon=39.8, source="nspd", confidence="high")
    states = [locate(asset, facts, exact)["state"] for asset in facts["objects"]]
    assert states == ["matched_number", "conflict"]


@pytest.mark.parametrize("source", connector_registry.source_ids())
def test_filtered_inventory_across_registry(source):
    assert not is_sale_real_estate_lot(listing(source, "id", title="Доля 1/2 в квартире"))
    assert not is_sale_real_estate_lot(listing(source, "id", title="Здание — объект культурного наследия"))


def test_only_requested_full_clean_walk_counts():
    from bankrotai.services.ingestion_models import SourceSyncResult
    from bankrotai.services.ingestion_incremental import checkpoint_payload
    result = SourceSyncResult("torgi.gov.ru", status="success", catalogue_end_reached=True)
    assert not checkpoint_payload(result)["catalogue_walk_complete"]
    result.full_walk_requested = True
    assert checkpoint_payload(result)["catalogue_walk_complete"]
    result.resumed_from_run_id = "partial"
    assert not checkpoint_payload(result)["catalogue_walk_complete"]


def test_only_verified_nonconflicting_detail_can_supplement_geo():
    from bankrotai.services.sale_evidence import facts_for, resolution_inputs
    original = facts_for(listing("torgi.gov.ru", "id", address=None, cadastral_number=None))
    fresh = facts_for(listing("torgi.gov.ru", "id", address="ул. Мира, 1", cadastral_number=A))
    assert resolution_inputs(original, {"fresh": fresh}) == original
    fresh["identity_verified"] = True
    merged = resolution_inputs(original, {"fresh": fresh})
    assert merged["objects"] == [{"cadastre": A, "address": "ул. Мира, 1"}]
    assert original["address"] is None
    conflict = dict(fresh, objects=[{"cadastre": B, "address": None}])
    assert resolution_inputs(merged, {"fresh": conflict}) == merged


def test_resume_needs_contiguous_runs_and_exact_checkpoint():
    from bankrotai.services.sale_audit import recent_cycles, validate_chain
    from bankrotai.services.sale_evidence import digest
    cp = {"filter_signature": "v", "resume_cursor": "b", "connector_checkpoint": {"at": "b"}}
    first = SimpleNamespace(sync_run_id="a", items_failed=0, status="partial", checkpoint_json=cp)
    last = SimpleNamespace(sync_run_id="b", items_failed=0, status="success", checkpoint_json={
        "filter_signature": "v", "catalogue_end_reached": True, "resumed_from_run_id": "a"})
    pages = [[dict(filter="v", next="b", checkpoint_sha256=digest({"at": "b"}))],
             [dict(filter="v", cursor="b")]]
    assert list(recent_cycles([last, first])) == [[first, last]]
    assert validate_chain([first, last], pages)
    assert not validate_chain([last], pages[1:])
    cp["connector_checkpoint"]["at"] = "x"
    assert not validate_chain([first, last], pages)


def test_report_requires_three_independent_inventories_and_ignores_fast_refresh():
    from bankrotai.db import LotSyncRun, LotSyncSourceRun, SalePage
    from bankrotai.services.sale_audit import survey
    source = "bidexpert.ru"
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for key in ("one", "two", "three", "fast"):
            db.add(LotSyncRun(id=key, trigger_type="test", status="success"))
            db.add(LotSyncSourceRun(sync_run_id=key, source_system=source, status="success",
                checkpoint_json={"full_walk_requested": key != "fast", "filter_signature": "v",
                                 "catalogue_end_reached": True}))
            if key != "fast":
                db.add(SalePage(run_id=key, source=source, ordinal=1,
                    evidence={"cursor": None, "next": None, "pagination": "terminal", "filter": "v",
                              "rows": [{"id": "a", "outcome": "accepted"}]}))
        db.commit()
        refs = {source: {key: ["a"] for key in ("one", "two", "three")}}
        assert survey(db, refs)["sources"][source]["three_verified"]
        refs[source]["one"].append("b")
        assert not survey(db, refs)["sources"][source]["three_verified"]
