import asyncio
from dataclasses import replace
from decimal import Decimal

from sqlalchemy import select

from bankrotai.bidexpert import BidExpertClient
from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.logic import persist_lot
from bankrotai.services.map_auction_dates import MapAuctionDateRefresh
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.source_auction_facts import source_price_checked_at, trusted_preview_raw
from test_gis_batch_persistence import sessions


URL = "https://bidexpert.ru/bids/lot/?n=812"
CAD = "76:23:050202:281"
IMAGE = "https://bidexpert.ru/lot_images/example.jpg"


def field(label, value):
    return f'<div class="bid-card-content-item"><div class="title">{label}:</div><div class="content">{value}</div></div>'


def exact(*, title="Нежилое помещение", description=None, amount="152 575,00 ₽", extra="",
          location="Ярославская область", form="Электронный аукцион"):
    description = description or (
        f"Нежилое помещение, кадастровый номер {CAD}, адрес: "
        "Ярославская область, г. Ярославль, ул. Садовая, д.3.Ссылка на объект торгов https://example.com/"
    )
    html = (
        '<head><title>Карточка, лот №812</title></head><body><div class="bid-info">'
        f'<div class="section-title">{title}</div><div class="bid-card">'
        + field("Описание лота", description)
        + field("Месторасположение", location)
        + field("Начальная цена", amount)
        + field("Форма проведения торгов", form)
        + field("Статус", "Прием заявок")
        + extra +
        f'</div><div class="bid-gallery"><a data-fancybox="gallery" href="{IMAGE}">Фото</a></div></div></body>'
    )
    return BidExpertClient().parse_detail_html(html, lot_id="812", endpoint=URL)


def listed(lot):
    return replace(lot, title="Нежилое помещение", description="Нежилое помещение", address=None,
                   start_price=None, detail_level="search", raw_data={"source_category": "realty"})


def wave(factory, lot, *, scheduled=True, refresh_card_facts=False):
    class Detail:
        capabilities = frozenset({"detail"})
        async def fetch_lot(self, external):
            assert external == lot.external_id
            return lot

    from bankrotai.services.map_auction_dates import date_refresh_specs
    service = MapAuctionDateRefresh(factory, connector_factory=lambda _: Detail(), interval=0,
                                    include_unmapped=True, refresh_closures=True, scheduled=scheduled,
                                    refresh_card_facts=refresh_card_facts)
    service._access_error = lambda *_: None
    run = service.create_run(triggered_by="test", trigger_type="auction_dates", total_sources=1)
    result = asyncio.run(service.run(run, date_refresh_specs(factory, include_unmapped=True)))
    return {**result, "run_id": run}


def test_scoped_exact_price_and_address_ignore_related_cards_and_junk():
    other = f'<div class="recommendations">{field("Начальная цена", "100 ₽")}</div>'
    lot = exact(extra=other)
    assert lot.start_price == 152575
    assert lot.address == "Ярославская область, г. Ярославль, ул. Садовая, д.3"
    assert exact(extra=field("Начальная цена", "100 ₽")).start_price is None
    assert exact(amount="от 49 999 ₽ до 50 000 ₽").start_price is None
    assert exact(amount="0,00 ₽", description=f"Нежилое помещение, кадастровый номер {CAD}",
                 location="Ярославская область, область Ярославская").address is None


