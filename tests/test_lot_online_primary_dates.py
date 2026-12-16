from datetime import datetime
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from bankrotai.connectors.lot_online import LotOnlineClient
from bankrotai.connectors.lot_online_dates import checked_primary_url, parse_primary_dates, primary_lot_url

URL='https://privatization.lot-online.ru/lot/details.html?lotId=200716003'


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
