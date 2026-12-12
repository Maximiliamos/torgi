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
