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

def test_procedure_price_checked_only_for_matching_exact_identity_and_value():
    from datetime import datetime, timezone
    from decimal import Decimal
    from bankrotai.services.auction_procedure_payload import _procedure_price
    from bankrotai.services.source_verification_metadata import verification_value
    row = SimpleNamespace(source_system="example", external_id="1", start_price=Decimal("1000"))
    proof = {"source_system": "example", "external_id": "1", "sha256": "a" * 64,
             "checked_at_utc": "2026-12-31T12:00:00+00:00", "value": verification_value(row.start_price)}
    row.raw_data = {"verified_source_fields": {"start_price": proof}}
    assert _procedure_price(row, "start_price") == {"start_price": 1000.0,
        "start_price_checked_at": datetime(2026, 12, 31, 12, tzinfo=timezone.utc)}
    proof["external_id"] = "other"
    assert _procedure_price(row, "start_price")["start_price_checked_at"] is None
    proof["external_id"] = "1"
    row.start_price = Decimal("1100")
    assert _procedure_price(row, "start_price")["start_price_checked_at"] is None

def test_form_lane_bounded_and_nonduplicating():
    from datetime import datetime, timezone
    from bankrotai.services.auction_review_queue import interleave_form_reviews
    stamp = datetime(2026, 12, 1, tzinfo=timezone.utc)
    ordinary = list(range(1, 81))
    forms = [(stamp, i) for i in range(71, 81)]
    got = interleave_form_reviews(ordinary, forms)
    assert got[:9] == [1, 2, 3, 4, 5, 6, 7, 8, 71]
    assert got[9:18] == [9, 10, 11, 12, 13, 14, 15, 16, 72]
    assert len(got) == len(set(got)) == 80
    assert got[-4:] == [77, 78, 79, 80]


def test_form_only_review_due_in_existing_candidates(monkeypatch):
    from datetime import datetime, timezone, timedelta
    from bankrotai.services import map_auction_dates as dates

    now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    clock = datetime(2027, 1, 5, 12)
    source = "example"
    rows = []
    for ident in range(1, 12):
        receipt = {"version": dates.VERSION, "source_system": source, "external_id": str(ident),
                   "checked_at_utc": (now - timedelta(hours=13)).isoformat()}
        if ident == 1:
            receipt["checked_at_utc"] = now.isoformat()
        if ident == 2:
            receipt["outcome"] = "source_access_error"
        if ident == 3:
            receipt.update({"status": "completed", "sha256": "a" * 64,
                            "observed_auction_type": "Открытый аукцион"})
        values = {"id": ident, "external_id": str(ident), "source_system": source,
                  "auction_type": "auction", "is_active": ident != 4, "application_start_at": clock,
                  "application_deadline": clock, "auction_at": clock,
                  "address": "address", "cadastral_number": "1:2:3:4",
                  "start_price": 100, "current_price": 100,
                  "raw_data": {dates.RECEIPT: receipt}}
        rows.append(SimpleNamespace(_mapping=values, **values))
    monkeypatch.setattr(dates, "_candidate_rows", lambda *_: rows)
    monkeypatch.setattr(dates, "_latest_catalogue_start", lambda *_: None)
    monkeypatch.setattr(dates, "_review_priority", lambda *_: None)
    assert dates.candidates(None, None, source, now=now, prioritize_review=True) == [5, 6, 7, 8, 9, 10]
    assert dates.candidates(None, None, "tbankrot.ru", now=now, prioritize_review=True) == []
    assert dates.candidates(None, None, source, now=now, prioritize_review=False) == []


