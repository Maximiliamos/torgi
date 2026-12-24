from datetime import datetime
import asyncio

import pytest

from bankrotai.connectors.etp_sources.fogsoft_catalogue import ZAKAZRF, UTENDER, grid_rows, page_state, search_request, page_request
from bankrotai.connectors.etp_sources.zakazrf import parse_soup, parse_catalogue_page, ZakazRfReadonlyClient, UtenderReadonlyClient, find_postback_page_link
from test_zakazrf_contract import FakeResponse, FakeSession, REAL_ESTATE_DETAIL


HEADER = ("№", "Торги", "№ лота", "Лот", "Начальная цена, руб.", "Организатор торгов",
          "Дата окончания представления заявок", "Дата проведения", "Статус", "Победитель", "Тип торга")
PREFIX = "ctl00$ctl00$MainExpandableArea$phExpandCollapse"


def fixture(site, *, page=1, pages=1, count=1, value="7", public_offer=False, malformed=False):
    status = PREFIX + site.search_marker + "vPurchaseLot_purchaseStatusID_Статус"
    button = PREFIX + "$" + site.search_button
    label = "Приём заявок" if site == UTENDER else "Прием заявок"
    controls = '<option value="">Все</option><option value="7">' + label + '</option>'
    controls = controls.replace(f'value="{value}"', f'value="{value}" selected')
    header = '<tr class="gridHeader">' + ''.join('<td>' + h + '</td>' for h in HEADER) + '</tr>'
    pager = ""
    if pages > 1:
        pager = '<tr><td class="pager" colspan="11"><span>Страницы:</span>'
        for i in range(1, pages+1):
            if i == page:
                pager += f"<span>{i}</span>"
            else:
                pager += f'<a href="javascript:__doPostBack(\'ctl00${site.grid}$ctl01$ctl{i:02}\',\'\')">{i}</a>'
        pager += "</td></tr>"
    rows = []
    for i in range(count):
        kind = "public-offers" if public_offer else "auctions"
        url = f"{site.origin}/public/{kind}/lots/view/{page*1000+i}/"
        values = ("0000823", "Продажа", f'<a href="{url}">1</a>', f'<a href="{url}">Объект продажи {i}</a>',
                  "1 000,00", "Организатор", "20.01.2027 14:00 (27 дн.)",
                  "22.12.2026 18:00" if public_offer else "25.01.2027 14:00", label, "",
                  "Открытое публичное предложение" if public_offer else "Открытый аукцион")
        if malformed:
            values = values[:-1]
        rows.append('<tr class="gridRow">' + ''.join('<td>' + v + '</td>' for v in values) + '</tr>')
    return f'''<form method="post" action="{site.origin}/">
    <input type="hidden" name="__CVIEWSTATE" value="state{page}"/>
    <input type="password" name="LoginPassword" value="never-send"/>
    <input type="submit" name="{button}" value="{'Искать' if site == UTENDER else 'Искать торги'}"/>
    <select name="{status}">{controls}</select>
    <table class="gridTable" id="ctl00_{site.grid}">{pager}{header}{''.join(rows)}{pager}</table></form>'''


def test_single_lot_zakazrf_is_terminal_and_dates_come_from_its_cells():
    html = fixture(ZAKAZRF)
    lots = parse_catalogue_page(html, site=ZAKAZRF, acceptance_only=True)
    assert len(lots) == 1
    assert lots[0].application_deadline == datetime(2027, 1, 20, 14)
    assert lots[0].auction_at == datetime(2027, 1, 25, 14)
    assert lots[0].application_start_at is None
    assert lots[0].category == "other"  # not a verified property
    assert page_state(parse_soup(html), ZAKAZRF, 1, 1) == "terminal"
    assert lots[0].raw_data["safe_for_archival"] is False


@pytest.mark.parametrize("count,selected,malformed", [(20,"7",False),(1,"",False),(1,"7",True),(0,"7",False)])
def test_no_terminal_proof_for_ambiguous_grid(count, selected, malformed):
    assert page_state(parse_soup(fixture(ZAKAZRF, count=count, value=selected, malformed=malformed)), ZAKAZRF, 1, count) == "unknown"


