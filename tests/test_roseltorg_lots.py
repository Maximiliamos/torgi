import asyncio
from types import SimpleNamespace

import pytest

from bankrotai.connectors.etp_sources.common import SourceSchemaError
from bankrotai.connectors.etp_sources.roseltorg import has_next
from bankrotai.connectors.registry import connector_registry
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot


def card():
    return """<div class="lot__content">
      <div data-feature-favorite-lots-procedure-number="SALE-12" data-feature-favorite-lots-lot-number="1"></div>
      <h1 class="lot__title-text">Нежилое помещение</h1><a class="lot__category">Покупка</a>
      <div class="lot__text">Месторасположение: г. Москва, ул. Садовая, дом 5; Категория имущества: Нежилое</div>
      <span class="field-copyable">77:02:0020008:2010</span>
      <div class="lot-sidebar__price"><div class="lot-price__title">Начальная цена</div>
      <div class="lot-sidebar__price-nums">28 205 000 ,00 ₽</div><div>500 ₽ за м²</div></div>
      <div class="lot-sidebar__status--acceptance">Прием заявок</div>
    </div><div class="card-lot">11:11:123456:123</div>""" + "".join(
        f'<div><div><span class="data-table__title">{k}</span></div><div class="data-table__info">{v}</div></div>'
        for k, v in [("Публикация извещения", "11.12.26 20:00 (МСК)"),
                     ("Дата и время окончания приёма заявок", "до 25.01.27 15:00 (МСК)"),
                     ("Проведение торгов", "03.02.27 10:00 (МСК)")])


def test_commission_preserves_calendar_without_reopening_or_closing(monkeypatch):
    html = card().replace('lot-sidebar__status--acceptance">Прием заявок',
                          'lot-sidebar__status lot-sidebar__status--inwork">Работа комиссии')
    detail = fetch(monkeypatch, html)
    assert detail.auction_status == "unknown"
    assert detail.application_deadline.isoformat() == "2027-01-25T15:00:00"
    assert detail.application_start_at is None
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html.replace("Работа комиссии", "Ошибка"))
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html.replace("--inwork", "--inwork lot-sidebar__status--acceptance"))


def fetch(monkeypatch, html):
    connector = connector_registry.create("roseltorg.ru")
    def request(method, url, **kwargs):
        assert url == "https://www.roseltorg.ru/procedure/SALE-12/1"
        return SimpleNamespace(content=html.encode())
    monkeypatch.setattr(connector, "_read_request", request)
    return asyncio.run(connector.fetch_lot("roseltorg.ru:SALE-12-1"))


def test_explicit_moscow_application_range(monkeypatch):
    html = card().replace("Дата и время окончания приёма заявок", "Период приема заявок").replace(
        "до 25.01.27 15:00", "с 12.12.2026 10:00 по 25.01.2027 15:00")
    item = fetch(monkeypatch, html)
    assert item.application_start_at.isoformat() == "2026-12-12T10:00:00"
    assert item.application_deadline.isoformat() == "2027-01-25T15:00:00"
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html.replace("12.12.2026", "12.12.2027"))


def test_individual_sale_is_scoped_and_publication_is_not_application_start(monkeypatch):
    item = fetch(monkeypatch, card())
    assert item.start_price == 28205000 and item.application_start_at is None
    assert item.application_deadline.isoformat() == "2027-01-25T15:00:00"
    assert item.auction_at.isoformat() == "2027-02-03T10:00:00"
    assert item.cadastral_number == "77:02:0020008:2010"
    assert is_sale_real_estate_lot(item)
    assert not is_sale_real_estate_lot(fetch(monkeypatch, card().replace("Покупка", "Аренда")))


@pytest.mark.parametrize("old,new", [("SALE-12", "SALE-13"), ("МСК", "UTC"), ("Покупка", "Нет данных")])
def test_bad_proof_rejected(monkeypatch, old, new):
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, card().replace(old, new))


def test_excludes_deadlines_from_recommendations(monkeypatch):
    recommendation = (
        '<div class="card-lot"><div><div><span class="data-table__title">'
        'Дата и время окончания приёма заявок</span></div>'
        '<div class="data-table__info">22.01.27 17:00 (МСК)</div></div></div>'
    )
    assert fetch(monkeypatch, card() + recommendation).application_deadline.isoformat() == "2027-01-25T15:00:00"
    without_own_deadline = card().replace("Дата и время окончания приёма заявок", "Другая дата")
    with pytest.raises(SourceSchemaError, match="timeline"):
        fetch(monkeypatch, without_own_deadline + recommendation)


