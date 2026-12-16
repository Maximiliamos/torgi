"""Regression coverage for the BAT-308 scraper filtering extraction."""

from types import SimpleNamespace

from bankrotai import scrapers
from bankrotai.services import real_estate_filter


def lot(*, category="land", title="Земельный участок", description="", auction_type=None, raw_data=None):
    return SimpleNamespace(
        category=category,
        title=title,
        description=description,
        address=None,
        auction_type=auction_type,
        raw_data=raw_data or {},
    )


def test_scraper_keeps_legacy_function_identity() -> None:
    assert scrapers.is_real_estate_lot is real_estate_filter.is_real_estate_lot
    assert scrapers.is_sale_real_estate_lot is real_estate_filter.is_sale_real_estate_lot
    assert scrapers.has_disallowed_real_estate_terms is real_estate_filter.has_disallowed_real_estate_terms


def test_sale_filters_preserve_real_estate_and_rental_rules() -> None:
    assert scrapers.is_sale_real_estate_lot(lot())
    assert not scrapers.is_sale_real_estate_lot(lot(auction_type="аренда"))
    assert not scrapers.is_sale_real_estate_lot(lot(title="Доля земельного участка"))
    assert not scrapers.is_sale_real_estate_lot(lot(title="Памятник архитектуры"))
    assert not scrapers.is_real_estate_lot(lot(category="vehicle", title="Автомобиль"))


def test_filter_falls_back_to_source_category_metadata() -> None:
    assert scrapers.is_real_estate_lot(lot(category="other", title="лот", raw_data={"categories": ["Земельный участок"]}))
    assert not scrapers.is_real_estate_lot(lot(category="other", title="автомобиль", raw_data={}))


def test_participation_terms_do_not_make_an_unknown_item_land():
    assert not scrapers.is_real_estate_lot(lot(category="other",title="Лот 1",description="Участник торгов подает заявку на участие"))
    assert scrapers.is_real_estate_lot(lot(category="other",title="Участок № 1"))


def test_industrial_section_is_not_a_land_plot_even_with_old_property_category():
    assert not scrapers.is_real_estate_lot(lot(category="land",title="ЖБЦ пл. № 2 Линия концевого участка № 2 СПР-20"))


def test_receivable_secured_by_property_is_not_the_sale_of_that_property() -> None:
    claim = lot(category="receivables", title="Право требования по ДДУ на квартиру",
                description="Земельный участок, кадастровый номер 76:17:204401:372")
    assert not scrapers.is_real_estate_lot(claim)
    assert not scrapers.is_sale_real_estate_lot(claim)


def test_sale_with_occupants_is_kept_but_lease_transaction_is_excluded() -> None:
    assert scrapers.is_sale_real_estate_lot(lot(title="Комната", description="Лица, сохраняющие право пользования жилым помещением"))
    assert scrapers.is_sale_real_estate_lot(lot(title="Здание продается, участок находится в аренде"))
    assert not scrapers.is_sale_real_estate_lot(lot(description="Право на заключение договора аренды земельного участка"))
    assert not scrapers.is_sale_real_estate_lot(lot(description="Предоставление в аренду земельного участка"))


def test_sale_with_rent_amount_is_not_a_rental_transaction():
    assert scrapers.is_sale_real_estate_lot(lot(
        title="Продаётся нежилое помещение", category="commercial",
        description="Обременение: договор аренды, размер ежемесячной арендной платы 10 000 руб.",
    ))
    assert scrapers.is_sale_real_estate_lot(lot(
        title="Помещение", category="commercial",
        description="Размер арендной платы 20 000 руб.", raw_data={"typeTransaction": {"code": "SALE"}},
    ))
    assert not scrapers.is_sale_real_estate_lot(lot(
        title="Земельный участок", description="Размер арендной платы 20 000 руб.",
    ))
    assert not scrapers.is_sale_real_estate_lot(lot(
        title="Продажа права аренды земельного участка",
        description="По действующему договору аренды размер арендной платы 20 000 руб.",
    ))
    assert not scrapers.is_sale_real_estate_lot(lot(
        title="Продажа нежилого помещения", category="commercial",
        raw_data={"raw": {"typeTransaction": {"code": "RENT"}}},
        description="Действующий договор аренды",
    ))