@pytest.mark.parametrize(("label", "kind", "direction", "submission"), [
    ("\u042d\u043b\u0435\u043a\u0442\u0440\u043e\u043d\u043d\u044b\u0439 \u0430\u0443\u043a\u0446\u0438\u043e\u043d", "AUCTION", None, None),
    ("\u0410\u0443\u043a\u0446\u0438\u043e\u043d \u0432 \u044d\u043b\u0435\u043a\u0442\u0440\u043e\u043d\u043d\u043e\u0439 \u0444\u043e\u0440\u043c\u0435", "AUCTION", None, None),
    ("\u0410\u0443\u043a\u0446\u0438\u043e\u043d \u043d\u0430 \u043f\u043e\u0432\u044b\u0448\u0435\u043d\u0438\u0435", "AUCTION", "ASCENDING", None),
    ("\u041e\u0442\u043a\u0440\u044b\u0442\u044b\u0435 \u0442\u043e\u0440\u0433\u0438 \u043f\u043e\u0441\u0440\u0435\u0434\u0441\u0442\u0432\u043e\u043c \u043f\u0443\u0431\u043b\u0438\u0447\u043d\u043e\u0433\u043e \u043f\u0440\u0435\u0434\u043b\u043e\u0436\u0435\u043d\u0438\u044f", "PUBLIC_OFFER", None, None),
])
def test_explicit_native_forms_do_not_invent_axes(label, kind, direction, submission):
    assert classify_trade_form(label) == (kind, direction, submission, None)
    row = SimpleNamespace(source_system="example", external_id="1", auction_type=label, raw_data={})
    assert not trade_form_payload(row)["trade_type_verified"]
    receipt = {"source_system": "example", "external_id": "1", "status": "completed",
               "sha256": "a"*64, "checked_at_utc": "2026-12-31T12:00:00+00:00",
               "observed_auction_type": label}
    row.raw_data["map_auction_timing_form_v1"] = receipt
    assert trade_form_payload(row)["trade_type_verified"]
    row.auction_type = "direct_sale"
    assert not trade_form_payload(row)["trade_type_verified"]
    row.auction_type = label
    receipt["external_id"] = "other"
    assert not trade_form_payload(row)["trade_type_verified"]


@pytest.mark.parametrize(("source", "host", "label"), [
    ("centerr.ru", "bankrupt.centerr.ru", "\u0410\u0443\u043a\u0446\u0438\u043e\u043d"),
    ("arbbitlot.ru", "torgi.arbbitlot.ru", "\u0410\u0443\u043a\u0446\u0438\u043e\u043d"),
    ("etpu.ru", "bankrupt.etpu.ru", "auction"),
])
def test_exact_typed_auction_receipt(source, host, label):
    from copy import deepcopy
    from datetime import datetime, timezone, timedelta

    url = f"https://{host}/public/auctions/lots/view/123/"
    external_id = f"{source}:auctions-123"
    receipt = {"version": 1, "source_lot_id": 8, "source_system": source,
               "external_id": external_id, "status": "completed", "outcome": "completed",
               "sha256": "a" * 64, "checked_at_utc": datetime.now(timezone.utc).isoformat(),
               "observed_auction_type": label, "sales_deferred": False,
               "detail_url": url, "requested_url": url, "source_url": url}
    row = SimpleNamespace(id=8, source_system=source, external_id=external_id,
                          lot_url=url, auction_type=label,
                          raw_data={"map_auction_timing_form_v1": receipt,
                                    "map_auction_dates_refresh": deepcopy(receipt),
                                    "detail_identity_verified": True,
                                    "individual_lot_identity_verified": True,
                                    "detail_enrichment_status": "success"})
    verified = trade_form_payload(row)
    assert verified["trade_type_verified"]
    assert verified["trade_type"] == "AUCTION"
    assert all(verified[k] is None for k in ("bidding_direction", "price_submission_type", "participation_type"))

    mutations = [
        ("outer", "external_id", f"{source}:auctions-124"),
        ("outer", "lot_url", url.replace(host, "evil.example")),
        ("outer", "lot_url", url.replace("auctions", "public-offers")),
        ("outer", "lot_url", url + "?other=1"),
        ("outer", "auction_type", "public_offer"),
        ("raw", "individual_lot_identity_verified", False),
        ("raw", "detail_identity_verified", False),
        ("raw", "detail_enrichment_status", "review"),
        ("raw", "sale_type", "public-offers"),
        ("raw", "trade_form", "public_offer"),
        ("receipt", "external_id", f"{source}:auctions-124"),
        ("receipt", "source_lot_id", 9),
        ("receipt", "requested_url", url.replace(host, "evil.example")),
        ("receipt", "detail_url", url.replace("123", "124")),
        ("receipt", "source_url", url.replace("auctions", "public-offers")),
        ("receipt", "status", "source_access_error"),
        ("receipt", "outcome", "review"),
        ("receipt", "sales_deferred", True),
        ("receipt", "checked_at_utc", (datetime.now(timezone.utc)+timedelta(days=1)).isoformat()),
        ("latest", "sha256", "b"*64),
        ("latest", "status", "source_access_error"),
        ("latest", "outcome", "review"),
    ]
    for scope, key, value in mutations:
        altered = deepcopy(row)
        if scope == "outer":
            setattr(altered, key, value)
        elif scope == "raw":
            altered.raw_data[key] = value
        elif scope == "receipt":
            altered.raw_data["map_auction_timing_form_v1"][key] = value
            altered.raw_data["map_auction_dates_refresh"][key] = value
        else:
            altered.raw_data["map_auction_dates_refresh"][key] = value
        assert not trade_form_payload(altered)["trade_type_verified"], (scope, key, value)