def test_multi_asset_card_does_not_nominate_first_cadastre(monkeypatch):
    html = card().replace("77:02:0020008:2010", "77:02:0020008:2010; 77:02:0020008:2011")
    item = fetch(monkeypatch, html)
    assert item.cadastral_number is None
    assert item.raw_data["cadastral_numbers"] == ["77:02:0020008:2010", "77:02:0020008:2011"]


def test_button_cursor_is_zero_based_and_bound_to_current_page():
    html = """<div class="search-category__pagination"><nav class="pagination">
    <button class="pagination__link--active">Текущая страница 1</button>
    <button class="pagination__btn--next" data-href="?sale=2&amp;page=1">Следующая</button>
    </nav></div>"""
    assert has_next(html.encode(), 1)
    with pytest.raises(SourceSchemaError):
        has_next(html.encode(), 2)
    with pytest.raises(SourceSchemaError):
        has_next(html.replace("page=1", "page=4").encode(), 1)


@pytest.mark.parametrize(("label", "expected"), [
    ("Прием заявок приостановлен", "paused"),
    ("Прием заявок окончен", "unknown"),
    ("Торги завершены", "unknown"),
])
def test_appearance_of_acceptance_badge_cannot_override_its_status_text(monkeypatch, label, expected):
    detail = fetch(monkeypatch, card().replace(">Прием заявок</div>", f">{label}</div>"))
    assert detail.auction_status == expected
    assert detail.raw_data["source_status_text"] == label


def test_invalid_calendar_clock_is_a_scoped_schema_error(monkeypatch):
    with pytest.raises(SourceSchemaError, match="calendar clock"):
        fetch(monkeypatch, card().replace("25.01.27", "31.02.27"))


def test_purchase_filter_and_explicit_start(monkeypatch):
    assert "sale=3&" in connector_registry.create("roseltorg.ru").profile.listing_url
    assert fetch(monkeypatch, card()).application_start_at is None
    item = fetch(monkeypatch, card().replace("Публикация извещения", "Дата и время начала приёма заявок"))
    assert item.application_start_at.isoformat() == "2026-12-11T20:00:00"


def test_verified_cancellation_requires_exact_label_and_only_one_badge(monkeypatch):
    cancelled = card().replace('lot-sidebar__status--acceptance">Прием заявок',
                               'lot-sidebar__status lot-sidebar__status--canceled">Процедура отменена')
    assert fetch(monkeypatch, cancelled).auction_status == "closed"
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, cancelled.replace("Процедура отменена", "Прием заявок"))
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, cancelled.replace("<h1", '<div class="lot-sidebar__status--acceptance">Прием заявок</div><h1'))


def test_minimum_offer_tooltip_is_not_part_of_start_price(monkeypatch):
    html = card().replace("000 ,00 ₽", '000<span>,00</span> ₽<div class="lot-sidebar__min-price-link">100 ₽</div>')
    assert fetch(monkeypatch, html).start_price == 28205000


def test_unpriced_materials_do_not_hide_property(monkeypatch):
    from bankrotai.connectors.etp_sources.roseltorg import RoseltorgUnpricedGoods
    html = card().split('<div class="lot-sidebar__price">')[0].replace("Нежилое помещение", "Кирпич")
    html += '<a class="lot__category">Стройматериалы</a><p class="lot-item__nmc">НМЦ не указано</p></div>'
    with pytest.raises(SourceSchemaError, match="Unverified Roseltorg starting price"):
        fetch(monkeypatch, html)
    with pytest.raises(RoseltorgUnpricedGoods):
        fetch(monkeypatch, html.replace("77:02:0020008:2010", ""))


def test_verified_finished_label_is_terminal_only_on_its_own_badge(monkeypatch):
    html = card().replace('lot-sidebar__status--acceptance">Прием заявок',
                          'lot-sidebar__status lot-sidebar__status--finished">Процедура завершена')
    assert fetch(monkeypatch, html).auction_status == "closed"
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html.replace("Процедура завершена", "Прием заявок"))
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html.replace("--finished", "--finished lot-sidebar__status--acceptance"))


