from pathlib import Path

import pytest

from bankrotai.connectors.etp_sources.centerr_contract import (
    CenterRContractError,
    page_fingerprint,
    parse_catalogue_lots,
    parse_detail,
    parse_detail_facts,
    parse_listing,
    parse_next_page_postback,
    summarize_catalogue_identities,
    verify_identity,
)


FIXTURE = Path(__file__).with_name("fixtures") / "centerr_duplicate_wrong_id.html"


def test_centerr_regression_rejects_one_provider_lot_id_for_two_catalogue_cards():
    with pytest.raises(CenterRContractError, match="provider lot collision"):
        parse_catalogue_lots(FIXTURE.read_text(encoding="utf-8"))


def test_centerr_sidebar_lot_shaped_link_is_not_a_catalogue_identity():
    html = """
    <div class='news-body'>
      <a href='/public/auctions/lots/view/777777/'>Квартира из новости</a>
    </div>
    <table><tr><th>x</th></tr></table>
    """
    assert parse_catalogue_lots(html) == []


def test_centerr_catalogue_identity_uses_provider_lot_url_not_trade_id():
    html = """
    <table>
    <tr><td>0101489</td><td>Торг</td><td>3</td>
    <td><a href='/public/auctions/lots/view/1171636/'>
    Жилое помещение (квартира), площадью 51,6 кв.м., кадастровый номер 77:17:0120316:21039
    </a></td><td>15 232 320,00</td><td>Организатор</td>
    <td>09.12.2026</td><td>11.12.2026</td><td>Прием заявок</td></tr>
    </table>
    """
    item = parse_catalogue_lots(html)[0]
    assert item.external_id == "centerr.ru:auctions-1171636"
    assert item.provider_lot_id == "1171636"
    assert item.trade_id == "0101489"
    assert item.lot_number == "3"
    assert item.cadastral_number == "77:17:0120316:21039"
    assert item.area == 51.6

    normalized = parse_listing(html, page=2)[0]
    assert normalized.external_id == item.external_id
    assert normalized.raw_data["trade_id"] == "0101489"
    assert normalized.raw_data["lot_number"] == "3"
    assert normalized.raw_data["provider_lot_id"] == "1171636"
    assert normalized.raw_data["individual_lot_identity_verified"] is True


def test_centerr_detail_isolated_lot_fields_and_identity():
    html = """
    <html><body>
    <h1>Информация о лоте</h1>
    Информация об аукционе №0101489
    Наименование: Реализация имущества должника
    Информация о лоте №3
    Номер: 3 Дата проведения: 11.12.2026 14:00
    Наименование: Жилое помещение (квартира), площадью 51,6 кв.м., по адресу:
    г. Москва, ул. Тестовая, дом 6, квартира 690, кадастровый номер 77:17:0120316:21039.
    Дата начала представления заявок на участие: 03.11.2026 11:00
    Статус: Прием заявок Дата окончания представления заявок на участие: 09.12.2026 15:00
    Начальная цена, руб.: 15 232 320,00
    Классификатор ЕФРСБ: Жилые здания (помещения)
    Обеспечение заявки
    Размер обеспечения, руб.: 1 523 232,00
    </body></html>
    """
    url = "https://bankrupt.centerr.ru/public/auctions/lots/view/1171636/"
    facts = parse_detail_facts(html, detail_url=url)
    assert facts.external_id == "centerr.ru:auctions-1171636"
    assert facts.trade_id == "0101489"
    assert facts.lot_number == "3"
    assert facts.start_price == 15232320.0
    assert facts.cadastral_number == "77:17:0120316:21039"
    assert facts.area == 51.6
    assert facts.address == "г. Москва, ул. Тестовая, дом 6, квартира 690"
    assert facts.efrsb_classifier == "Жилые здания (помещения)"
    assert facts.category == "real_estate"
    assert facts.application_start_at.isoformat() == "2026-11-03T11:00:00"
    assert facts.application_deadline.isoformat() == "2026-12-09T15:00:00"
    assert facts.auction_at.isoformat() == "2026-12-11T14:00:00"

    lot = parse_detail(html, detail_url=url, external_id=facts.external_id)
    assert lot.start_price == 15232320.0
    assert lot.current_price is None
    assert lot.auction_status == "active"
    assert lot.raw_data["detail_identity_verified"] is True
    assert lot.raw_data["efrsb_classifier"] == "Жилые здания (помещения)"
    assert lot.property_type == "Жилые здания (помещения)"
    assert lot.application_deadline.isoformat() == "2026-12-09T15:00:00"