def test_utender_search_controls_and_pager_preserve_acceptance():
    soup = parse_soup(fixture(UTENDER, pages=10, count=20, value=""))
    action, data = search_request(soup, UTENDER, UTENDER.catalogue)
    assert action == UTENDER.origin + "/"
    assert data[PREFIX + UTENDER.search_marker + "vPurchaseLot_purchaseStatusID_Статус"] == "7"
    assert data[PREFIX + "$btnSearch"] == "Искать"
    assert "LoginPassword" not in data
    assert data["__CVIEWSTATE"] == "state1"
    accepted = parse_soup(fixture(UTENDER, pages=10, count=20))
    assert page_state(accepted, UTENDER, 1, 20) == "more"
    link = find_postback_page_link(accepted.select_one("table.gridTable"), 2)
    action, next_data = page_request(accepted, UTENDER, UTENDER.catalogue, link)
    assert next_data["__EVENTTARGET"].endswith("$ctl02")
    assert next_data["__CVIEWSTATE"] == "state1"
    assert next_data[PREFIX + UTENDER.search_marker + "vPurchaseLot_purchaseStatusID_Статус"] == "7"
    assert page_state(parse_soup(fixture(UTENDER, page=10, pages=10, count=8)), UTENDER, 10, 8) == "terminal"
    assert page_state(accepted, UTENDER, 2, 20) == "unknown"


def test_public_offer_has_no_synthesized_separate_auction_or_start():
    lot = parse_catalogue_page(fixture(UTENDER, public_offer=True), site=UTENDER, acceptance_only=True)[0]
    assert lot.application_deadline == datetime(2027,1,20,14)
    assert lot.auction_at is None
    assert lot.application_start_at is None
    assert lot.auction_type == "Открытое публичное предложение"


def test_utender_native_detail_exact_identity_and_start():
    client = UtenderReadonlyClient(session=FakeSession([FakeResponse(REAL_ESTATE_DETAIL.encode(), UTENDER.detail("utender.ru:public-offers-18804"))]))
    lot = client.fetch_lot("utender.ru:public-offers-18804")
    assert lot.source_system == "utender.ru"
    assert lot.application_start_at == datetime(2026,10,14)
    assert lot.application_deadline == datetime(2026,11,20,14)
    assert lot.category == "real_estate"


def test_source_client_submits_form_and_advances_exact_pager():
    for site, cls in [(ZAKAZRF, ZakazRfReadonlyClient), (UTENDER, UtenderReadonlyClient)]:
        responses = [FakeResponse(fixture(site, pages=2, count=20, value="").encode(), site.catalogue),
                     FakeResponse(fixture(site, pages=2, count=20).encode(), site.origin+"/"),
                     FakeResponse(fixture(site, page=2, pages=2, count=3).encode(), site.origin+"/")]
        client = cls(session=FakeSession(responses))
        client.acceptance_only = True
        first = client.search_page(1)
        second = client.search_page(2)
        assert (first.next_page, first.pagination, len(first.items)) == (2,"more",20)
        assert (second.next_page, second.pagination, len(second.items)) == (None,"terminal",3)
        assert first.items[0].source_system == site.source
        assert second.items[0].external_id != first.items[0].external_id


def test_utender_registered_as_pilot_not_enabled_without_live_contract():
    from bankrotai.connectors.registry import connector_registry
    from bankrotai.services.ingestion import default_source_specs
    c = connector_registry.create("utender.ru")
    assert c.safe_for_reconciliation is False
    assert "fetch_lot" in c.capabilities
    assert "utender.ru" not in {s.source_id for s in default_source_specs()}
    from bankrotai.services.etp_all_sources_campaign import BLOCKED, RUNNABLE
    assert "utender.ru" in BLOCKED and "utender.ru" not in RUNNABLE


def test_unobserved_detail_deadline_never_uses_next_field_or_date_only():
    from bankrotai.connectors.etp_sources.zakazrf import parse_dates
    assert parse_dates("Информация о лоте №1 Дата окончания представления заявок: Дата проведения: 25.01.2027 14:00") == (None, datetime(2027,1,25,14))
    assert parse_dates("Информация о лоте №1 Дата окончания представления заявок: 20.01.2027 Дата проведения: 25.01.2027") == (None,None)


def test_ten_page_walk_retains_each_lot_and_does_not_finish_on_first_group():
    client = UtenderReadonlyClient(session=FakeSession([
        FakeResponse(fixture(UTENDER, pages=10, count=20, value="").encode(), UTENDER.catalogue),
        *[FakeResponse(fixture(UTENDER, pages=10, page=p, count=20 if p < 10 else 7).encode(), UTENDER.origin+"/") for p in range(1,11)],
    ]))
    seen = set()
    for page in range(1,11):
        data = client.search_page(page)
        assert not seen.intersection(l.external_id for l in data.items)
        seen.update(l.external_id for l in data.items)
        assert data.next_page == (page+1 if page < 10 else None)
        assert data.pagination == ("more" if page < 10 else "terminal")
    assert len(seen) == 187


