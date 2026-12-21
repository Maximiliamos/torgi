from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from bankrotai.connectors.lot_online import LotOnlineClient
from bankrotai.services.etp_cdtrf_canary import round_auction_time
from bankrotai.services.map_auction_dates import needs_date_refresh
from bankrotai.services.source_auction_facts import auction_timing_kind


@pytest.mark.parametrize("linked,expected", [("432", True), ("433", False)])
def test_embedded_rad_procedure_belongs_to_owned_primary(linked, expected):
    def group(title, text):
        return f"""<div class="auction_request dates">
        <h4 class="ty-control-group__label">{title}</h4>
        <p class="ty-control-group__item">{text} (MCK) -</p></div>"""

    body = f"""<form name="product_form_123"><input name="product_data[123][product_id]" value="123">
    <h1 class="ty-product-block-title">Помещение в аренду</h1>
    <a href="https://lease.lot-online.ru/lot/details.html?lotId=432">Карточка процедуры</a></form>
    <div id="lotAjax"><script>options.lot_id = {linked};</script>
    <div id="lot_activity_block">
    {group("Прием заявок", "27/11/2026 00:00 - 11/12/2026 08:00")}
    {group("Время проведения", "14/12/2026 09:00 - 14/12/2026 10:00")}
    </div></div>"""
    result = LotOnlineClient().parse_detail_fields(
        body.encode(), "https://catalog.lot-online.ru/index.php?dispatch=products.view&product_id=123",
        expected_external_id="lot-online:123")
    assert result["auction_at"] == (datetime(2026, 12, 14, 9) if expected else None)
    assert result["application_deadline"] == (datetime(2026, 12, 11, 8) if expected else None)


def test_dutch_rounds_are_not_the_global_deadline_or_result():
    periods = [{"start": f"{d}.12.2026 10:00", "end": f"{d}.12.2026 18:00",
                "auction_time": f"{d+1}.12.2026 12:00"} for d in (20, 25)]
    detail = {"trade_type": "Публичный голландский аукцион", "price_periods": periods}
    tz = ZoneInfo("Europe/Moscow")
    for day, expected in ((19, 21), (22, 26), (31, 26)):
        assert round_auction_time(detail, datetime(2026, 12, day, tzinfo=tz)) == datetime(
            2026, 12, expected, 12, tzinfo=tz)
    periods.reverse()
    assert round_auction_time(detail, datetime(2026, 12, 19, tzinfo=tz)) is None


@pytest.mark.parametrize("host", ["bidexpert.ru", "torgi.gov.ru"])
def test_competition_deadline_is_not_an_auction_start(host):
    key = "12345678901234567890_1"
    original = {"id": key, "biddForm": {"code": "EK", "name": "Электронный конкурс"},
                "biddStartTime": "2026-11-25T16:00:00Z", "biddEndTime": "2026-12-27T15:59:00Z"}
    row = SimpleNamespace(source_system=host, raw_data={"raw": original}, auction_type="Электронный конкурс",
                          external_id="torgi_gov:" + key if host == "torgi.gov.ru" else "bidexpert:123456",
                          application_start_at=datetime(2026, 11, 25, 19),
                          application_deadline=datetime(2026, 12, 27, 18, 59), auction_at=None)
    assert auction_timing_kind(row) == "competition"
    assert not needs_date_refresh(row)
    assert row.auction_at is None
    row.auction_at = datetime(2026, 12, 28, 12)
    assert auction_timing_kind(row) == "auction"
    row.auction_at = None
    row.application_deadline = None
    assert needs_date_refresh(row)
