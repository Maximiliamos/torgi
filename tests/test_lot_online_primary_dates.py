from datetime import datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from bankrotai.connectors.lot_online import LotOnlineClient
from bankrotai.connectors.lot_online_dates import checked_primary_url, parse_primary_dates, primary_lot_url

URL='https://privatization.lot-online.ru/lot/details.html?lotId=200716003'


def test_catalogue_title_deadline_requires_same_product_and_price():
    from bankrotai.connectors.rad_sales import title_deadline
    title = "<title>Земельный участок | Начальная цена 254 112 руб. | Дата окончания приёма заявок: 21-12-2026 в 11:00</title>"
    def read(html, price=254112):
        return title_deadline(BeautifulSoup(html, "lxml"), "Земельный участок", price)
    assert read(title) == datetime(2026, 12, 21, 11)
    assert read(title, 254111) is None
    assert read(title.replace("участок", "пай")) is None
    assert read(title + title) is None
    assert read(title.replace("21-12", "31-02")) is None


def page(id='200716003'):
    return f'''<input id="l_id" value="{id}"><table>
      <tr><th>Прием заявок идет</th><td><strong id="app_receipt_elapsed"></strong></td><td>31/07/2026 17:00 (MCK)</td></tr>
      <tr><th>До окончания приема заявок</th><td><strong id="till_end_app_receipt"></strong></td><td>25/01/2027 17:00 (MCK)</td></tr>
      <tr><th>До начала подачи предложений</th><td><strong id="till_tender_start"></strong></td><td>28/01/2027 10:00 (MCK)</td></tr>
      <tr><th>До окончания процедуры</th><td><strong id="till_tender_end"></strong></td><td>28/01/2027 11:50 (MCK)</td></tr>
      </table>'''.encode()


def test_primary_timeline_binds_to_exact_id_and_never_uses_auction_end():
    dates=parse_primary_dates(page(),URL)
    assert dates['application_start_at']==datetime(2026,7,31,17)
    assert dates['application_deadline']==datetime(2027,1,25,17)
    assert dates['auction_at']==datetime(2027,1,28,10)
    with pytest.raises(ValueError,match='identity'):parse_primary_dates(page('999'),URL)
    shifted=parse_primary_dates(page().replace(b'(MCK)',b'(MCK+2)'),URL)
    assert shifted['auction_at']==datetime(2027,1,28,8)
    assert parse_primary_dates(page().replace(b'(MCK)',b'(unknown)'),URL)['auction_at'] is None


@pytest.mark.parametrize('bad',[
    'https://evil.example/lot/details.html?lotId=123',
    'https://user@privatization.lot-online.ru/lot/details.html?lotId=123',
    'https://privatization.lot-online.ru:bad/lot/details.html?lotId=123',
    'https://privatization.lot-online.ru/lot/details.html?lotId=123&lotId=456',
    'http://privatization.lot-online.ru/lot/details.html?lotId=123',
])
def test_untrusted_primary_link_cannot_be_requested(bad):
    assert checked_primary_url(bad) is None


def test_catalogue_recommendation_link_is_not_the_owned_product_primary_source():
    soup=BeautifulSoup(f'<form id="own"></form><form id="similar"><a href="{URL}">other</a></form>','lxml')
    assert primary_lot_url(soup.select_one('#own')) is None
    assert primary_lot_url(soup.select_one('#similar'))==URL


def test_live_shape_followup_is_automatic_and_date_labels_do_not_match_initial_price():
    catalogue=f'''<form name="product_form_111"><input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Квартира</h1>
      <div class="ty-control-group"><label class="ty-control-group__label">Начальная цена</label><span class="ty-control-group__item">1000000</span></div>
      <a href="{URL}">Код лота</a></form>'''.encode()
    calls=[]
    class Session:
        headers={}
        def get(self,url,**kwargs):
            calls.append((url,kwargs))
            return SimpleNamespace(status_code=200,url=url,content=catalogue if len(calls)==1 else page(),raise_for_status=lambda:None)
    client=LotOnlineClient(session=Session())
    fields=client.fetch_detail_fields('https://catalog.lot-online.ru/lot/111',expected_external_id='lot-online:111')
    assert fields['auction_at']==datetime(2027,1,28,10)
    assert fields['start_price'] == 1_000_000 and fields['current_price'] is None
    assert fields['application_deadline']==datetime(2027,1,25,17)
    assert calls[1][0]==URL and calls[1][1]['allow_redirects'] is False

