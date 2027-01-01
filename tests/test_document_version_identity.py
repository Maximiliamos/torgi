from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.db import Base, CanonicalLot, LotDocument, LotDocumentVersion, SourceLot
from bankrotai.documents import DocumentIdentityConflict, record_document_version


@pytest.fixture
def retained():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        canonical = CanonicalLot(canonical_key="synthetic", title="Synthetic")
        session.add(canonical)
        session.flush()
        source = SourceLot(canonical_lot_id=canonical.id, source_system="test", external_id="lot-7")
        session.add(source)
        session.flush()
        yield session, source.id
    engine.dispose()


def write(retained, **changes):
    session, source_id = retained
    values = dict(source_lot_id=source_id, external_document_id="document-1", filename="initial.pdf",
                  content=b"synthetic bytes", storage_key="private/first", source_url="https://example.invalid/first",
                  document_kind="notice", mime_type="application/pdf", metadata={
                      "scope": "lot", "source_external_id": "lot-7", "native_lot_number": "7",
                      "native_document_id": "document-1", "native_document_kind": "notice",
                      "native_revision_id": "r1", "pages": 1,
                  })
    values.update(changes)
    return record_document_version(session, **values)


def test_duplicate_is_read_only_and_keeps_existing_storage(retained):
    doc, version, _ = write(retained)
    same_doc, same_version, created = write(retained, filename="renamed.pdf", storage_key="private/copy",
                                             source_url="https://example.invalid/copy", document_kind=None,
                                             mime_type=None, metadata=None)
    assert not created and same_doc.id == doc.id and same_version.id == version.id
    assert doc.filename == "initial.pdf" and doc.source_url == "https://example.invalid/first"
    assert doc.document_kind == "notice" and version.storage_key == "private/first"
    assert version.metadata_json["native_revision_id"] == "r1"


@pytest.mark.parametrize("changes", [
    {"document_kind": "contract"},
    {"metadata": {"scope": "notice"}},
    {"metadata": {"source_external_id": "lot-8"}},
    {"metadata": {"native_lot_number": "8"}},
    {"metadata": {"native_document_id": "document-2"}},
    {"metadata": {"native_document_kind": "contract"}},
    {"metadata": {"native_revision_id": "r2"}},
    {"mime_type": "text/plain"},
])
def test_duplicate_conflict_leaves_document_and_version_unchanged(retained, changes):
    doc, version, _ = write(retained)
    session, _ = retained
    with pytest.raises(DocumentIdentityConflict):
        write(retained, filename="changed.pdf", source_url="https://example.invalid/changed", **changes)
    session.flush()
    assert not session.dirty and doc.filename == "initial.pdf" and doc.document_kind == "notice"
    assert doc.source_url == "https://example.invalid/first" and version.metadata_json["scope"] == "lot"
    assert len(session.scalars(select(LotDocumentVersion)).all()) == 1


def test_unknown_role_or_binding_cannot_be_added_to_same_bytes(retained):
    doc, version, _ = write(retained, document_kind=None, metadata=None, mime_type=None)
    for changes in ({"document_kind": "notice"}, {"metadata": {"scope": "lot"}},
                    {"metadata": {"native_revision_id": "r1"}}, {"mime_type": "application/pdf"}):
        args = dict(document_kind=None, metadata=None, mime_type=None)
        args.update(changes)
        with pytest.raises(DocumentIdentityConflict):
            write(retained, **args)
    assert doc.document_kind is None and version.metadata_json is None


def test_new_bytes_may_have_new_revision_nonbinding_metadata_and_display_name(retained):
    doc, old, _ = write(retained)
    _, new, created = write(retained, content=b"changed bytes", filename="second.pdf",
                            metadata={"scope": "lot", "native_revision_id": "r2", "pages": 2})
    assert created and new.id != old.id and old.metadata_json["pages"] == 1
    assert new.metadata_json["pages"] == 2 and doc.filename == "second.pdf"
    with pytest.raises(DocumentIdentityConflict):
        write(retained, content=b"changed again", metadata={"native_revision_id": "r1"})
    with pytest.raises(DocumentIdentityConflict):
        write(retained, content=b"changed again", metadata={"native_lot_number": "8"})
    with pytest.raises(DocumentIdentityConflict):
        write(retained, content=b"changed again", document_kind="contract", metadata=None)
    assert len(retained[0].scalars(select(LotDocumentVersion)).all()) == 2


def test_same_external_id_in_another_lot_is_not_cross_linked(retained):
    doc, _, _ = write(retained)
    session, source_id = retained
    source = session.get(SourceLot, source_id)
    another = SourceLot(canonical_lot_id=source.canonical_lot_id, source_system="test", external_id="lot-8")
    session.add(another)
    session.flush()
    other_doc, _, created = write(retained, source_lot_id=another.id,
                                   metadata={"scope": "lot", "source_external_id": "lot-8"})
    assert created and other_doc.id != doc.id
    assert len(session.scalars(select(LotDocument)).all()) == 2


def test_initial_metadata_cannot_claim_another_lot(retained):
    with pytest.raises(DocumentIdentityConflict):
        write(retained, metadata={"scope": "lot", "source_external_id": "lot-8"})
    assert retained[0].scalars(select(LotDocument)).all() == []
    assert retained[0].scalars(select(LotDocumentVersion)).all() == []
