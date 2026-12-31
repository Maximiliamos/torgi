from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from bankrotai.services.retained_period_only import retained_period_only


@pytest.fixture
def case():
    source, eid, sha = "nistp.ru", "nistp.ru:1:2", "a" * 64
    row = SimpleNamespace(source_system=source, external_id=eid, id=1, auction_at=None,
                          auction_type="Публичное предложение", application_start_at=datetime(2026, 12, 1),
                          application_deadline=datetime(2027, 2, 1))
    identity = dict(version=1, source_system=source, external_id=eid, source_lot_id=1)
    prior = dict(identity, sha256=sha, status="completed", outcome="completed",
                 checked_at_utc="2026-12-30T12:00:00+00:00", observed_auction_type=row.auction_type,
                 auction_at_applicable=False, not_applicable_date_fields=["auction_at"],
                 observed_fields=["application_start_at", "application_deadline"], detail_url="https://example.test/1")
    latest = dict(identity, status="error", outcome="source_access_error", checked_at_utc="2026-12-31T12:00:00+00:00")
    proofs = {f: dict(source_system=source, external_id=eid, sha256=sha, source_url=prior["detail_url"],
                      value=getattr(row, f).isoformat()) for f in ("application_start_at", "application_deadline")}
    return row, {"map_auction_timing_form_v1": prior, "verified_source_fields": proofs}, latest


def test_exact_period_survives_later_access_error(case):
    assert retained_period_only(*case)


@pytest.mark.parametrize("change", ["wrong_id", "changed_clock", "conflict", "new_form", "not_error", "missing_proof"])
def test_unproven_period_stays_review(case, change):
    row, raw, latest = deepcopy(case)
    if change == "wrong_id":
        raw["map_auction_timing_form_v1"]["external_id"] = "wrong"
    elif change == "changed_clock":
        row.application_deadline = datetime(2027, 3, 1)
    elif change == "conflict":
        raw["date_conflicts"] = ["auction_at"]
    elif change == "new_form":
        latest["observed_auction_type"] = "Открытый аукцион"
    elif change == "not_error":
        latest["status"] = "completed"
    else:
        raw["verified_source_fields"].pop("application_deadline")
    assert not retained_period_only(row, raw, latest)
