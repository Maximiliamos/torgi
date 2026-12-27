import pytest
from bs4 import BeautifulSoup
from bankrotai.connectors.rad_sales import sales_period_dates, sales_reference

URL = "https://sales.lot-online.ru/e-auction/auctionLotProperty.xhtml?parm=lotUnid=960000549393;mode=just"
DATE = "Sat, 12 Dec 2026 13:54:40 GMT"
HTML = """<html><body><h1><em class="field-lot">РАД-123</em><em class="field-lot">Лот №37</em></h1>
<input id="formMain:inputServerTime" value="16:54:40">
<table><thead><tr><th>Время начала периода, начала приема заявок</th>
<th>Время окончания приема заявок</th><th>Время окончания периода</th></tr></thead><tbody>
<tr><td>05.11.2026 00:00</td><td>11.12.2026 14:00</td><td>13.12.2026 00:00</td></tr>
<tr><td>13.12.2026 00:00</td><td>18.01.2027 14:00</td><td>19.01.2027 14:00</td></tr>
</tbody></table></body></html>"""


def parse(html):
    return sales_period_dates(html.encode(), reference=(URL, "РАД-123"), http_date=DATE)


def test_rad_application_window_excludes_period_stop():
    dates = parse(HTML)
    assert dates["application_start_at"].isoformat() == "2026-11-05T00:00:00"
    assert dates["application_deadline"].isoformat() == "2027-01-18T14:00:00"
    assert "auction_at" not in dates
    assert not parse(HTML.replace("16:54:40", "17:54:40"))
    assert not parse(HTML.replace("18.01.2027", "20.01.2027"))
    with pytest.raises(ValueError):
        parse(HTML.replace("РАД-123", "РАД-124"))


def test_rad_only_uses_exact_owned_sales_links():
    def form(url):
        return BeautifulSoup(f'<a href="{url}">РАД-123</a>', "html.parser")
    assert sales_reference(form(URL)) == (URL, "РАД-123")
    for bad in (URL + "&other=1", URL.replace("sales.", "another."), URL.replace("https:", "http:")):
        assert sales_reference(form(bad)) is None


@pytest.mark.parametrize("clock", [
    '<span class="gray1">01.02.2027</span> c 11:00',
    '<span class="gray1">01.02.2027 11:00</span><span class="gray1">01.02.2027 12:00</span>',
])
def test_rad_auction_scoped_windows(clock):
    content = HTML.split("<table>")[0] + f"""
    <div id="new-form-prop"><div class="page-product"><div class="tender">
    Аукцион с открытой формой подачи предложений
    <p>Время проведения процедуры <em class="gray1">{clock}</em></p>
    <p>Период приёма заявок <em class="gray1"><span class="gray1">14.12.2026 09:00</span>
    <span class="gray1">29.01.2027 17:00</span></em></p></div></div></div>"""
    def read(raw):
        return sales_period_dates(raw.encode(), reference=(URL, "РАД-123"), http_date=DATE, auction=True)
    result = read(content)
    assert result["auction_at"].isoformat() == "2027-02-01T11:00:00"
    assert result["application_deadline"].isoformat() == "2027-01-29T17:00:00"
    assert not read(content.replace("29.01", "09.02"))
    assert not read(content.replace("16:54:40", "21:54:40"))
    assert not read(content.replace('class="tender"', 'class="related"'))


@pytest.mark.parametrize(("block", "fields"), [
    ("""<p>Период приёма заявок <em class="gray1"><span class="gray1">14.12.2026 09:00</span>
      <span class="gray1">29.01.2027 17:00</span></em></p>""",
     {"application_start_at": "2026-12-14T09:00:00", "application_deadline": "2027-01-29T17:00:00"}),
    ("""<p>Время проведения процедуры <em class="gray1"><span class="gray1">01.02.2027</span>
      c 11:00</em></p>""", {"auction_at": "2027-02-01T11:00:00"}),
])
def test_rad_auction_saves_independently_verified_partial_timetable(block, fields):
    prefix = HTML.split("<table>")[0]
    content = prefix + f'''
      <div id="new-form-prop"><div class="page-product"><div class="tender">
      Аукцион с открытой формой подачи предложений {block}</div></div></div>'''
    dates = sales_period_dates(content.encode(), reference=(URL, "РАД-123"), http_date=DATE, auction=True)
    observed = {field: value.isoformat() for field, value in dates.items() if not field.startswith("primary_")}
    assert observed == fields
    assert dates["primary_auction_identity_verified"] is True


def test_rad_navigation_and_id_must_point_to_one_lot():
    def page(url, label="Открыть в прежней версии"):
        return BeautifulSoup(f'<a href="{url}">{label}</a><a href="{URL}">РАД-123</a>', "html.parser")
    assert sales_reference(page(URL)) == (URL, "РАД-123")
    assert sales_reference(page(URL.replace("393", "394"))) is None
    assert sales_reference(page(URL, "РАД-456")) is None


def test_rad_first_page_only_proves_start():
    pager = """<div class="ui-paginator"><span class="ui-paginator-prev ui-state-disabled"></span>
    <a class="ui-paginator-page ui-state-active">1</a></div>"""
    html = HTML.replace("</table>", "</table>" + pager)
    dates = parse(html)
    assert dates["application_start_at"].isoformat() == "2026-11-05T00:00:00"
    assert "application_deadline" not in dates
    assert "sales_interim_deadlines" not in dates
    assert not parse(html.replace(">1</a>", ">2</a>"))
    assert not parse(html.replace("ui-state-disabled", "enabled"))


@pytest.mark.parametrize("day, accepted", [(11, True), (12, False), (19, True), (20, False)])
def test_only_verified_intermediate_application_deadlines_are_not_final(monkeypatch, day, accepted):
    from datetime import datetime
    from types import SimpleNamespace
    from bankrotai.connectors.lot_online import LotOnlineClient, LotOnlineClientError

    client = LotOnlineClient()
    schedule = HTML.replace("<td>13.12.2026 00:00</td><td>18.01.2027", (
        "<td>13.12.2026 00:00</td><td>19.12.2026 14:00</td><td>20.12.2026 14:00</td></tr>"
        "<tr><td>20.12.2026 14:00</td><td>18.01.2027"
    ))
    reply = SimpleNamespace(content=schedule.encode(), url=URL, headers={"Date": DATE},
                            status_code=200, raise_for_status=lambda: None)
    monkeypatch.setattr(client, "_get_with_retry", lambda url: reply)
    monkeypatch.setattr(client.session, "get", lambda *args, **kwargs: reply)
    monkeypatch.setattr(client, "parse_detail_fields", lambda *args, **kwargs: {
        "detail_identity_verified": True, "auction_type": "Публичное предложение",
        "application_deadline": datetime(2026, 12, day, 14), "sales_reference": (URL, "РАД-123"),
    })
    if not accepted:
        with pytest.raises(LotOnlineClientError, match="conflict"):
            client.fetch_detail_fields(URL)
        return
    row = client.fetch_detail_fields(URL)
    assert row["catalogue_period_deadline"] == datetime(2026, 12, day, 14)
    assert "sales_interim_deadlines" not in row
    assert row["application_deadline"] == datetime(2027, 1, 18, 14)
