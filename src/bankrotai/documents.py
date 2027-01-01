from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import LotDocument, LotDocumentChange, LotDocumentVersion, SourceLot


# These are document-level bindings, not arbitrary version attributes (e.g. pages).
# A native revision may change only with different bytes. This guard does not
# establish native authenticity; that remains the collector's responsibility.
_BINDING_KEYS = ("scope", "source_external_id", "native_lot_number", "native_document_id", "native_document_kind")
_REVISION_KEY = "native_revision_id"


class DocumentIdentityConflict(ValueError):
    """A retained binding would be silently relabelled; require review instead."""


def record_document_version(
    session: Session,
    *,
    source_lot_id: int,
    external_document_id: str,
    filename: str,
    content: bytes,
    storage_key: str,
    source_url: str | None = None,
    document_kind: str | None = None,
    mime_type: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> tuple[LotDocument, LotDocumentVersion, bool]:
    """Record an immutable document version; returns created_version as the third value."""

    digest = hashlib.sha256(content).hexdigest()
    incoming = metadata or {}
    if "source_external_id" in incoming:
        source = session.get(SourceLot, source_lot_id)
        if source is None or incoming["source_external_id"] != source.external_id:
            raise DocumentIdentityConflict("source_lot_binding_conflict")
    document = session.scalar(
        select(LotDocument).where(
            LotDocument.source_lot_id == source_lot_id,
            LotDocument.external_document_id == external_document_id,
        ).with_for_update()
    )
    if document is None:
        document = LotDocument(
            source_lot_id=source_lot_id,
            external_document_id=external_document_id,
            filename=filename,
            source_url=source_url,
            document_kind=document_kind,
        )
        session.add(document)
        session.flush()
    else:
        if document_kind is not None and document_kind != document.document_kind:
            # The role lives on the document, so changing it would also relabel
            # all older versions (including versions with unknown role).
            raise DocumentIdentityConflict("document_kind_conflict")

        versions = session.scalars(select(LotDocumentVersion).where(
            LotDocumentVersion.document_id == document.id,
        )).all()
        duplicate = None
        for retained in versions:
            previous = retained.metadata_json or {}
            for key in _BINDING_KEYS:
                if key in incoming and key in previous and incoming[key] != previous[key]:
                    raise DocumentIdentityConflict("document_binding_conflict")
            if retained.sha256 == digest:
                # Same bytes cannot establish a missing binding or different
                # native revision in an already immutable version row.
                for key in (*_BINDING_KEYS, _REVISION_KEY):
                    if key in incoming and (key not in previous or incoming[key] != previous[key]):
                        raise DocumentIdentityConflict("document_version_binding_conflict")
                if mime_type is not None and mime_type != retained.mime_type:
                    raise DocumentIdentityConflict("document_version_mime_conflict")
                duplicate = retained
            elif (_REVISION_KEY in incoming and _REVISION_KEY in previous
                  and incoming[_REVISION_KEY] == previous[_REVISION_KEY]):
                raise DocumentIdentityConflict("native_revision_content_conflict")
        if duplicate is not None:
            # A duplicate is strictly read-only, even when its caller supplies
            # another filename, URL, or storage key.
            return document, duplicate, False
        document.filename = filename
        document.source_url = source_url or document.source_url

    version = LotDocumentVersion(
        document_id=document.id,
        sha256=digest,
        storage_key=storage_key,
        mime_type=mime_type,
        size_bytes=len(content),
        metadata_json=metadata,
    )
    session.add(version)
    session.flush()
    return document, version, True


def compare_document_versions(
    session: Session,
    from_version_id: int,
    to_version_id: int,
) -> LotDocumentChange:
    before = session.get(LotDocumentVersion, from_version_id)
    after = session.get(LotDocumentVersion, to_version_id)
    if before is None or after is None:
        raise ValueError("Both document versions must exist")
    if before.document_id != after.document_id:
        raise ValueError("Document versions belong to different documents")
    if before.id == after.id:
        raise ValueError("Choose two different document versions")
    existing = session.scalar(select(LotDocumentChange).where(
        LotDocumentChange.from_version_id == before.id,
        LotDocumentChange.to_version_id == after.id,
    ))
    if existing is not None:
        return existing
    before_meta = before.metadata_json or {}
    after_meta = after.metadata_json or {}
    changed_metadata = {
        key: {"before": before_meta.get(key), "after": after_meta.get(key)}
        for key in sorted(set(before_meta) | set(after_meta))
        if before_meta.get(key) != after_meta.get(key)
    }
    summary = {
        "content_changed": before.sha256 != after.sha256,
        "size": {"before": before.size_bytes, "after": after.size_bytes},
        "mime_type": {"before": before.mime_type, "after": after.mime_type},
        "metadata_changes": changed_metadata,
    }
    change = LotDocumentChange(
        document_id=before.document_id,
        from_version_id=before.id,
        to_version_id=after.id,
        summary_json=summary,
    )
    session.add(change)
    session.flush()
    return change
