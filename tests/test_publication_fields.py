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


def test_legacy_trade_id_is_not_an_individual_lot():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from bankrotai.db import Base, SourceLot
    from bankrotai.services.publication_fields import gaps
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for src in ("sistematorg.com", "tbankrot.ru", "fedresurs.ru"):
            db.add(SourceLot(canonical_lot_id=1, source_system=src, external_id=src+":1234", title="Lot", category="land",
                             description="20246-ОТПП Test", is_active=True, is_archived=False))
        db.flush()
        assert sorted((f, k) for _, f, k in gaps(db)) == [("date", "schedule"), ("price", "identity")]


def test_field_quality_counts_all_and_caps_read_only_sample(monkeypatch):
    from bankrotai.services import publication_fields
    rows = [SimpleNamespace(id=i, external_id=f"lot:{i}", source_system="bidexpert.ru", lot_url=(
        "https://bidexpert.ru/lots/1?session_token=private" if i == 1 else f"https://bidexpert.ru/lots/{i}")) for i in range(1, 21)]
    monkeypatch.setattr(publication_fields, "gaps", lambda _: ((row, "price", "review") for row in rows))
    result = publication_fields.field_quality(None)
    assert len(result) == 1 and result[0]["count"] == 20 and result[0]["open"]
    assert len(result[0]["sample"]) == publication_fields.FIELD_SAMPLE_LIMIT
    assert result[0]["sample"][0] == {"source_lot_id": 1, "external_id": "lot:1", "lot_url": None}
    assert result[0]["sample"][1]["lot_url"] == "https://bidexpert.ru/lots/2"


def test_field_pages_snapshot_reconciles_counts_and_caps_bytes(monkeypatch):
    import json
    from bankrotai.services import publication_fields as module

    rows = [SimpleNamespace(id=i, external_id=f"lot:{i}", source_system="bidexpert.ru",
                            lot_url=f"https://bidexpert.ru/lots/{i}") for i in range(1, 61)]
    monkeypatch.setattr(module, "gaps", lambda _: ((row, "price", "review") for row in reversed(rows)))
    full = module.field_quality_with_pages(None)
    record = full["publication_fields"][0]
    assert full["publication_fields_snapshot_at"]
    assert record["count"] == 60 and record["page_items_complete"] is True
    assert [item["source_lot_id"] for item in record["page_items"]] == list(range(1, 61))
    monkeypatch.setattr(module, "FIELD_PAGE_MAX_ROWS", 20)
    capped = module.field_quality_with_pages(None)["publication_fields"][0]
    assert capped["count"] == 60 and len(capped["page_items"]) == 20 and capped["page_items_complete"] is False
    monkeypatch.setattr(module, "FIELD_PAGE_MAX_BYTES", 200)
    capped = module.field_quality_with_pages(None)["publication_fields"][0]
    assert capped["count"] == 60 and capped["page_items_complete"] is False
    assert sum(len(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1 for item in capped["page_items"]) <= 200
    assert len(capped["sample"]) == module.FIELD_SAMPLE_LIMIT
