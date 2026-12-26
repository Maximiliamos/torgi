from datetime import datetime, timezone, timedelta, date
import json
from types import SimpleNamespace
import pytest
from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.connectors.rad_sales import sales_period_dates
from bankrotai.connectors.registry.mets_public import parse_mets_lot
from bankrotai.services.map_auction_dates import candidates, RECEIPT
from bankrotai.services.roseltorg_dates import confirmed_day, document_start
from bankrotai.torgi_russia import TorgiRussiaClient
from test_map_auction_dates import sessions, mapped
from test_mets_snapshot import card
from test_rad_sales import DATE, HTML, URL
from test_torgi_russia import _new_site_lot


def test_recheck_only_gaps_then_throttle():
    factory = sessions()
    ids = mapped(factory, 2)
    now = datetime.now(timezone.utc)
    with factory() as db:
        gap, full = db.scalars(select(SourceLot)).all()
        full.application_start_at = datetime(2026, 12, 1)
        full.application_deadline = datetime(2027, 1, 1)
        full.auction_at = datetime(2027, 1, 3)
        for row in (gap, full):
            row.raw_data = {RECEIPT: {"version": 1, "checked_at_utc": now.isoformat(),
                "source_system": row.source_system, "external_id": row.external_id, "outcome": "completed"}}
        db.commit()
        assert candidates(db, ids, gap.source_system, now=now, include_complete=True) == [gap.id]
        gap.raw_data = {RECEIPT: {**gap.raw_data[RECEIPT], "gap_checked": True}}
        db.commit()
        assert not candidates(db, ids, gap.source_system, now=now, include_complete=True)
        assert candidates(db, ids, gap.source_system, now=now+timedelta(hours=1), include_complete=True) == [gap.id]


def test_document_date_has_no_invented_clock():
    deadline = datetime(2027, 1, 17, 23, 59)
    text = ("Срок начала приема заявок – «11» декабря 2026 года; "
            "Срок окончания приема заявок – «17» января 2027 года до 23 час. 59 мин по московскому времени;")
    assert document_start(text, deadline) == date(2026, 12, 11)
    assert document_start(text.replace("2026 года;", "2026 года 10:00 (МСК);"), deadline) == datetime(2026, 12, 11, 10)
    assert document_start(text * 2, deadline) is None
    assert document_start(text, deadline.replace(hour=21)) is None
    row = SimpleNamespace(source_system="roseltorg.ru", external_id="x", application_deadline=deadline,
        application_start_at=None, raw_data={"start_day_proof": {"external_id":"x", "deadline":deadline.isoformat(),
        "url":"https://com.roseltorg.ru/file/get/t/LotDocuments/id/234/name/s.doc", "sha256":"a"*64, "day":"2026-12-11"}})
    assert confirmed_day(row) == "2026-12-11"
    row.external_id = "y"
    assert not confirmed_day(row)


def test_sealed_result_is_not_auction():
    html = card(auction=None, sale_form="Открытый аукцион с закрытой формой представления предложений о цене")
    result = ('<div class="lot-info-item"><div class="title">Дата и время подведения результатов торгов</div>'
              '<div class="value">23.11.2026 12:51</div></div>')
    lot = parse_mets_lot(html.replace("info-type_3\">", "info-type_3\">" + result), "https://m-ets.ru/215028-134")
    assert lot.raw_data["sealed_result_at"] == "23.11.2026 12:51:00"
    assert lot.auction_at is None


def test_referenced_primary_rejects_another_lot():
    item = _new_site_lot()
    item["stages"] = {"end_bid_time": "2026-12-20 18:00:00"}
    flight = '25:{"lot":"$fa"}\nfa:' + json.dumps(item) + '\n'
    html = f"<script>self.__next_f.push({json.dumps([1,flight])})</script>"
    assert TorgiRussiaClient.parse_lot_page(html, f"https://торги-россии.рф/lot/{item['id']}").application_deadline
    with pytest.raises(RuntimeError, match="primary detail identity"):
        TorgiRussiaClient.parse_lot_page(html, "https://торги-россии.рф/lot/999")