def test_conflicting_card_deadline_is_not_silently_adopted(monkeypatch):
    from bankrotai.connectors.etp_sources.zakazrf import UtenderConnector, ZakazRfSchemaError
    connector = UtenderConnector()
    listed = parse_catalogue_page(fixture(UTENDER), site=UTENDER, acceptance_only=True)[0]
    detail = parse_catalogue_page(fixture(UTENDER), site=UTENDER, acceptance_only=True)[0]
    detail.application_deadline = datetime(2027,1,21,14)
    detail.detail_level = "detail"
    async def read(external_id):
        return detail
    monkeypatch.setattr(connector, "fetch_lot", read)
    with pytest.raises(ZakazRfSchemaError, match="conflicting exact"):
        asyncio.run(connector.enrich_lot(listed))


def test_procedure_header_is_not_a_lot_schedule():
    from bankrotai.connectors.etp_sources.zakazrf import parse_dates
    assert parse_dates("Дата окончания представления заявок: 20.01.2027 14:00 Дата проведения: 25.01.2027 14:00") == (None,None)
def test_home_worker_launch_provides_exact_release_for_guarded_fogsoft_apply():
    from pathlib import Path

    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/home-secondary-deploy.yml").read_text(
        encoding="utf-8"
    )
    worker_launch = workflow.split("$workerSpecs = @(", 1)[1].split(
        'if ($LASTEXITCODE -ne 0) { throw "Could not start', 1
    )[0]
    worker_launch = worker_launch.rsplit("docker run --detach", 1)[1]
    assert '--env-file (Join-Path $env:CONFIG_ROOT \'home-ingestion-worker.env\')' in worker_launch
    assert '--env "BANKROTAI_DEPLOY_SHA=${env:GITHUB_SHA}"' in worker_launch
    assert '"${env:IMAGE_NAME}:${env:GITHUB_SHA}" @workerArgs' in worker_launch


@pytest.mark.parametrize("public_offer", [False, True])
@pytest.mark.parametrize("matching_end", [True, False])
def test_utender_start_from_verified_native_procedure_requires_exact_catalogue_dates(monkeypatch, public_offer, matching_end):
    from bankrotai.connectors.etp_sources.zakazrf import UtenderConnector, parse_detail

    listed = parse_catalogue_page(fixture(UTENDER, public_offer=public_offer), site=UTENDER, acceptance_only=True)[0]
    end = "20.01.2027 14:00" if matching_end else "21.01.2027 14:00"
    application_end = "20.01.2027 13:59" if matching_end else "21.01.2027 13:59"
    if public_offer:
        header = f"""Информация о публичном предложении №0065256
        Дата начала первого интервала: 22.12.2026 17:00
        Дата окончания последнего интервала: {end}"""
    else:
        header = f"""Информация об аукционе №0065272 Дата проведения: 25.01.2027 14:00
        Дата начала представления заявок на участие: 22.12.2026 18:00
        Дата окончания представления заявок на участие: {end}"""
    interval_table = (f"""<table><tr><th>Дата начала интервала</th>
    <th>Дата начала приема заявок на интервале</th><th>Дата окончания приема заявок на интервале</th>
    <th>Дата окончания интервала</th></tr><tr><td>22.12.2026 17:00</td><td>22.12.2026 18:00</td>
    <td>{application_end}</td><td>{end}</td></tr></table>""" if public_offer else "")
    html = f"""<html><body>{header}
    Информация о лоте №1 Номер: 1 Наименование: Земельный участок
    Статус: Приём заявок Начальная цена, руб.: 1000,00
    Классификатор ЕФРСБ: Земельные участки Обеспечение заявки {interval_table}
    </body></html>"""
    detail = parse_detail(html, detail_url=listed.lot_url, external_id=listed.external_id, site=UTENDER)
    assert detail.application_start_at is None  # a procedure header alone never proves lot dates
    assert detail.application_deadline is None
    assert detail.auction_at is None
    connector = UtenderConnector()

    async def read(external_id):
        assert external_id == listed.external_id
        return detail

    monkeypatch.setattr(connector, "fetch_lot", read)
    merged = asyncio.run(connector.enrich_lot(listed))
    assert merged.application_start_at == (datetime(2026, 12, 22, 18) if matching_end else None)
    assert merged.application_deadline == (datetime(2027, 1, 20, 13, 59) if public_offer and matching_end else datetime(2027, 1, 20, 14))
    assert merged.auction_at == (None if public_offer else datetime(2027, 1, 25, 14))
    assert merged.raw_data.get("utender_procedure_schedule_verified", False) is matching_end