def test_centerr_detail_rejects_wrong_external_id_substitution():
    html = """
    <html><body>Информация об аукционе №0101489
    Информация о лоте №1 Номер: 1 Дата проведения: 11.12.2026 14:00
    Наименование: Земельный участок 73:10:030903:271 площадью 3373 кв. м
    Дата начала представления заявок на участие: 05.11.2026 08:00
    Статус: Прием заявок Дата окончания представления заявок: 09.12.2026 18:00
    Начальная цена, руб.: 160 000,00
    </body></html>
    """
    with pytest.raises(CenterRContractError, match="detail substitution"):
        parse_detail(
            html,
            detail_url="https://bankrupt.centerr.ru/public/auctions/lots/view/1171674/",
            external_id="centerr.ru:auctions-999999",
        )


def _catalogue_row(*, trade: str, lot: str, provider_id: str, title: str) -> str:
    return f"""
    <table><tr><td>{trade}</td><td>Торг</td><td>{lot}</td>
    <td><a href='/public/auctions/lots/view/{provider_id}/'>{title}</a></td>
    <td>1 000 000,00</td><td>Организатор</td>
    <td>09.12.2026</td><td>11.12.2026</td><td>Прием заявок</td></tr></table>
    """


def test_centerr_pagination_postback_and_terminal_detection_are_source_local():
    html = b"""
    <input type='hidden' name='__VIEWSTATE' value='state'>
    <input type='hidden' name='__EVENTVALIDATION' value='valid'>
    <a href="javascript:__doPostBack('ctl00$grid','Page$2')">2</a>
    """
    postback = parse_next_page_postback(html, next_page=2)
    assert postback is not None
    target, argument, hidden = postback
    assert target == "ctl00$grid"
    assert argument == "Page$2"
    assert hidden["__VIEWSTATE"] == "state"
    assert hidden["__EVENTVALIDATION"] == "valid"
    assert parse_next_page_postback(html, next_page=3) is None


def test_centerr_cross_page_identity_summary_detects_collision_and_fingerprints():
    first = parse_catalogue_lots(_catalogue_row(
        trade="0101001", lot="1", provider_id="900001",
        title="Квартира 50:01:0000001:1",
    ))[0]
    second = parse_catalogue_lots(_catalogue_row(
        trade="0101002", lot="2", provider_id="900001",
        title="Квартира 50:01:0000001:2",
    ))[0]
    summary = summarize_catalogue_identities([first, second])
    assert summary["unique_count"] == 1
    assert summary["duplicate_same_identity_count"] == 1
    assert summary["collisions"] == ["centerr.ru:auctions-900001"]
    assert page_fingerprint(b"page-1") == page_fingerprint(b"page-1")
    assert page_fingerprint(b"page-1") != page_fingerprint(b"page-2")


def test_centerr_verify_identity_rejects_trade_or_lot_substitution():
    catalogue = parse_catalogue_lots(_catalogue_row(
        trade="0101489", lot="3", provider_id="1171636",
        title="Квартира 77:17:0120316:21039",
    ))[0]
    detail_html = """
    <html><body>
    Информация об аукционе №0101490
    Информация о лоте №3
    Наименование: Квартира 77:17:0120316:21039
    Дата проведения: 11.12.2026 14:00
    Статус: Прием заявок
    Начальная цена, руб.: 1 000 000,00
    </body></html>
    """
    detail = parse_detail_facts(
        detail_html,
        detail_url="https://bankrupt.centerr.ru/public/auctions/lots/view/1171636/",
    )
    with pytest.raises(CenterRContractError, match="catalogue/detail identity mismatch"):
        verify_identity(catalogue, detail)