def test_verified_pause_is_not_a_closure(monkeypatch):
    html = card().replace('lot-sidebar__status--acceptance">Прием заявок',
                          'lot-sidebar__status lot-sidebar__status--paused">Приостановлена')
    assert fetch(monkeypatch, html).auction_status == "paused"
    with pytest.raises(SourceSchemaError):
        fetch(monkeypatch, html.replace("Приостановлена", "Прием заявок"))


def test_exact_lot_document_only(monkeypatch):
    from bankrotai.services import roseltorg_dates as dates
    from bankrotai.connectors.etp_sources.roseltorg import parse_roseltorg
    from contextlib import nullcontext

    name = "Квартира.Лотовая документация.1234.pdf"
    url = "https://178fz.roseltorg.ru/file/get/t/LotDocuments/id/12/name/" + name
    link = f'<a href="{url}">{name}</a>'

    def parse(links):
        html = card().replace("<h1", f'<div class="lot__docs-list">{links}</div><h1')
        return parse_roseltorg(connector_registry.create("roseltorg.ru").profile, html.encode(),
                               "https://www.roseltorg.ru/procedure/SALE-12/1", "roseltorg.ru:SALE-12-1")

    for bad in (link.replace("178fz.", "178fz.other."), link + link.replace("/12/", "/14/"),
                link.replace("1234.pdf</a>", "5678.pdf</a>")):
        row = dates.enrich(parse(bad), None, 2)
        assert row.raw_data["start_check"] == "no_unique_supported_attachment"
    row = parse(link)
    assert row.raw_data["schedule_attachment"] == url
    response = SimpleNamespace(status_code=503, iter_content=lambda size: [b"%PDF"])
    session = SimpleNamespace(get=lambda *args, **kwargs: nullcontext(response))
    assert dates.enrich(row, session, 2).raw_data["start_check"] == "attachment_unavailable"
    response.status_code = 200
    text = "Срок начала приема заявок – 11.12.2026; Срок окончания приема заявок – 25.01.2027 15:00 (МСК)"
    monkeypatch.setattr(dates, "read_attachment", lambda data: (text, None))
    assert dates.confirmed_day(dates.enrich(row, session, 2)) == "2026-12-11"
    assert row.application_start_at is None


def test_178fz_display_spaces_match_provider_filename_but_not_other_asset():
    from bankrotai.connectors.etp_sources.roseltorg import parse_roseltorg

    label = "Лотовая документация - Машино-место.Лотовая документация.17010742 - .pdf"
    url = "https://178fz.roseltorg.ru/file/get/t/LotDocuments/id/5480553/name/" + label.replace(" ", "_")

    def parse(text):
        docs = f'<div class="lot__docs-list"><a href="{url}">{text}</a></div>'
        return parse_roseltorg(connector_registry.create("roseltorg.ru").profile,
                               card().replace("<h1", docs + "<h1").encode(),
                               "https://www.roseltorg.ru/procedure/SALE-12/1", "roseltorg.ru:SALE-12-1")

    assert parse(label).raw_data["schedule_attachment"] == url
    assert "schedule_attachment" not in parse(label.replace("17010742", "17010743")).raw_data


def test_explicit_no_price_is_not_schema_damage():
    from bankrotai.services.ingestion_models import SourceSyncResult
    from bankrotai.services.ingestion_quarantine import enforce_source_quarantine_limit
    result = SourceSyncResult(source_system="roseltorg.ru", items_seen=323, quarantined_records=32)
    result.quarantine_reasons = {"roseltorg_explicit_no_price": 32}
    enforce_source_quarantine_limit(result)
    result.quarantined_records += 21
    result.quarantine_reasons["unverified"] = 21
    with pytest.raises(RuntimeError):
        enforce_source_quarantine_limit(result)


def test_other_category_requires_exact_furniture_label():
    from bankrotai.connectors.etp_sources.roseltorg import _standalone_furniture
    residual = {"Иное и годные остатки (кроме автомобильных)"}
    for name in ("Тумба подкатная дверочная ТПД -53.48.61.ПЛС","Кресло лабораторное, размер сиденья 470х450 мм"):
        assert _standalone_furniture(name, residual, "", None)
        assert not _standalone_furniture(name + " и здание", residual, "", None)
        assert not _standalone_furniture(name, residual, "жилой дом", None)