def test_exact_primary_followup_repairs_only_missing_application_start():
    catalogue = f'''<form name="product_form_111"><input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Квартира</h1>
      <dl><div><dt>Окончание приема заявок</dt><dd>25.01.2027 17:00</dd></div>
      <div><dt>Дата аукциона</dt><dd>28.01.2027 10:00</dd></div></dl>
      <a href="{URL}">Код лота</a></form>'''.encode()
    calls = []

    class Session:
        headers = {}

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return SimpleNamespace(status_code=200, url=url,
                                   content=catalogue if len(calls) == 1 else page(),
                                   raise_for_status=lambda: None)

    client = LotOnlineClient(session=Session())
    fields = client.fetch_detail_fields('https://catalog.lot-online.ru/lot/111', expected_external_id='lot-online:111')
    assert fields['application_start_at'] == datetime(2026, 7, 31, 17)
    assert fields['application_deadline'] == datetime(2027, 1, 25, 17)
    assert fields['auction_at'] == datetime(2027, 1, 28, 10)
    assert calls[1][0] == URL
    assert calls[1][1]['allow_redirects'] is False


def test_exact_product_card_parses_explicit_application_dates_from_participation_text():
    url = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=1761438"
    html = """
    <form name="product_form_1761438">
      <input name="product_data[1761438][product_id]" value="1761438">
      <h1 class="ty-product-block-title">Продажа имущества</h1>
      <div class="ty-tabs-content">
        <h3>Условия оплаты</h3>
        <p>Начало приема заявок: с 03.08.2026. 09ч.:00 мин. (Московское время МСК)</p>
        <p>Окончание приема заявок: 21.10.2026 г. в 09ч.:00 мин. (Московское время МСК)</p>
        <p>Подведение итогов на ЭТП 23.10.2026 10:00</p>
      </div>
    </form>
    """.encode()
    fields = LotOnlineClient().parse_detail_fields(
        html, url, expected_external_id="lot-online:1761438",
    )
    assert fields["application_start_at"] == datetime(2026, 8, 3, 9, 0)
    assert fields["application_deadline"] == datetime(2026, 10, 21, 9, 0)
    # The public-offer results date must not be promoted to an auction date.
    assert fields["auction_at"] is None


def test_product_text_with_conflicting_application_start_labels_stays_unverified():
    url = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=1761438"
    html = """
    <form name="product_form_1761438">
      <input name="product_data[1761438][product_id]" value="1761438">
      <h1 class="ty-product-block-title">Продажа имущества</h1>
      <p>Начало приема заявок: с 03.08.2026. 09ч.:00 мин.</p>
      <p>Начало приема заявок: с 04.08.2026. 09ч.:00 мин.</p>
      <p>Окончание приема заявок: 21.10.2026 г. в 09ч.:00 мин.</p>
    </form>
    """.encode()
    fields = LotOnlineClient().parse_detail_fields(
        html, url, expected_external_id="lot-online:1761438",
    )
    assert fields["application_start_at"] is None
    assert fields["application_deadline"] == datetime(2026, 10, 21, 9, 0)


def test_arrested_primary_dates_are_owned_and_checked_for_conflicts():
    from bankrotai.connectors.lot_online import LotOnlineClientError
    primary = URL.replace("privatization.", "arrested.")
    catalogue = f"""<form name="product_form_111"><input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Квартира</h1>
      <dl><div><dt>Окончание приема заявок</dt><dd>25.01.2027 17:00</dd></div></dl>
      <a href="{primary}">Код лота</a></form>""".encode()
    url = "https://catalog.lot-online.ru/lot/111"

    class Session:
        headers = {}
        content = page()

        def get(self, target, **kwargs):
            assert target in {url, primary}
            if target == primary:
                assert kwargs["allow_redirects"] is False
            return SimpleNamespace(status_code=200, url=target, content=catalogue if target == url else self.content,
                                   raise_for_status=lambda: None)

    session = Session()
    client = LotOnlineClient(session=session)
    fields = client.fetch_detail_fields(url, expected_external_id="lot-online:111")
    assert fields["primary_auction_identity_verified"]
    assert fields["application_start_at"] == datetime(2026, 7, 31, 17)
    assert fields["auction_at"] == datetime(2027, 1, 28, 10)
    session.content = page("999")
    with pytest.raises(ValueError, match="identity"):
        client.fetch_detail_fields(url, expected_external_id="lot-online:111")
    session.content = page().replace(b"25/01", b"26/01")
    with pytest.raises(LotOnlineClientError, match="conflict"):
        client.fetch_detail_fields(url, expected_external_id="lot-online:111")