def test_scheduled_exact_card_facts_survive_sparse_catalogue_and_are_visible_to_map():
    lot = exact()
    factory = sessions()
    with factory() as db:
        initial = persist_lot(db, listed(lot))
        initial.current_geo_lat, initial.current_geo_lon = 57.6, 39.9
        initial.current_geo_source = "manual"
        db.commit()
    manual = sessions()
    with manual() as db:
        persist_lot(db, listed(lot))
        db.commit()
    assert wave(manual, lot, scheduled=False)["bidexpert_card_facts"] == {}
    with manual() as db:
        assert db.scalar(select(SourceLot)).raw_data["map_auction_dates_refresh"]["bidexpert_facts_checked"] is False
    result = wave(factory, lot)
    assert result["bidexpert_card_facts"] == {"start_price": 1, "bidexpert_gallery_v1": 1}
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    with factory() as db:
        projection = db.scalar(select(ProcessedLot))
        source = db.scalar(select(SourceLot))
        assert source.start_price == projection.start_price == Decimal("152575.00")
        assert source_price_checked_at(source, "start_price", projection.start_price) is not None
        assert trusted_preview_raw(source)["image_urls"] == [IMAGE]
        assert projection.current_geo_source == "manual" and projection.current_geo_lat == 57.6
        assert projection.address is None
    from bankrotai.services.batch_persistence import persist_changed_lots_batch
    with factory() as db:
        persist_changed_lots_batch(db, [listed(lot)], result["run_id"])
        db.commit()
    with factory() as db:
        projection = db.scalar(select(ProcessedLot))
        source = db.scalar(select(SourceLot))
        assert source.start_price == projection.start_price == Decimal("152575.00")
        assert trusted_preview_raw(source)["image_urls"] == [IMAGE]


def test_positive_lease_proof_survives_generic_listing_without_archiving_source():
    lot = exact(title="Право заключения договора аренды помещения")
    assert lot.raw_data.get("typeTransaction") == "LEASE"
    assert not is_sale_real_estate_lot(lot)
    assert is_sale_real_estate_lot(exact(description="Помещение продаётся. Земля под ним в аренде."))
    assert not is_sale_real_estate_lot(exact(title="Земельный участок",
        form="Сообщение о предоставлении (реализации)", description="Предоставление земельного участка в аренду"))
    factory = sessions()
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    assert wave(factory, lot)["bidexpert_card_facts"] == {"source_sale_eligibility": 1}
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    with factory() as db:
        source = db.scalar(select(SourceLot))
        projection = db.scalar(select(ProcessedLot))
        assert source.raw_data["source_sale_eligibility"] is False
        assert source.raw_data["source_sale_eligibility_evidence"]["reason"] == "bidexpert_exact_lease"
        assert not projection.is_archived and projection.start_price is None


def test_exact_address_repair_keeps_only_an_independently_verified_same_asset_point():
    from bankrotai.db import LotGeoSnapshot, utc_now

    lot = exact()
    factory = sessions()
    with factory() as db:
        initial = persist_lot(db, listed(lot))
        initial.region_code = "76"
        initial.current_geo_lat, initial.current_geo_lon = 57.6, 39.9
        initial.current_geo_source = "nspd"
        initial.current_geo_observed_at = utc_now()
        initial.current_geo_confidence = "high"
        initial.geo_input_hash = "old-input"
        db.add(LotGeoSnapshot(
            lot_id=initial.id, geo_source="nspd", geo_method="cadastre", geo_confidence="high",
            centroid_lat=57.6, centroid_lon=39.9, observed_at=initial.current_geo_observed_at,
            metadata_json={"cadastral_number": CAD, "query": CAD, "source": "nspd",
                           "status": "GEOCODED", "info": {"Кадастровый номер": CAD}},
        ))
        db.commit()
    assert wave(factory, lot)["bidexpert_card_facts"]["address"] == 1
    with factory() as db:
        projection = db.scalar(select(ProcessedLot))
        source = db.scalar(select(SourceLot))
        assert source.address == projection.address == lot.address
        assert (projection.current_geo_lat, projection.current_geo_lon) == (57.6, 39.9)
        assert projection.needs_geo_check and projection.geo_input_hash is None


