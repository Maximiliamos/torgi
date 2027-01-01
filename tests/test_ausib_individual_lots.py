"""Public loader isolation, timing and paginator failure regressions."""
import asyncio
from datetime import datetime, timezone

import pytest
import requests

from bankrotai.connectors.etp_sources.ausib import AusibConnector, parse_lots
from bankrotai.connectors.etp_sources.common import SourceAccessError, SourceSchemaError
from bankrotai.connectors.etp_sources.profiles import PROFILES

PROFILE = next(p for p in PROFILES if p.source_id == "ausib.ru")
TRADE = "104700001"


def general(kind="Открытый аукцион", start="11.12.2026 10:00"):
    return f"""<p>Действующая дата и время (время московское)</p>
    <script>changeLotsPage({TRADE}, 1, undefined);</script><table>
    <tr><td>Форма проведения торгов и подачи предложений</td><td>{kind}</td></tr>
    <tr><td>Начало предоставления заявок на участие</td><td>{start}</td></tr>
    <tr><td>Окончание предоставления заявок на участие</td><td>26.01.2027 10:00</td></tr>
    <tr><td>Начало подачи предложений о цене имущества</td><td>26.01.2027 10:00</td></tr>
    <tr><td>Дата и время подведения результатов торгов</td><td>27.01.2027 10:00</td></tr>
    </table>""".encode()


def table(number=1, subject="Земельный участок", price="333 000,00", status="идёт приём заявок"):
    return f"""<table id="lotNumber{number}">
    <tr><td>Предмет торгов</td><td>{subject}</td></tr>
    <tr><td colspan="2">Участок 571 м², кадастровый номер 76:23:011401:100{number}</td></tr>
    <tr><td>Начальная цена продажи имущества</td><td>{price} руб, НДС не облагается</td></tr>
    <tr><td>Размер задатка</td><td>25 000,00 руб.</td></tr>
    <tr><td>Статус торгов</td><td>{status}</td></tr></table>"""


def fragment(*tables, next_page=None):
    link = f'<a onclick="changeLotsPage({TRADE}, {next_page}, undefined)">{next_page}</a>' if next_page else ""
    return ("".join(tables) + "<p>Страницы: [1 " + link + "]</p>").encode()


def offer_table():
    periods = """<table><tr><th>Дата начала приема заявок</th><th>Дата окончания приема заявок</th><th>Цена на периоде, руб.</th></tr>
    <tr><td>11.12.2026 12:00</td><td>14.12.2026 12:00</td><td>333 000,00</td></tr>
    <tr><td>14.12.2026 12:00</td><td>17.12.2026 12:00</td><td>300 000,00</td></tr></table>"""
    return table().replace("</table>", "<tr><td colspan='2'>" + periods + "</td></tr></table>")


def test_sibling_lots_never_supply_each_others_price_cadastre_or_status():
    items, nxt = parse_lots(PROFILE, general(), fragment(table(), table(2, "Квартира", "850 000,00", "не состоялись")), trade=TRADE)
    assert not nxt
    assert [i.external_id for i in items] == [f"ausib.ru:{TRADE}:1", f"ausib.ru:{TRADE}:2"]
    assert [i.start_price for i in items] == [333000, 850000]
    assert [i.cadastral_number for i in items] == ["76:23:011401:1001", "76:23:011401:1002"]
    assert [i.auction_status for i in items] == ["active", "closed"]
    assert items[0].application_start_at.isoformat() == "2026-12-11T10:00:00"
    assert items[0].application_deadline.isoformat() == "2027-01-26T10:00:00"
    assert items[0].auction_at.isoformat() == "2027-01-26T10:00:00"


def test_exact_number_selection_cannot_fall_back_to_another_lot():
    with pytest.raises(SourceSchemaError, match="requested numbered"):
        parse_lots(PROFILE, general(), fragment(table()), trade=TRADE, selected_number=2)


def test_collapsed_lot_title_is_bound_to_its_own_number():
    html = table(2, "Квартира").replace("<tr><td>Предмет торгов</td><td>Квартира</td></tr>", "")
    html = html.replace('id="lotNumber2">', 'id="lotNumber2"><thead><tr><th>Лот №2: Квартира</th></tr></thead>')
    items, _ = parse_lots(PROFILE, general(), fragment(html), trade=TRADE)
    assert items[0].title == "Квартира"
    with pytest.raises(SourceSchemaError, match="identity disagree"):
        parse_lots(PROFILE, general(), fragment(html.replace("Лот №2", "Лот №3")), trade=TRADE)


def test_unrecognized_paginator_must_not_certify_the_end():
    lots = fragment(table()).replace(b"[1 ", b"[1 2 ")
    with pytest.raises(SourceSchemaError, match="unrecognized next-page"):
        parse_lots(PROFILE, general(), lots, trade=TRADE)