@pytest.mark.parametrize('encoding,meta',[
 ('utf-8','<meta charset="mac-cyrillic">'),
 ('utf-8-sig',''),
 ('windows-1251','<meta charset="windows-1251">'),
])
def test_detail_decoding_preserves_cyrillic_identity_price_and_cadastre(encoding,meta):
    html=f'''<html><head>{meta}</head><body>
    Информация о публичном предложении №0101344
    Информация о лоте №1 Номер: 1
    Наименование: Земельный участок, кадастровый номер 74:12:1408001:41
    Дата начала первого интервала: 28.10.2026 10:00
    Статус: Прием заявок Дата окончания представления заявок: 25.11.2026 10:00
    Начальная цена, руб.: 88 830,00
    </body></html>'''
    lot=parse_detail(html.encode(encoding),detail_url='https://bankrupt.centerr.ru/public/public-offers/lots/view/1171405/',
                     external_id='centerr.ru:public-offers-1171405')
    assert lot.raw_data['trade_id']=='0101344' and lot.raw_data['lot_number']=='1'
    assert lot.start_price==88830 and lot.cadastral_number=='74:12:1408001:41'
    assert lot.title.startswith('Земельный участок') and lot.auction_status=='active'


def test_exact_lot_timing_beats_nearby_procedure_and_public_offer_has_no_auction_clock():
    html = """
    Информация об аукционе №0101489
    <fieldset><legend>Информация о лоте №3</legend>
    <table><tr><td>Номер:</td><td>3</td><td>Дата проведения:</td><td>11.12.2026 14:00</td></tr>
    <tr><td>Наименование:</td><td>Жилое помещение (квартира)</td>
        <td>Дата начала приема заявок:</td><td>03.11.2026 11:00</td></tr>
    <tr><td>Статус:</td><td>Прием заявок</td><td>Дата окончания представления заявок:</td><td>09.12.2026 15:00</td></tr>
    <tr><td>Начальная цена, руб.:</td><td>15 232 320,00</td></tr></table></fieldset>
    <fieldset><legend>Результаты</legend><table>
    <tr><td>Дата проведения:</td><td>11.12.2026 14:30</td></tr></table></fieldset>
    """
    url = "https://bankrupt.centerr.ru/public/auctions/lots/view/1171636/"
    facts = parse_detail_facts(html, detail_url=url)
    assert facts.application_start_at.isoformat() == "2026-11-03T11:00:00"
    assert facts.application_deadline.isoformat() == "2026-12-09T15:00:00"
    assert facts.auction_at.isoformat() == "2026-12-11T14:00:00"
    public = parse_detail_facts(html.replace("об аукционе", "о публичном предложении"),
                               detail_url=url.replace("/auctions/", "/public-offers/"))
    assert public.auction_at is None


def test_legacy_exact_lot_does_not_make_date_only_or_conflicting_clocks_into_dates():
    html = """
    Информация об аукционе №0101489
    Информация о лоте №3 Номер: 3 Дата проведения: 11.12.2026
    Наименование: Жилое помещение (квартира)
    Дата начала представления заявок на участие: 03.11.2026 11:00
    Дата начала представления заявок на участие: 04.11.2026 11:00
    Статус: Прием заявок Дата окончания представления заявок на участие: 09.12.2026 15:00
    Начальная цена, руб.: 15 232 320,00
    """
    lot = parse_detail(html, detail_url="https://bankrupt.centerr.ru/public/auctions/lots/view/1171636/")
    assert lot.application_start_at is None
    assert lot.application_deadline.isoformat() == "2026-12-09T15:00:00"
    assert lot.auction_at is None