def test_card_fact_only_refresh_invalidates_map_without_claiming_a_closure(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, Mock

    from bankrotai.services import date_dispatch as dispatch

    monkeypatch.setattr(dispatch, "date_refresh_specs", lambda *_a, **_kw: ["bidexpert.ru"])
    service = Mock()
    service.create_run.return_value = "wave"
    service.run = AsyncMock(return_value={"bidexpert_card_facts": {"start_price": 1}})
    monkeypatch.setattr(dispatch, "MapAuctionDateRefresh", Mock(return_value=service))
    connection, dirty, task = MagicMock(), Mock(), Mock()
    monkeypatch.setattr("redis.Redis.from_url", Mock(return_value=connection))
    result = dispatch.run_date_refresh(task, sessions(), SimpleNamespace(
        api_read_only=False, redis_url="redis://localhost"), dirty, scheduled=True)
    assert result["map_dataset_build"] == {"status": "dirty"}
    actual = connection.__enter__.return_value
    dirty.assert_called_once_with(actual)
    actual.set.assert_not_called()
    task.apply_async.assert_not_called()


def test_sparse_list_cannot_retain_a_price_with_corrupted_exact_receipt():
    from bankrotai.services.bidexpert_exact_card_facts import retained_exact_initial_price

    lot = exact()
    factory = sessions()
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    assert wave(factory, lot)["bidexpert_card_facts"]["start_price"] == 1
    with factory() as db:
        source = db.scalar(select(SourceLot))
        assert retained_exact_initial_price(source, listed(lot)) == source.start_price
        source.raw_data["verified_source_fields"]["start_price"]["checked_at_utc"] = "stale"
        assert retained_exact_initial_price(source, listed(lot)) is None


def test_lease_subject_in_description_beats_generic_heading_but_not_existing_encumbrance():
    mixed = field("Вид торгов", "Аренда и продажа земельных участков")
    for subject in (
        "Право аренды земельного участка из состава земель сельскохозяйственного назначения",
        "Земельный участок площадью 890 кв. м, в аренду сроком на 20 лет",
        "Земельный участок для ИЖС. Вид права – аренда сроком на 20 лет",
        "Извещение о намерении предоставить в аренду на 20 лет земельный участок",
        "Аукцион на право заключения договора аренды помещения",
        "Ежегодная арендная плата за находящийся в государственной собственности участок",
        "Земельный участок. Начальная цена арендной платы в год за земельный участок – 2700 рублей",
        "Выкуп права аренды",
        "Объектом аренды является нежилое помещение",
    ):
        lot = exact(title="Земельный участок", description=subject, extra=mixed)
        assert lot.raw_data.get("typeTransaction") == "LEASE", subject
        assert not is_sale_real_estate_lot(lot)
    for sale in ("Продажа здания. Земельный участок передан в аренду сроком на 5 лет.",
                 "Помещение продаётся с обременением. Договор аренды действует до 2030 года.",
                 "Земельный участок предоставляется в собственность или в аренду сроком на 20 лет.",
                 "Продажа земельного участка. Объект аренды ранее был передан арендатору."):
        assert exact(description=sale, extra=mixed).raw_data.get("typeTransaction") is None


def test_review_does_not_hide_verified_price_or_lease_and_remains_unchanged():
    for lot, rental in ((exact(), False), (exact(title="Аренда помещения"), True)):
        factory = sessions()
        with factory() as db:
            projection = persist_lot(db, listed(lot))
            projection.review_status = "rejected"
            db.commit()
        wave(factory, lot)
        with factory() as db:
            projection = db.scalar(select(ProcessedLot))
            source = db.scalar(select(SourceLot))
            assert projection.review_status == "rejected" and not projection.is_archived
            if rental:
                assert source.raw_data["source_sale_eligibility"] is False
                assert projection.start_price is None
            else:
                assert projection.start_price == source.start_price == Decimal("152575")
                assert trusted_preview_raw(source)["image_urls"] == [IMAGE]
                assert source.raw_data["map_auction_dates_refresh"]["gallery_observed"] is True


def test_stored_bidexpert_lease_is_hidden_before_another_detail_request():
    from bankrotai.services.map_property_eligibility import map_property_eligible

    row = {"identity_source_system": "bidexpert.ru", "category": "realty",
           "title": "Нежилое помещение", "address": "г. Москва, ул. Садовая, д. 5"}
    assert map_property_eligible({**row, "description": "Продажа помещения. Срок аренды 10 лет."})
    assert map_property_eligible({**row, "title": "Продажа нежилого помещения",
                                  "description": "Действует договор. Срок аренды 10 лет."})
    assert not map_property_eligible({**row, "description": "Нежилое помещение. Срок аренды –364 дня"})
    assert not map_property_eligible({**row, "title": "Лот №123 Москва Прием заявок 300 ₽ Подача заявок до: "
                                      "12-12-2026 (1 день) Недвижимость аренда нежилого помещения"})


def test_empty_gallery_can_be_repaired_from_verified_card():
    lot = exact()
    factory = sessions()
    with factory() as db:
        persist_lot(db, listed(lot))
        source = db.scalar(select(SourceLot))
        source.raw_data = {**source.raw_data, "bidexpert_gallery_v1": {"image_urls": []}}
        db.commit()
    assert wave(factory, lot)["bidexpert_card_facts"]["bidexpert_gallery_v1"] == 1
    with factory() as db:
        assert trusted_preview_raw(db.scalar(select(SourceLot)))["image_urls"] == [IMAGE]


def test_municipal_rent_terms_and_existing_rights_on_sale():
    from bankrotai.services.bidexpert_sale import lease_offer
    for offer in (
        "Продажа права на заключение договора аренды земельного участка",
        "Аукцион на право заключения договоров аренды земельного участка",
        "Земельный участок, сроком аренды на 20 лет.",
        "Земельный участок в аренду, для ведения подсобного хозяйства",
        "Земельный участок в аренду",
        "Земельный участок в арендуемое пользование",
        "Извещение о возможности предоставления на праве аренды сроком на 20 лет",
        "Начальная стоимость права аренды земельного участка составляет 12000 руб.",
        "Земельный участок. Срок аренды участка 20 лет.",
        "Помещение. Состояние объектов аренды – хорошее",
        "Земельный участок для строительства в аренду сроком на 20 лет",
        "Земельный участок, передаваемый в аренду в целях оказания услуг",
    ):
        assert lease_offer("Объект недвижимости", offer), offer
    for sale in (
        "Помещение передано в аренду сроком на 5 лет",
        "Здание, участок под которым передан в аренду",
        "Помещение, обременение права: аренда. Срок аренды 5 лет",
        "Жилой дом, зарегистрирована аренда участка",
        "Земля в собственность или в аренду",
        "Продажа здания и право аренды земельного участка под ним",
        "Право заключения договора купли-продажи здания, находящегося в аренде",
    ):
        assert not lease_offer("Объект недвижимости", sale), sale


def test_provider_non_sale_category_and_mixed_land_notices():
    non_sale = field("Вид торгов", "Аренда, безвозмездное пользование, доверительное управление имуществом, иные договоры")
    assert not is_sale_real_estate_lot(exact(extra=non_sale))
    mixed = field("Вид торгов", "Аренда и продажа земельных участков")
    assert is_sale_real_estate_lot(exact(extra=mixed))
    for offer in ("Участок из земель населенных пунктов в аренду общей площадью 2620 кв.м.",
                  "Предоставление земельного участка для заключения договора аренды",
                  "Участок для строительства индивидуального жилого дома на праве аренды;",
                  "Обременений нет. Целевое назначение арендуемого имущества: склад"):
        assert not is_sale_real_estate_lot(exact(description=offer, extra=mixed))


def test_sparse_detail_keeps_exact_photos_and_counts_zero_not_as_price():
    lot = exact(title="Участокнеобразованный", description="Условный номер 74:21:0801010:ЗУ1",
                amount="0,00 ₽", location="Челябинская область")
    assert lot.start_price is None
    factory = sessions()
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    result = wave(factory, lot)
    assert result["bidexpert_observations"] == {"price_zero": 1, "gallery_found": 1}
    with factory() as db:
        source = db.scalar(select(SourceLot))
        assert source.start_price is None
        assert trusted_preview_raw(source)["image_urls"] == [IMAGE]


def test_forest_use_is_not_a_property_sale_or_photo_source():
    lot = exact(title="Лот № 29", description="Чойское лесничество, лесосека № 2",
                extra=field("Вид торгов", "Аренда лесных участков и продажа лесных насаждений"))
    assert not is_sale_real_estate_lot(lot)
    factory = sessions()
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    result = wave(factory, lot)
    assert result["bidexpert_card_facts"] == {"source_sale_eligibility": 1}
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
        raw = db.scalar(select(SourceLot)).raw_data
        assert raw["source_sale_eligibility"] is False
        assert "bidexpert_gallery_v1" not in raw


def test_abbreviated_plot_with_single_cadastral_identity():
    text = "Зем. уч., общ.пл. 40 001 кв.м., к/н: 50:30:0040103:147"
    lot = exact(title=text, description=text)
    assert lot.category == "land" and is_sale_real_estate_lot(lot)
    assert exact(amount="цена по запросу").raw_data["initial_price_state"] == "invalid"


def _wave(service, ids, result):
    from bankrotai.services.date_review_budget import wave_ids
    return wave_ids(ids, result, service.limit_per_source, service.adaptive_budget, service.waiting_sources)


def test_scheduled_review_extends_only_after_waiting_sources_start():
    from types import SimpleNamespace
    service = MapAuctionDateRefresh(sessions(), scheduled=True)
    result = SimpleNamespace(source_system="bidexpert.ru", items_failed=0)
    service.waiting_sources = {"other.ru"}
    ids = list(range(1200))
    assert list(_wave(service, ids, result)) == ids[:500]
    wave_ids = _wave(service, ids, result)
    assert [next(wave_ids) for _ in range(500)] == ids[:500]
    service.waiting_sources.clear()
    assert list(wave_ids) == ids[500:1000]
    assert list(_wave(service, ids, result)) == ids[:1000]
    result.items_failed = 1
    assert list(_wave(service, ids, result)) == ids[:500]


def test_extension_preserves_explicit_manual_and_other_source_limits():
    from types import SimpleNamespace
    for source, options, expected in (
        ("bidexpert.ru", {"scheduled": True, "limit_per_source": 500}, 500),
        ("bidexpert.ru", {"scheduled": True, "limit_per_source": 25}, 25),
        ("bidexpert.ru", {"scheduled": False}, 500),
        ("other.ru", {"scheduled": True}, 500),
    ):
        service = MapAuctionDateRefresh(sessions(), **options)
        result = SimpleNamespace(source_system=source, items_failed=0)
        assert list(_wave(service, range(1200), result)) == list(range(expected))


def test_verified_fractional_interest_does_not_return_as_whole_property():
    lot = exact(title="1/5 доля в праве общей долевой собственности на жилое помещение")
    factory = sessions()
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    assert wave(factory, lot)["bidexpert_card_facts"]["source_sale_eligibility"] == 1
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    with factory() as db:
        source = db.scalar(select(SourceLot))
        assert source.raw_data["source_sale_eligibility"] is False
        assert source.raw_data["source_sale_eligibility_evidence"]["reason"] == "bidexpert_exact_share"
        assert not source.is_archived


def test_dispatch_continuation_applies_verified_price_without_scheduled_budget():
    factory = sessions()
    lot = exact()
    with factory() as db:
        persist_lot(db, listed(lot))
        db.commit()
    result = wave(factory, lot, scheduled=False, refresh_card_facts=True)
    assert result["bidexpert_card_facts"]["start_price"] == 1
    with factory() as db:
        source = db.scalar(select(SourceLot))
        assert source.start_price == db.scalar(select(ProcessedLot)).start_price == lot.start_price
        assert source.raw_data["map_auction_dates_refresh"]["bidexpert_facts_checked"] is True
