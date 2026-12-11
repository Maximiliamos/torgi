from datetime import datetime, timedelta

from bs4 import BeautifulSoup
import pytest

from bankrotai.connectors.etp_sources.public_offer_period import application_period


def page(offset=5):
    return f'''<div>11 декабря 2026 15:39:52 (UTC+{offset}) на момент последнего обновления</div>
    <table><tr><td><table><tr>
    <th>Дата начала интервала</th><th>Дата начала приема заявок на интервале</th>
    <th>Дата окончания приема заявок на интервале</th><th>Дата окончания интервала</th>
    </tr><tr><td>15.05.2026 00:00</td><td>15.05.2026 01:00</td><td>22.05.2026 20:00</td><td>23.05.2026 00:00</td></tr>
    <tr><td>23.05.2026 00:00</td><td>23.05.2026 02:00</td><td>03.07.2026 19:00</td><td>04.07.2026 00:00</td></tr>
    </table></td></tr></table>'''


@pytest.mark.parametrize('offset', [3, 5])
def test_application_columns_keep_their_own_bounds_and_convert_the_source_clock(offset):
    result = application_period(BeautifulSoup(page(offset), 'html.parser'))
    shift = timedelta(hours=3-offset)
    assert result == (datetime(2026, 5, 15, 1)+shift, datetime(2026, 7, 3, 19)+shift)


def test_missing_source_timezone_never_gets_a_guessed_conversion():
    assert application_period(BeautifulSoup(page().replace('(UTC+5)', ''), 'html.parser')) is None


def test_inverted_application_window_is_rejected():
    with pytest.raises(ValueError, match='inverted'):
        application_period(BeautifulSoup(page().replace('22.05.2026 20:00', '14.05.2026 20:00'), 'html.parser'))
