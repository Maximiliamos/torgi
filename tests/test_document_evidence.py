from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from bankrotai.db import LotDocument, LotDocumentVersion, SourceLot
from bankrotai.services.document_evidence import inspect_version, interpret_fields


NOTICE = """Лот № 7
Начальная цена лота: 125 000,00 руб.
Дата и время начала приема заявок: 01.01.2027 10:00 МСК
Дата и время окончания приема заявок: 02.01.2027 10:00 МСК
Дата и время проведения аукциона: 03.01.2027 12:00 МСК
Форма торгов: аукцион
Кадастровый номер объекта: 76:01:1234567:10
Адрес объекта недвижимости: г. Тестовый, ул. Примерная, д. 11
Адрес организатора: г. Тестовый, ул. Другая, д. 2
Размер задатка: 1000 руб.
"""


def test_explicit_roles_and_time_zone():
    fields = interpret_fields(NOTICE, lot_number="7")
    assert len(fields) == 7
    assert fields["start_price"]["value"] == "125000.00"
    assert fields["application_start_at"]["value"] == "2027-01-01T07:00:00+00:00"
    assert fields["address"]["value"].endswith("д. 11")
    assert fields["auction_type"]["value"] == "auction"


@pytest.mark.parametrize("suffix", [
    "\nЛот № 8\nНачальная цена лота: 1 руб.",
    "\nЛот № 7\nНачальная цена лота: 1 руб.",
    "\nПозиция лот № 9: часть извещения",
])
def test_multiple_lot_identity_fails_closed(suffix):
    assert not interpret_fields(NOTICE + suffix, lot_number="7")


def test_conflicting_prices_and_bad_calendar():
    result = interpret_fields(NOTICE + "\nНачальная цена лота: 1 руб.", lot_number="7")
    assert result["start_price"]["state"] == "review"
    result = interpret_fields(NOTICE.replace("02.01.2027", "01.01.2026"), lot_number="7")
    assert result["application_start_at"]["state"] == "review"
    assert result["application_deadline"]["state"] == "review"


def test_no_currency_or_zone_guess():
    result = interpret_fields("Лот № 7\nНачальная цена лота: 100\n"
                              "Дата и время проведения аукциона: 01.01.2027 12:00", lot_number="7")
    assert all(item["state"] == "review" for item in result.values())


def test_unsafe_address_does_not_become_candidate():
    result = interpret_fields("Лот № 7\nАдрес объекта недвижимости: г. Тестовый, ул. Ленина, д. 1; телефон 123",
                              lot_number="7")
    assert result["address"]["state"] == "review"


def record(content: bytes):
    source = SimpleNamespace(id=1, source_system="torgi.gov.ru", external_id="native-7",
                             is_active=True, is_archived=False, raw_data={"lotNumber": 7})
    for key in ("start_price", "auction_type", "cadastral_number", "address",
                "application_start_at", "application_deadline", "auction_at"):
        setattr(source, key, None)
    version = SimpleNamespace(id=3, document_id=2, size_bytes=len(content),
                              sha256=sha256(content).hexdigest(), mime_type="text/plain",
                              metadata_json={"scope": "lot", "source_external_id": "native-7",
                                             "native_lot_number": "7"})
    document = SimpleNamespace(id=2, source_lot_id=1, document_kind="notice")
    session = Mock()
    session.get.side_effect = (
        lambda cls, id_: {(SourceLot, 1): source, (LotDocumentVersion, 3): version,
                           (LotDocument, 2): document}.get((cls, id_)))
    session.scalar.return_value = 3
    return session, source, version, document


def call(session, content):
    return inspect_version(session, version_id=3, source_id=1, source_system="torgi.gov.ru",
                           external_id="native-7", content=content)


def test_exact_version_pipeline_and_conflicting_stored_value():
    blob = NOTICE.encode()
    session, source, _, _ = record(blob)
    source.start_price = 100
    result = call(session, blob)
    assert result["state"] == "candidate_review"
    assert result["fields"]["start_price"] == {"state": "review", "reason": "stored_value_conflict"}
    assert result["fields"]["cadastral_number"]["state"] == "candidate"
    assert result["field_locations"]["cadastral_number"] == ["line/7"]
    session.commit.assert_not_called()
    session.add.assert_not_called()


@pytest.mark.parametrize("defect", ["wrong_source", "other_lot", "old", "digest", "scope", "bad_meta"])
def test_binding_rejected_before_decoder(defect):
    blob = NOTICE.encode()
    session, source, version, document = record(blob)
    if defect == "wrong_source":
        source.external_id = "another"
    elif defect == "other_lot":
        document.source_lot_id = 9
    elif defect == "old":
        session.scalar.return_value = 4
    elif defect == "digest":
        version.sha256 = "f" * 64
    elif defect == "bad_meta":
        version.metadata_json = ["untyped"]
    elif defect == "scope":
        version.metadata_json["scope"] = "procedure"
    with patch("bankrotai.services.document_evidence.decode_document") as decoder:
        assert call(session, blob)["state"] == "review"
        decoder.assert_not_called()


def test_ocr_never_supplies_candidate():
    blob = NOTICE.encode()
    session, _, version, _ = record(blob)
    version.mime_type = "application/pdf"
    from bankrotai.services.document_formats import Decoded
    with patch("bankrotai.services.document_evidence.decode_document", return_value=Decoded("ocr", (), "ocr_requires_review")):
        assert call(session, blob)["reason"] == "ocr_requires_review"

def test_real_sqlite_version_ingestion_to_interpretation():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from bankrotai.db import Base, CanonicalLot
    from bankrotai.documents import record_document_version

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="test-synthetic", title="Synthetic")
        session.add(canonical)
        session.flush()
        source = SourceLot(canonical_lot_id=canonical.id, source_system="torgi.gov.ru",
                           external_id="native-7", raw_data={"lotNumber": 7})
        session.add(source)
        session.flush()
        blob = NOTICE.encode()
        _, version, created = record_document_version(
            session, source_lot_id=source.id, external_document_id="doc-synthetic",
            filename="synthetic.txt", content=blob, storage_key="fixture", mime_type="text/plain",
            document_kind="auction_notice", metadata={"scope": "lot", "source_external_id": "native-7",
                                                       "native_lot_number": "7"})
        assert created
        result = inspect_version(session, version_id=version.id, source_id=source.id,
                                 source_system=source.source_system, external_id=source.external_id,
                                 content=blob)
        assert len(result["fields"]) == 7
        assert source.start_price is None and source.auction_at is None
        _, revised, _ = record_document_version(
            session, source_lot_id=source.id, external_document_id="doc-synthetic",
            filename="synthetic.txt", content=blob + b"\n", storage_key="fixture-new")
        assert revised.id != version.id
        assert inspect_version(session, version_id=version.id, source_id=source.id,
                               source_system=source.source_system, external_id=source.external_id,
                               content=blob)["reason"] == "superseded_version"