@pytest.mark.parametrize("classifier", [
    "Специализированная техника",
    "Оружие спортивное, охотничье и военная техника двойного применения",
])
def test_verified_utender_movable_classifiers_are_explicit_exclusions(classifier):
    from bankrotai.connectors.etp_sources.zakazrf import parse_detail
    from bankrotai.services.source_eligibility_evidence import exclusion_reason
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

    html = f"""<html><body>Информация о лоте №1 Номер: 1
    Наименование: Объект продажи
    Статус: Приём заявок Начальная цена, руб.: 500 000,00
    Классификатор ЕФРСБ: {classifier} Обеспечение заявки</body></html>"""
    lot = parse_detail(html, detail_url=UTENDER.detail("utender.ru:auctions-768771"), site=UTENDER)
    assert lot.category == "equipment"
    assert lot.raw_data["structured_property_classifier_verified"] is True
    assert not is_sale_real_estate_lot(lot)
    assert exclusion_reason(lot) == "explicit_fogsoft_classifier_equipment"
    lot.raw_data["structured_property_classifier_verified"] = False
    assert exclusion_reason(lot) is None


@pytest.mark.parametrize("title,expected", [
    ("Огнестрельное оружие", "explicit_utender_misc_primary_movable"),
    ("Пшеница озимая, класс 5, количество 1000 тонн", "explicit_utender_misc_primary_movable"),
    ("Дисковый агрегат", "explicit_utender_misc_primary_movable"),
    ("Вагон-дом жилой на санях", "explicit_utender_misc_primary_movable"),
    ("Установка утилизации УПНШ, зав. номер 123", "explicit_utender_misc_primary_movable"),
    ("Вагон-дом", None),
    ("Имущество", None),
    ("Пшеница озимая 1000 тонн и земельный участок", None),
])
def test_utender_misc_classifier_needs_specific_movable_title_without_property(title, expected):
    from bankrotai.connectors.etp_sources.zakazrf import parse_detail
    from bankrotai.services.source_eligibility_evidence import exclusion_reason

    html = f"""<html><body>Информация о лоте №1 Номер: 1
    Наименование: {title} Статус: Приём заявок Начальная цена, руб.: 500 000,00
    Классификатор ЕФРСБ: Прочее Обеспечение заявки</body></html>"""
    lot = parse_detail(html, detail_url=UTENDER.detail("utender.ru:auctions-768588"), site=UTENDER)
    assert lot.category == "other"
    assert exclusion_reason(lot) == expected
    lot.raw_data["structured_property_classifier_verified"] = False
    assert exclusion_reason(lot) is None


def test_utender_long_native_title_keeps_identity_and_classifier():
    from bankrotai.connectors.etp_sources.zakazrf import parse_detail
    from bankrotai.services.source_eligibility_evidence import exclusion_reason

    long_title = "Лот № 1. Право требования " + "описание судебного решения " * 56
    html = f"""<html><body>Информация о лоте №1 Номер: 1
    Наименование: {long_title} Текущая цена, руб.: 500 000,00 Статус: Приём заявок
    Классификатор ЕФРСБ: Права требования на краткосрочные долговые обязательства
    (дебиторская задолженность) Обеспечение заявки</body></html>"""
    client = UtenderReadonlyClient(session=FakeSession([
        FakeResponse(html.encode(), UTENDER.detail("utender.ru:public-offers-768053"))
    ]))
    lot = client.fetch_lot("utender.ru:public-offers-768053")
    assert len(lot.title) == 500
    assert lot.title.startswith("Лот № 1. Право требования")
    assert lot.category == "receivables"
    assert lot.raw_data["lot_number"] == "1"
    assert exclusion_reason(lot) is not None


@pytest.mark.parametrize("mixed", [False, True])
def test_utender_generic_title_requires_complete_explicit_movable_composition(mixed):
    from bankrotai.connectors.etp_sources.zakazrf import parse_detail
    from bankrotai.services.source_eligibility_evidence import exclusion_reason

    composition = "Разбавитель 08080000000020 (4 шт.); Хемпадур 4774 основа Vestas (118 шт.); Хемпатан 5561 основа Vestas (525 литров)"
    if mixed:
        composition += "; Земельный участок"
    html = f"""<html><body>Информация о лоте №1 Номер: 1
    Наименование: Имущество ООО Статус: Приём заявок Начальная цена, руб.: 500 000,00
    Сведения об имуществе должника, его составе, характеристиках, описание, порядок ознакомления:
    {composition} Категория лота: Не определена Классификатор ЕФРСБ: Прочее
    Всего подано заявок на участие: 0</body></html>"""
    lot = parse_detail(html, detail_url=UTENDER.detail("utender.ru:public-offers-768089"), site=UTENDER)
    assert lot.raw_data["utender_asset_composition"] == composition
    assert exclusion_reason(lot) == (None if mixed else "explicit_utender_misc_movable_composition")
    lot.raw_data["structured_property_classifier_verified"] = False
    assert exclusion_reason(lot) is None

