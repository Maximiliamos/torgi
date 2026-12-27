import pytest

from bankrotai.connectors.etp_sources.pagination import page_evidence


def link(n):
    return f'<a href="/etp/trade/list.html?processStatus=BID_SUBMISSION&amp;page={n}">{n}</a>'


HTML = ('<select name="processStatus"><option selected value="BID_SUBMISSION">active</option></select>'
        f'<table><tr><td>Страницы: [ {link(1)} | {link(22)} | <strong>23</strong> ]</td></tr></table>')


def test_native_ausib_last_page():
    assert page_evidence("ausib.ru", HTML, 23, None, None, 3) == "terminal"
    assert page_evidence("ausib.ru", HTML, 23, None, None, 0) == "unknown"
    assert page_evidence("ausib.ru", HTML, 23, "24", None, 3) == "more"


@pytest.mark.parametrize("html", [
    HTML.replace("BID_SUBMISSION", "OTHER"),
    HTML.replace("page=22", "page=21"),
    HTML.replace(" ]", ""),
    HTML.replace("23</strong>", "24</strong>"),
    HTML.replace(link(22), link(21)),
    HTML.replace(" ]", f" | {link(24)} ]"),
    HTML.replace("/etp/trade/", "https://other.invalid/etp/trade/"),
    HTML + HTML,
])
def test_unproven_ausib_pager(html):
    assert page_evidence("ausib.ru", html, 23, None, None, 3) == "unknown"