def _public_offer_1170000(status: str, *, extra_status: str = "") -> str:
    # Source-shaped public fields from exact card 1170000, not a full-page dump.
    return f"""
    <fieldset><legend>Информация о публичном предложении №0101400</legend></fieldset>
    <fieldset><legend>Информация о лоте №1</legend>
     <table>
      <tr><td>Наименование:</td><td>Земельный участок</td></tr>
      <tr><td class="tdTitle">Статус:</td><td class="tdContent">{status}</td>
          <td class="tdTitle">Дата завершения:</td><td class="tdContent">07.12.2026 14:30</td></tr>
      {extra_status}
      <tr><td>Начальная цена, руб.:</td><td>1 100 000,00</td></tr>
     </table>
    </fieldset>
    <fieldset><legend>Интервалы снижения цены</legend><table>
      <tr><th>Дата начала интервала</th><th>Дата начала приема заявок на интервале</th>
          <th>Дата окончания приема заявок на интервале</th><th>Дата окончания интервала</th></tr>
      <tr><td>26.10.2026 09:00</td><td>26.10.2026 09:00</td>
          <td>19.12.2026 18:00</td><td>19.12.2026 18:00</td></tr>
    </table></fieldset>
    """


@pytest.mark.parametrize(("status", "extra_status", "expected"), [
    ("Окончен", "", "closed"),
    ("Прием заявок окончен", "", "unknown"),
    ("Окончен", "<tr><td>Статус:</td><td>Прием заявок</td></tr>", "unknown"),
])
def test_exact_public_offer_status_does_not_use_schedule_as_closure(status, extra_status, expected):
    url = "https://bankrupt.centerr.ru/public/public-offers/lots/view/1170000/"
    lot = parse_detail(_public_offer_1170000(status, extra_status=extra_status), detail_url=url)
    assert lot.auction_status == expected
    assert lot.application_start_at.isoformat() == "2026-10-26T09:00:00"
    assert lot.application_deadline.isoformat() == "2026-12-19T18:00:00"
    assert lot.auction_at is None


def test_source_shaped_public_offer_date_refresh_and_closure_are_exact_and_audited(monkeypatch):
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from sqlalchemy import select
    from bankrotai.connectors.etp_sources import SOURCE_CONNECTOR_TYPES
    from bankrotai.db import ProcessedLot, SourceLot
    from bankrotai.logic import persist_lot
    from bankrotai.services.map_auction_dates import apply_dates, fetch_dates
    from bankrotai.services.publication_closure import apply_observed_closure
    from test_gis_batch_persistence import make_lot, sessions

    url = "https://bankrupt.centerr.ru/public/public-offers/lots/view/1170000/"
    source, external = "centerr.ru", "centerr.ru:public-offers-1170000"
    initial = make_lot(external, source)
    initial.lot_url = initial.source_url = url
    initial.application_start_at = initial.application_deadline = initial.auction_at = None
    initial.auction_status = "active"
    conn = SOURCE_CONNECTOR_TYPES[source]()

    def exact(method, requested, **kwargs):
        assert method == "get" and requested == url and kwargs["allow_redirects"] is False
        return SimpleNamespace(content=_public_offer_1170000("Окончен").encode())

    monkeypatch.setattr(conn, "_read_request", exact)
    with sessions()() as db:
        persist_lot(db, initial)
        db.flush()
        row = db.scalar(select(SourceLot))
        detail = asyncio.run(fetch_dates(conn, row))
        now = datetime.now(timezone.utc)
        assert set(apply_dates(db, source_id=row.id, detail=detail, fetched_at=now)) == {
            "application_start_at", "application_deadline",
        }
        assert apply_observed_closure(db, source_id=row.id, detail=detail, fetched_at=now, run_id=None)
        published = db.scalar(select(ProcessedLot))
        assert not row.is_active and row.is_archived and published.is_archived
        assert row.source_status == published.auction_status == "closed"
        assert row.auction_at is None