def test_complete_rad_table_requires_contiguous_offsets(monkeypatch):
    monkeypatch.setattr("bankrotai.connectors.rad_pages.time.sleep", lambda _: None)
    split = HTML.index("<tr><td>13.")
    first = HTML[:split].replace("<tr><td>", '<tr data-ri="0"><td>')
    last = HTML[split:].split("</tbody>")[0].replace("<tr>", '<tr data-ri="1">')
    table = first[first.index("<table>"):] + '</tbody></table>'
    page = first[:first.index("<table>")] + """
    <form id="formMain" action="/e-auction/auctionLotProperty.xhtml">
    <input name="javax.faces.ViewState" value="x"><div id="formMain:j_idt12"><div>""" + table + """
    </div><div class="ui-paginator"><span class="ui-paginator-prev ui-state-disabled"></span>
    <a class="ui-paginator-page ui-state-active">1</a></div></div>
    <script id="formMain:j_idt12_s">rows:1,rowCount:2,page:0,</script></form></body></html>"""
    def parse(body):
        def post(url, **kw):
            assert kw["data"]["formMain:j_idt12_first"] == "1"
            xml = '<partial-response><update id="formMain:j_idt12"><![CDATA[' + body + ']]></update></partial-response>'
            return SimpleNamespace(status_code=200, content=xml.encode())
        return sales_period_dates(page.encode(), reference=(URL, "РАД-123"), http_date=DATE,
                                  session=SimpleNamespace(post=post))
    assert parse(last)["application_deadline"] == datetime(2027, 1, 18, 14)
    assert "application_deadline" not in parse(last.replace('ri="1"', 'ri="0"'))


def test_open_competition_reads_bidding_start_only():
    form = "Открытый конкурс с открытой формой представления предложений о цене"
    html = card(auction=None, sale_form=form)
    item = '<div class="lot-info-item"><div class="title">{}</div><div class="value">23.11.2026 {}</div></div>'
    result = item.format("Дата и время подведения результатов торгов", "12:00")
    bid = item.format("Начало подачи предложений о цене имущества", "11:00")
    def read(extra):
        return parse_mets_lot(html.replace('info-type_3">', 'info-type_3">' + extra), "https://m-ets.ru/215028-134")
    assert read(result + bid).auction_at == datetime(2026, 11, 23, 11)
    assert read(result).auction_at is None
    assert read(bid + bid.replace("11:00", "12:00")).auction_at is None

def test_schedule_retry_and_proof_scope(monkeypatch):
    from unittest.mock import MagicMock
    import requests
    from bankrotai.services import roseltorg_dates as r

    url = "https://com.roseltorg.ru/file/get/t/LotDocuments/id/234/name/s.doc"
    def lot():
        return SimpleNamespace(source_system="roseltorg.ru", external_id="x",
            application_deadline=datetime(2027, 1, 17, 23, 59), application_start_at=None,
            raw_data={"schedule_attachment": url})

    session = MagicMock()
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = 200
    response.iter_content.return_value = [b"%PDF-data"]
    session.get.side_effect = [requests.ConnectionError(), response]
    monkeypatch.setattr(r, "read_attachment", lambda buf: ("sample", None))
    monkeypatch.setattr(r, "document_start", lambda text, deadline: date(2026, 12, 11))
    row = r.enrich(lot(), session, 5)
    assert session.get.call_count == 2 and r.confirmed_day(row) == "2026-12-11"
    session.get.side_effect = requests.Timeout()
    raw = r.enrich(lot(), session, 5).raw_data
    assert raw["schedule_status"] == "transport_error" and session.get.call_count == 4
    assert "start_day_proof" in r.schedule_receipt(row, raw)
    assert "start_day_proof" not in r.schedule_receipt(row, dict(raw, schedule_attachment=url+"x"))
    response.status_code = 429
    session.get.side_effect = [response]
    assert r.enrich(lot(), session, 5).raw_data["schedule_status"] == "http_429"