def test_minimum_price_bound_primary_updates_deadline_without_an_auction(monkeypatch):
    import asyncio
    from dataclasses import replace
    from datetime import timezone

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from bankrotai.connectors.registry.lot_online import LotOnlineConnector
    from bankrotai.db import Base, SourceLot
    from bankrotai.domain import NormalizedLot
    from bankrotai.logic import persist_lot
    from bankrotai.services.map_auction_dates import apply_dates, fetch_dates
    from bankrotai.services.map_view import build_map_lot_detail

    url = "https://catalog.lot-online.ru/lot/111"
    catalogue = f"""<form name="product_form_111"><input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Здание</h1>
      <dl><div><dt>Вид процедуры</dt><dd>Продажа по минимально допустимой цене</dd></div></dl>
      <a href="{URL}">Код лота</a></form>""".encode()
    primary = (page().replace(b"31/07/2026", b"30/10/2025")
               .replace(b"25/01/2027", b"11/02/2027")
               .replace(b"28/01/2027 10:00", b"30/10/2025 17:00"))
    calls = []

    class CaptureSession:
        headers = {}

        def get(self, target, **kwargs):
            calls.append(target)
            return SimpleNamespace(status_code=200, url=target, content={url: catalogue, URL: primary}[target],
                                   raise_for_status=lambda: None)

    connector = LotOnlineConnector()
    connector.client = LotOnlineClient(session=CaptureSession())
    stale = datetime(2025, 10, 30, 17)
    previous_end = datetime(2026, 12, 23, 17)
    seed = NormalizedLot(external_id="lot-online:111", source="lot-online", source_system="lot-online.ru",
                         title="Здание", description="", category="commercial", region_slug=None,
                         region_name=None, address=None, cadastral_number=None, vin=None, area=None,
                         start_price=1_000_000, current_price=None, auction_status="active", lot_url=url,
                         source_url=url, detail_level="detail", auction_type="Продажа по минимально допустимой цене",
                         application_start_at=stale, application_deadline=previous_end, auction_at=stale,
                         raw_data={"detail_enrichment_version": 6, "detail_identity_verified": True,
                                   "detail_external_id": "lot-online:111",
                                   "detail_observed_fields": ["application_start_at", "application_deadline", "auction_at"]})
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        record = persist_lot(session, seed)
        row = session.scalar(select(SourceLot))
        detail = asyncio.run(fetch_dates(connector, row))
        assert calls == [url, URL] and detail.raw_data["primary_auction_identity_verified"]
        assert detail.auction_at is None and detail.application_deadline == datetime(2027, 2, 11, 17)
        assert asyncio.run(connector.enrich_lot(replace(seed))).auction_at is None
        changes = apply_dates(session, source_id=row.id, detail=detail, fetched_at=datetime.now(timezone.utc))
        assert set(changes) == {"application_deadline"}
        assert row.auction_at == stale  # preserve the historical value for audit, don't project it as fact
        body = build_map_lot_detail(session, record.id)
        assert body["application_deadline"] == "2027-02-11T17:00:00+03:00"
        assert body["auction_at"] is None and body["auction_timing_kind"] == "minimum_price"
        assert not record.is_archived and record.auction_status == "active"


