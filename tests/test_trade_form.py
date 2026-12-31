from types import SimpleNamespace

import pytest

from bankrotai.services.trade_form import classify_trade_form, trade_form_payload


@pytest.mark.parametrize(("label", "kind"), [
    ("Открытый аукцион", "AUCTION_OPEN"),
    ("Закрытый аукцион", "AUCTION_CLOSED"),
    ("Публичный голландский аукцион", "AUCTION_DUTCH"),
    ("Публичное предложение", "PUBLIC_OFFER"),
    ("Закрытое публичное предложение", "PUBLIC_OFFER_CLOSED"),
    ("Электронный конкурс", "COMPETITION"),
    ("Прямая продажа", "DIRECT_SALE"),
    ("Продажа по минимально допустимой цене", "MINIMUM_PRICE"),
    ("Закрытая форма подачи предложений о цене", "SEALED_BIDS"),
    ("Аукцион «Своя цена»", "OWN_PRICE"),
    ("Сообщение о предоставлении (реализации)", "NOTICE"),
    ("Аукцион", "UNKNOWN"),
    ("SALE", "UNKNOWN"),
    (None, "UNKNOWN"),
])
def test_native_label_classification(label, kind):
    assert classify_trade_form(label)[0] == kind


def test_axes_are_independent():
    assert classify_trade_form("Открытый аукцион с закрытой формой подачи предложений о цене") == (
        "AUCTION_OPEN", None, "CLOSED", "OPEN"
    )


def test_exact_publication_receipt_and_no_date_inference():
    row = SimpleNamespace(source_system="example", external_id="1", auction_type="auction", raw_data={})
    assert trade_form_payload(row)["trade_type"] == "UNKNOWN"
    row.auction_type = "public_offer"
    assert trade_form_payload(row)["trade_type"] == "PUBLIC_OFFER"
    assert trade_form_payload(row)["trade_type_verified"] is False
    receipt = {"source_system": row.source_system, "external_id": row.external_id,
               "status": "completed", "sha256": "a" * 64,
               "observed_auction_type": "Закрытое публичное предложение",
               "checked_at_utc": "2026-12-31T12:00:00+00:00"}
    row.raw_data["map_auction_timing_form_v1"] = receipt
    result = trade_form_payload(row)
    assert result["trade_type"] == "PUBLIC_OFFER_CLOSED"
    assert result["trade_type_verified"] is True
    assert result["auction_end_at"] is None
    receipt["external_id"] = "other"
    assert trade_form_payload(row)["trade_type_verified"] is False


def test_procedure_read_contract_and_exact_end():
    from datetime import datetime
    from bankrotai.db import SourceLot
    from bankrotai.services.auction_procedure_payload import build_lot_procedure

    row = SourceLot(id=11, source_system="example", external_id="1", auction_type="Открытый аукцион",
                    auction_at=datetime(2027, 1, 5, 10), raw_data={})
    receipt = {"source_system": "example", "external_id": "1", "status": "completed",
               "sha256": "a" * 64, "observed_auction_type": "Открытый аукцион",
               "checked_at_utc": "2026-12-31T12:00:00+00:00", "auction_end_at": "2027-01-05T12:00:00+03:00"}
    row.raw_data["map_auction_timing_form_v1"] = receipt
    row.raw_data["verified_source_fields"] = {"auction_at": {**receipt, "value": row.auction_at.isoformat()}}
    class ReadSession:
        def scalar(self, statement):
            return row

    payload = build_lot_procedure(ReadSession(), 7)
    assert payload["auction_type"] == row.auction_type
    assert payload["trade_type"] == "AUCTION_OPEN"
    assert payload["trade_type_verified"] is True
    assert payload["auction_end_at"] == datetime(2027, 1, 5, 12)
    row.auction_at = datetime(2027, 1, 5, 11)
    assert build_lot_procedure(ReadSession(), 7)["auction_end_at"] is None
    row.auction_at = datetime(2027, 1, 5, 10)
    receipt["auction_end_at"] = "2027-01-05"
    assert build_lot_procedure(ReadSession(), 7)["auction_end_at"] is None
    receipt["auction_end_at"] = "2027-01-05T09:00:00+03:00"
    assert build_lot_procedure(ReadSession(), 7)["auction_end_at"] is None
    receipt["auction_end_at"] = "2027-01-05T12:00:00+03:00"
    receipt["conflicting_date_fields"] = ["auction_at"]
    assert build_lot_procedure(ReadSession(), 7)["auction_end_at"] is None

def test_conflicting_explicit_observation_fails_closed():
    row = SimpleNamespace(source_system="example", external_id="1", auction_type="Закрытый аукцион",
                          raw_data={"map_auction_timing_form_v1": {
                              "source_system": "example", "external_id": "1",
                              "status": "completed", "sha256": "a" * 64,
                              "observed_auction_type": "Открытый аукцион",
                              "checked_at_utc": "2026-12-31T12:00:00+00:00"}})
    result = trade_form_payload(row)
    assert result["trade_type"] == "UNKNOWN"
    assert result["trade_type_verified"] is False
    assert result["trade_type_source"] == "conflicting_native_forms"
    row.auction_type = "auction"
    assert trade_form_payload(row)["trade_type_verified"] is True

def test_audit_counts_review_backlog_and_excludes_paused():
    from bankrotai.services.trade_form_audit import active_trade_form_counts
    receipt = {"source_system": "example", "external_id": "1", "status": "completed",
               "sha256": "a" * 64, "observed_auction_type": "Открытый аукцион",
               "checked_at_utc": "2026-12-31T12:00:00+00:00"}
    class ReadSession:
        def execute(self, statement):
            assert "source_lots.is_active" in str(statement)
            assert "source_lots.is_archived" in str(statement)
            return [
                SimpleNamespace(source_system="example", external_id="1", auction_type="auction",
                                form_receipt=receipt, date_receipt=None),
                SimpleNamespace(source_system="example", external_id="2", auction_type="auction",
                                form_receipt=None, date_receipt=None),
            ]
    counts = active_trade_form_counts(ReadSession(), sources=["example", "empty", "tbankrot.ru"])
    assert counts["example"] == {"active": 2, "verified": 1, "review_required": 1, "unknown": 1,
                                "recognized": 1, "evidence:exact_native_receipt": 1, "evidence:stored_native_label": 1}
    assert counts["empty"]["active"] == 0
    assert "tbankrot.ru" not in counts