def test_two_argument_paginator_is_bound_to_the_trade_and_selected_page():
    pager = ('<span class="paginatorSelectedPage">1</span> | '
             f'<a href="javascript:changeLotsPage({TRADE}, 2)">2</a>')
    html = fragment(table()).replace(b"[1 ", ("[" + pager).encode())
    assert parse_lots(PROFILE, general(), html, trade=TRADE)[1]
    with pytest.raises(SourceSchemaError, match="another trade"):
        parse_lots(PROFILE, general(), html.replace(str(TRADE).encode(), b"999998877"), trade=TRADE)
    with pytest.raises(SourceSchemaError, match="unexpected selected"):
        parse_lots(PROFILE, general(), html, trade=TRADE, page=2)


def test_public_offer_has_application_period_without_invented_auction_clock():
    items, _ = parse_lots(PROFILE, general("Публичное предложение"), fragment(offer_table()), trade=TRADE)
    assert items[0].application_start_at and items[0].application_deadline
    assert items[0].auction_at is None


def test_public_offer_price_changes_at_exact_moscow_boundary():
    main, lots = general("Публичное предложение"), fragment(offer_table())
    before, _ = parse_lots(PROFILE, main, lots, trade=TRADE, observed_at=datetime(2026, 12, 14, 8, 59, tzinfo=timezone.utc))
    after, _ = parse_lots(PROFILE, main, lots, trade=TRADE, observed_at=datetime(2026, 12, 14, 9, tzinfo=timezone.utc))
    assert before[0].current_price == 333000
    assert after[0].current_price == 300000
    assert before[0].next_interval_price == 300000
    assert before[0].public_offer_schedule[0]["ends_at"] == "2026-12-14T12:00:00+03:00"


def test_public_offer_without_schedule_does_not_invent_current_price():
    with pytest.raises(SourceSchemaError, match="schedule is absent"):
        parse_lots(PROFILE, general("Публичное предложение"), fragment(table()), trade=TRADE)


def test_date_without_time_does_not_invent_midnight():
    items, _ = parse_lots(PROFILE, general(start="11.12.2026"), fragment(table()), trade=TRADE)
    assert items[0].application_start_at is None


@pytest.mark.parametrize("status", ["приём заявок завершён", "приём заявок окончен"])
def test_application_closure_is_not_sale_closure(status):
    items, _ = parse_lots(PROFILE, general(), fragment(table(status=status)), trade=TRADE)
    assert items[0].auction_status != "closed"


@pytest.mark.parametrize("mutation", ["wrong_trade", "no_clock", "no_pages", "skipped_page", "duplicate_number", "missing_price"])
def test_unproven_contract_fails_closed(mutation):
    main, lots = general(), fragment(table())
    if mutation == "wrong_trade": main = main.replace(TRADE.encode(), b"104700002")
    if mutation == "no_clock": main = main.replace("время московское".encode(), b"unknown clock")
    if mutation == "no_pages": lots = table().encode()
    if mutation == "skipped_page": lots = fragment(table(), next_page=3)
    if mutation == "duplicate_number": lots = fragment(table(), table())
    if mutation == "missing_price": lots = fragment(table(price="не указана"))
    with pytest.raises(SourceSchemaError): parse_lots(PROFILE, main, lots, trade=TRADE)


def test_selected_lot_still_requires_both_trade_and_lot_identity():
    class Connector(AusibConnector):
        profile = PROFILE
    with pytest.raises(SourceSchemaError, match="numbered lot"):
        asyncio.run(Connector().fetch_lot(f"ausib.ru:{TRADE}"))


def test_loader_refusal_is_preserved_instead_of_using_procedure_facts():
    class Connector(AusibConnector):
        profile = PROFILE
        async def _read(self, url, **kwargs):
            if "inner-view-lots" in url:
                response = requests.Response()
                response.status_code = 403
                return self._check_response(response)
            response = requests.Response()
            response.status_code = 200
            response._content = general()
            return response
    with pytest.raises(SourceAccessError, match="403"):
        asyncio.run(Connector().fetch_lot(f"ausib.ru:{TRADE}:1"))


def test_property_address_excludes_inspection_office_and_handles_joined_number():
    lot = table().replace(
        '<td colspan="2">Участок 571 м², кадастровый номер 76:23:011401:1001</td>',
        '<td>Cведения об имуществе (предприятии) должника, его составе, описание</td>'
        '<td>Квартира, кадастровый номер42:24:0101030:8050, по адресу г. Кемерово, ул. Садовая, дом 3</td>'
        '</tr><tr><td>Порядок ознакомления</td><td>Адрес: г. Москва, ул. Другая, дом 6</td>',
    )
    items, _ = parse_lots(PROFILE, general(), fragment(lot, table(2)), trade=TRADE)
    assert items[0].cadastral_number == "42:24:0101030:8050"
    assert items[0].address == "г. Кемерово, ул. Садовая, дом 3"
    assert items[1].address is None