def test_rad_exact_form_recovers_hyphenated_source_dates_and_normalizes_declared_offsets():
    url = "https://catalog.lot-online.ru/lot/111"
    html = """<form name="product_form_111">
      <input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Продажа имущества</h1>
      <dl>
        <div><dt>Период приёма заявок:</dt><dd>19-12-2026 в 00:00 (UTC) – 27-12-2026 в 17:00 (МСК)</dd></div>
        <div><dt>Дата и время проведения аукциона:</dt><dd>30-12-2026, 09:00 +05:00</dd></div>
        <div><dt>Форма проведения торгов:</dt><dd>Электронный аукцион</dd></div>
      </dl></form>""".encode()
    got = LotOnlineClient().parse_detail_fields(html, url, expected_external_id="lot-online:111")
    assert got["auction_type"] == "Электронный аукцион"
    assert got["application_start_at"] == datetime(2026, 12, 19, 3)
    assert got["application_deadline"] == datetime(2026, 12, 27, 17)
    assert got["auction_at"] == datetime(2026, 12, 30, 7)


def test_rad_duplicate_label_or_backwards_range_never_creates_a_date():
    html = """<form name="product_form_111">
      <input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Продажа имущества</h1>
      <dl>
        <div><dt>Период приёма заявок</dt><dd>27.12.2026 17:00 — 23.12.2026 09:00</dd></div>
        <div><dt>Дата торгов</dt><dd>30.12.2026 09:00</dd></div>
        <div><dt>Дата торгов</dt><dd>31.12.2026 09:00</dd></div>
      </dl></form>""".encode()
    fields = LotOnlineClient().parse_detail_fields(html, "https://catalog.lot-online.ru/lot/111")
    assert all(fields[f] is None for f in ("application_start_at", "application_deadline", "auction_at"))


def test_rad_public_offer_does_not_republish_a_stale_auction_clock():
    html = """<form name="product_form_111">
      <input name="product_data[111][product_id]" value="111">
      <h1 class="ty-product-block-title">Продажа имущества</h1>
      <dl>
        <div><dt>Вид процедуры</dt><dd>Посредством публичного предложения</dd></div>
        <div><dt>Период приема заявок</dt><dd>19.12.2026 09:00 — 23.12.2026 09:00</dd></div>
        <div><dt>Дата торгов</dt><dd>30.12.2026 09:00</dd></div>
      </dl></form>""".encode()
    fields = LotOnlineClient().parse_detail_fields(html, "https://catalog.lot-online.ru/lot/111")
    assert fields["application_start_at"] == datetime(2026, 12, 19, 9)
    assert fields["application_deadline"] == datetime(2026, 12, 23, 9)
    assert fields["auction_at"] is None


@pytest.mark.parametrize("clock", ["23.12.2026 09:00 местное время", "23.12.2026 09:00 (YEKT)"])
def test_rad_unbound_declared_local_time_is_not_moscow(clock):
    from bankrotai.connectors.lot_online_dates import catalogue_clocks
    assert catalogue_clocks(clock) == []


def test_optional_sales_denial_keeps_verified_catalogue_and_stops_linked_requests(monkeypatch):
    client = LotOnlineClient()
    url = "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=123"
    sales = "https://sales.lot-online.ru/lot/123"
    monkeypatch.setattr(client, "_get_with_retry", lambda u: SimpleNamespace(content=b"", url=u))
    monkeypatch.setattr(client, "parse_detail_fields", lambda *a, **k: dict(
        detail_identity_verified=True, auction_type="Аукцион", sales_reference=(sales, "123"),
        address="Казань", application_deadline=datetime(2027, 3, 10)))
    calls = []

    def denied(target, **kwargs):
        calls.append(target)
        assert not kwargs["allow_redirects"]
        return SimpleNamespace(status_code=302, headers={"Location": "accessDenied.xhtml"})

    monkeypatch.setattr(client.session, "get", denied)
    from bankrotai.services.source_auction_facts import clock_outcome
    for deferred in (False, True):
        fields = client.fetch_detail_fields(url, expected_external_id="lot-online:123")
        assert fields["address"] == "Казань" and fields["linked_date_outcome"] == "sales_access_denied"
        assert not fields.get("auction_at") and fields["application_deadline"] == datetime(2027, 3, 10)
        assert fields["sales_deferred"] is deferred
        detail = SimpleNamespace(source_system="lot-online.ru", raw_data=fields)
        assert clock_outcome(detail, []) == "source_access_error"
        assert clock_outcome(detail, ["application_deadline"]) == "completed"
    assert calls == [sales]
