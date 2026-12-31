import hashlib
import json

import pytest

from bankrotai.services.catalogue_reconciliation import (
    compare_historical_inventory, coverage, reconcile_journal, snapshot_index, snapshot_state,
)
from bankrotai.services.electro_catalogue_replay import raw_individual_ids, replay_electro
from test_electro_torgi_catalogue import card, listing


def page(cursor=None, nxt=None, pagination="terminal", signature="p1", ordinal=1):
    return {"ordinal": ordinal, "observed_at": "2026-12-30T00:00:00Z",
        "cursor": cursor, "next": nxt, "scope": "scope-1", "filter": "filter-1",
        "signature": signature, "pagination": pagination, "quarantine": False,
        "checkpoint_sha256": "proof", "raw_ids": ["native-1"],
        "rows": [{"id": "source:1", "outcome": "accepted"}], "reused": []}


def part(pages, **changes):
    return {"run": "run-1", "parent_run": None, "status": "success", "pages": pages,
            "filter": "filter-1", "pages_scanned": len(pages), "items_failed": 0,
            "review_pending": False, "quarantine": False, "catalogue_end_reached": True, **changes}


def test_clean_journal_not_certified_independent_inventory():
    result = reconcile_journal({"source": "source", "parts": [part([page()])]}, {})
    assert result["structural_chain_without_observed_issues"]
    assert not result["complete_independent_inventory_verified"]
    assert result["accepted_or_reused_comparison"]["unmatched_exact_active_ids"] == 1
    assert result["publications"][0]["evidence"][0]["run"] == "run-1"
    assert result["raw_vs_normalized_identity_relation"] == "unproven_do_not_subtract"


def test_repeated_page_and_false_terminal_are_diagnostics_not_loss():
    result = reconcile_journal({"source": "source", "parts": [part([page(), page(ordinal=2)])]}, {})
    assert result["issues"]["repeated_page_signature_in_scope"] == 1
    assert result["issues"]["page_after_terminal"] == 1
    assert result["repeated_normalized_occurrences_in_scope"] == 1
    assert result["unique_normalized_publications"] == 1


def test_resume_requires_exact_checkpoint_and_filter():
    first = part([page(nxt="a", pagination="more")], status="partial", catalogue_end_reached=False,
                 resume_cursor="a", checkpoint_sha256="wrong")
    second = part([page(cursor="a", signature="p2")], run="run-2", parent_run="run-1")
    result = reconcile_journal({"source": "source", "parts": [first, second]}, {})
    assert result["issues"]["resume_chain_unproven"] == 1
    second["filter"] = "changed"
    assert "missing_receipts_or_filter_changed" in reconcile_journal({"source": "source", "parts": [first, second]}, {})["issues"]


def test_snapshot_duplicate_null_id_is_unknown_not_lot_loss(tmp_path):
    snapshot = tmp_path / "rows.jsonl"
    rows = [{"source": "akosta.info", "external_id": None, "source_lot_id": n, "active_publication": True}
            for n in (1, 2)]
    rows.append({"source": "source", "external_id": "source:1", "source_lot_id": 3, "active_publication": True,
                 "canonical_id": 7, "in_map": True})
    snapshot.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"snapshot_sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
        "snapshot_at_utc": "2026-12-30T00:00:00Z", "map_dataset": "r19", "rows": len(rows)}))
    meta, index = snapshot_index(manifest, snapshot)
    assert meta["active_rows_without_exported_identity"] == {"akosta.info": 2}
    assert coverage([{"id": "source:1"}], index, "source")["canonical_map_point_ids"] == 1
    assert snapshot_state(index, "akosta.info", "akosta:1")["reason"] == "inactive_absent_or_unexported_identity_unproven"
    snapshot.write_text("invalid")
    with pytest.raises(ValueError, match="digest"):
        snapshot_index(manifest, snapshot)


def test_offline_electro_declared_positions_not_individual_ids(tmp_path):
    # Two procedures in two saved pages (one repeated) do not constitute two individual IDs.
    (tmp_path / "list-1.html").write_text(listing(1, 2, card(123, count=2)), encoding="utf-8")
    (tmp_path / "list-2.html").write_text(listing(2, 2, card(123, count=2)), encoding="utf-8")
    result = replay_electro(tmp_path)
    assert result["issues"]["repeated_page_identity_set"] == 1
    assert result["issues"]["repeated_procedure_identity"] == 1
    assert result["counts"]["declared_positions"] == 2
    assert result["counts"]["unknown_positions"] == 2
    assert not result["full_individual_coverage_verified"]


def test_raw_lot_links_require_exact_canonical_parent_and_scope():
    url = "https://bankrotstvo.electro-torgi.ru/oaof/123"
    html = (f'<link rel="canonical" href="{url}"><div id="lots">'
            '<a href="/oaof/123/lots/9">a</a><a href="/oaof/123/lots/9">b</a>'
            '<a href="/oaof/999/lots/8">wrong procedure</a><a href="/oaof/123/lots/7?filter=1">q</a></div>')
    assert raw_individual_ids(html.encode(), url) == {"9"}
    assert raw_individual_ids(html.replace(url, "https://example.org/").encode(), url) == set()


def test_same_sample_93_to_94_logic_tracks_exact_id_not_position(tmp_path):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([[1, "oaof-123", "9", False], [1, "oaof-123", "", False]]))
    report = {"source": "electro-torgi.ru", "counts": {"sale_property_confirmed": 1},
              "procedures": [{"procedure": "oaof-123", "declared_positions": 2}],
              "publications": [{"id": "electro-torgi.ru:oaof-123-9",
                                "individual_receipt": {"sha256": "dummy"}, "sale_property_confirmed": True}]}
    comparison = compare_historical_inventory(report, path)
    assert comparison["same_procedure_position_counts"] and comparison["same_known_individual_ids"]
    assert comparison["newly_saved_exact_ids"] == ["electro-torgi.ru:oaof-123-9"]

def test_native_subpage_batches_reconcile_ordinals_and_repair_repeat():
    def native(number, repair=False):
        return {"scope": "category", "requested": number, "observed_zero": number - 1,
                "signature": str(number), "repair": repair, "pagination": "more",
                "raw_ids": [str(number)], "count_proof_issue": False, "boundary_overlap": repair}
    a = page(nxt="next", pagination="more", ordinal=2)
    a["subpages"] = [native(1), native(2)]
    b = page(cursor="next", signature="p2", ordinal=4)
    b["subpages"] = [native(1, repair=True), native(2, repair=True)]
    result = reconcile_journal({"source": "source", "parts": [part([a,b], pages_scanned=4)]}, {})
    assert "journal_ordinal_gap" not in result["issues"]
    assert "receipt_count_differs_from_run_pages" not in result["issues"]
    assert result["native_receipt_pages"] == 4
    assert result["native_repair_repeated_pages"] == 2
    assert result["native_boundary_overlaps"] == 2
    assert result["unique_raw_native_ids"] == 2