def test_numbered_loader_can_jump_to_owning_page_but_not_substitute_a_sibling():
    pager = f'<a onclick="changeLotsPage({TRADE}, 1)">1</a> | <span class="paginatorSelectedPage">2</span>'
    html = fragment(table(84)).replace(b"[1 ", ("[" + pager).encode())
    items, _ = parse_lots(PROFILE, general(), html, trade=TRADE, selected_number="84")
    assert [item.external_id for item in items] == [f"ausib.ru:{TRADE}:84"]
    with pytest.raises(SourceSchemaError, match="unexpected selected"):
        parse_lots(PROFILE, general(), html, trade=TRADE)
    with pytest.raises(SourceSchemaError, match="requested numbered"):
        parse_lots(PROFILE, general(), html, trade=TRADE, selected_number="83")


@pytest.mark.parametrize("error", [
    "ausib.ru: numbered lot tables are absent",
    f"ausib.ru: exact public-offer schedule is absent or ambiguous; exact_lot=ausib.ru:{TRADE}:1; "
    "loader_page=1; evidence_sha256=" + "a" * 64,
])
def test_isolated_absent_table_retains_sibling_and_cursor(monkeypatch, error):
    from types import SimpleNamespace
    from bankrotai.connectors.base import ConnectorPage
    from bankrotai.connectors.etp_sources.common import HtmlEtpConnector

    async def search(self, filters, cursor):
        return ConnectorPage(items=[SimpleNamespace(external_id="ausib.ru:" + t) for t in (TRADE, "104700002")],
                             next_cursor="22", metadata={})

    class Connector(AusibConnector):
        async def _trade(self, trade):
            if trade == TRADE or self.fail_all:
                raise SourceSchemaError(error)
            return [trade]

    monkeypatch.setattr(HtmlEtpConnector, "search", search)
    connector = Connector.__new__(Connector)
    connector.fail_all = False
    result = asyncio.run(connector.search({}))
    assert result.items == ["104700002"] and result.next_cursor == "22"
    assert result.metadata["quarantine_samples"][0]["external_id"] == "ausib.ru:" + TRADE
    connector.fail_all = True
    with pytest.raises(SourceSchemaError):
        asyncio.run(connector.search({}))


@pytest.mark.parametrize("malformed", [False, True])
def test_failed_public_offer_schedule_identifies_exact_number_without_leaking_content(malformed):
    import hashlib
    # First lot is independently valid. A different numbered lot has no
    # schedule or an invalid period. No peer date or price may be borrowed.
    invalid = table(2, subject="PRIVATE FIXTURE TEXT")
    if malformed:
        invalid = offer_table().replace("lotNumber1", "lotNumber2")
        invalid = invalid.replace("14.12.2026 12:00", "10.12.2026 12:00", 1)
    main = general("Публичное предложение")
    lots = fragment(offer_table(), invalid)
    with pytest.raises(SourceSchemaError) as caught:
        parse_lots(PROFILE, main, lots, trade=TRADE)
    message = str(caught.value)
    reason = "invalid public-offer period" if malformed else "exact public-offer schedule is absent or ambiguous"
    assert message.startswith("ausib.ru: " + reason)
    from bankrotai.services.source_resilience import classify_source_error
    baseline = classify_source_error("ausib.ru: " + reason)
    enriched = classify_source_error(message)
    assert (enriched.category, enriched.operational, enriched.retryable) == (
        baseline.category, baseline.operational, baseline.retryable)
    assert f"exact_lot=ausib.ru:{TRADE}:2; loader_page=1" in message
    evidence = hashlib.sha256(main + b"\n" + lots).hexdigest()
    assert f"evidence_sha256={evidence}" in message
    assert "PRIVATE FIXTURE TEXT" not in message
    assert f"exact_lot=ausib.ru:{TRADE}:1" not in message


@pytest.mark.parametrize("failures", [2, 4])
def test_separate_proven_schedule_gaps_respect_page_budget(monkeypatch, failures):
    from types import SimpleNamespace
    from bankrotai.connectors.base import ConnectorPage
    from bankrotai.connectors.etp_sources.common import HtmlEtpConnector

    async def search(self, filters, cursor):
        items = [SimpleNamespace(external_id=f"ausib.ru:{104700001+i}") for i in range(failures+1)]
        return ConnectorPage(items=items, next_cursor="22", metadata={})

    class Connector(AusibConnector):
        async def _trade(self, trade):
            if trade == TRADE:
                return [trade]
            raise SourceSchemaError(
                f"ausib.ru: exact public-offer schedule is absent or ambiguous; exact_lot=ausib.ru:{trade}:1; "
                "loader_page=1; evidence_sha256=" + "a" * 64)

    monkeypatch.setattr(HtmlEtpConnector, "search", search)
    connector = Connector.__new__(Connector)
    if failures > 3:
        with pytest.raises(SourceSchemaError):
            asyncio.run(connector.search({}))
        return
    page = asyncio.run(connector.search({}))
    assert page.items == [TRADE] and page.next_cursor == "22"
    assert page.metadata["quarantined_records"] == len(page.metadata["quarantine_reasons"]) == 2
    assert len(page.metadata["quarantine_samples"]) == 2
