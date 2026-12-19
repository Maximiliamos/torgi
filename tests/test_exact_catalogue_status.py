from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from bankrotai.connectors.etp_sources.pagination import page_evidence
from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.detail_freshness import needs_status_detail, reuse_detail_evidence
from bankrotai.services.publication_recovery import restore_confirmed_status
from test_gis_batch_persistence import make_lot, sessions
from test_map_lifecycle import publication


def test_recover_exact_card_and_reuse_only_verified_status():
    factory = sessions()
    lot_id = publication(factory)
    with factory() as s:
        row = s.scalar(select(SourceLot))
        lot = s.get(ProcessedLot, lot_id)
        detail = make_lot("sistematorg.com:123:4", "sistematorg.com")
        detail.source_url = "https://sistematorg.com/trade_view.php?trade_nid=123"
        detail.raw_data = dict(trade_id=123, lot_id=4, individual_lot_identity_verified=True,
                               detail_status_verified=True, per_lot_detail_verified=True, is_property_lot=True)
        detail.auction_status = "scheduled"
        row.external_id = lot.external_id = detail.external_id
        row.source_system = lot.source_system = detail.source_system
        row.source_url = detail.source_url
        row.source_status = lot.auction_status = "unknown"
        row.is_active = False
        row.archive_reason = "source_status_unverified"
        row.last_seen_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5)
        row.raw_data = {}
        s.flush()
        args = dict(source_id=row.id, detail=detail, run_id=None)
        now = datetime.now(timezone.utc)
        assert not restore_confirmed_status(s, fetched_at=now-timedelta(hours=2), **args)
        detail.raw_data["lot_id"] = 5
        assert not restore_confirmed_status(s, fetched_at=now, **args)
        detail.raw_data["lot_id"] = 4
        row.is_archived = True
        assert not restore_confirmed_status(s, fetched_at=now, **args)
        row.is_archived = False
        assert restore_confirmed_status(s, fetched_at=now, **args)
        assert row.is_active and row.source_status == lot.auction_status == "scheduled"
        detail.auction_status = "unknown"
        assert needs_status_detail(detail, row, {})
        assert not needs_status_detail(detail, row, detail.raw_data)
        reuse_detail_evidence(detail, row, detail.raw_data, {"per_lot_detail_verified": False})
        assert detail.auction_status == "scheduled" and detail.raw_data["per_lot_detail_verified"]


@pytest.mark.parametrize("source", ["sistematorg.com", "nistp.ru"])
def test_js_pager_requires_matching_previous_and_current(source):
    html = """<ul class="pagination"><li><a onclick="pagenum_send(3)">3</a></li>
    <li class="active"><a onclick="pagenum_send(4)">4</a></li></ul>"""
    assert page_evidence(source, html * 2, 4, None, None, 10) == "terminal"
    assert page_evidence(source, html.replace("send(3)", "send(5)"), 4, None, None, 10) == "unknown"
    assert page_evidence(source, html, 4, "5", None, 10) == "more"


def test_vertrades_terminal_needs_disabled_forward_navigation():
    html = """<div class="pagination-work"><a href="?page=4&amp;page=3">3</a>
    <a class="pagination_link last active" href="?page=4&amp;page=4">4</a>
    <span class="pagination_next"></span></div>"""
    assert page_evidence("vertrades.ru", html, 4, None, None, 10) == "terminal"
    assert page_evidence("vertrades.ru", html.replace("span", "a"), 4, None, None, 10) == "unknown"


def test_postback_end_requires_current_span_after_previous_link():
    html = """<table><tr><td class="pager"><span>Pages</span><a href="javascript:__doPostBack('p','')">383</a>
    <span>384</span></td></tr></table>"""
    assert page_evidence("zakazrf.ru", html, 384, None, None, 4) == "terminal"
    assert page_evidence("zakazrf.ru", html.replace("</td>", "<a>&gt;&gt;</a></td>"), 384, None, None, 4) == "unknown"
