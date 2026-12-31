from types import SimpleNamespace

from bankrotai.services.publication_fields import reasons


def check(source="bidexpert.ru", **facts):
    row = SimpleNamespace(source_system=source, external_id="lot", id=10, start_price=None,
                          current_price=None, auction_at=None, auction_type=None)
    proof = {"version": 1, "source_system": source, "external_id": "lot", "source_lot_id": 10,
             "sha256": "a"*64, "outcome": "completed", **facts}
    return dict(reasons(row, {"map_auction_dates_refresh": proof}))


def test_completion_alone_cannot_close_price_or_date():
    assert check() == {"date": "review", "price": "review"}
    assert check(source_lot_id=12, initial_price_state="zero")["price"] == "review"
    assert check(initial_price_state="positive")["price"] == "lost"
    assert check(initial_price_state="zero")["price"] == "zero"


def test_conflict_overrides_non_applicability():
    proof = dict(auction_at_applicable=False, not_applicable_date_fields=["auction_at"])
    assert check(**proof)["date"] == "schedule"
    assert check(**proof, conflicting_date_fields=["auction_at"])["date"] == "conflict"
    assert check(outcome="source_access_error")["date"] == "access"
    assert check("other", initial_price_state="zero")["price"] == "review"
