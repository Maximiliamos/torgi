"""Require exact, value-bound source evidence before rebuilding legacy GEO."""
from datetime import datetime, timezone
from urllib.parse import urlsplit
import re

from sqlalchemy import and_, or_, select

from bankrotai.db import ProcessedLot, SourceLot
from bankrotai.services.individual_lot_identity import unscoped_procedure_identity
from bankrotai.services.source_verification_metadata import (
    source_field_evidence_sha256,
    source_field_value_sha256,
    verification_value,
)

_TB_SOURCES = ("tbankrot", "tbankrot.ru")
_TB_PREFIXES = tuple(scheme + host + "/item" for scheme in ("https://", "http://")
                     for host in ("tbankrot.ru", "www.tbankrot.ru"))


def _verified_field(owner: SourceLot, name: str, value: str | None) -> bool:
    if value in (None, "") or getattr(owner, name, None) != value:
        return False
    raw = owner.raw_data if isinstance(owner.raw_data, dict) else {}
    fields = raw.get("verified_source_fields")
    proof = fields.get(name) if isinstance(fields, dict) else None
    if not isinstance(proof, dict):
        return False
    if proof.get("proof_version") != 3 or proof.get("field") != name:
        return False
    actual = verification_value(value)
    if proof.get("value") != actual:
        return False
    if proof.get("value_sha256") != source_field_value_sha256(actual):
        return False
    evidence_sha = proof.get("evidence_sha256") or proof.get("sha256")
    if (
        not isinstance(evidence_sha, str)
        or not re.fullmatch(r"[a-f0-9]{64}", evidence_sha)
        or proof.get("sha256") != evidence_sha
        or raw.get("repair_evidence_sha256") != evidence_sha
    ):
        return False
    if proof.get("source_system") != owner.source_system or proof.get("external_id") != owner.external_id:
        return False
    proof_url = proof.get("source_url")
    if not isinstance(proof_url, str) or not proof_url or proof_url not in {owner.source_url, owner.lot_url}:
        return False
    try:
        parsed_proof_url = urlsplit(proof_url)
    except ValueError:
        return False
    if parsed_proof_url.scheme not in {"http", "https"} or parsed_proof_url.hostname not in {"tbankrot.ru", "www.tbankrot.ru"}:
        return False
    try:
        checked_at = datetime.fromisoformat(str(proof.get("checked_at_utc", "")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if checked_at.tzinfo is None or checked_at.astimezone(timezone.utc) > datetime.now(timezone.utc):
        return False
    expected_proof_sha = source_field_evidence_sha256(
        field=name,
        source_system=owner.source_system,
        external_id=owner.external_id,
        source_url=proof_url,
        checked_at_utc=str(proof.get("checked_at_utc")),
        evidence_sha256=str(evidence_sha),
        value=actual,
    )
    return proof.get("field_evidence_sha256") == expected_proof_sha


def geographic_source_identity_available(session, lot, result=None):
    source = getattr(lot, "source_system", None)
    external = getattr(lot, "external_id", None)
    if unscoped_procedure_identity(source, external):
        return False

    def card_url(url):
        if not isinstance(url, str):
            return False
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        return parsed.hostname in {"tbankrot.ru", "www.tbankrot.ru"} and parsed.path == "/item"

    imported = source in _TB_SOURCES and any(card_url(url) for url in (
        getattr(lot, "lot_url", None), getattr(lot, "source_url", None)))
    if not imported or (result is not None and getattr(result, "source", None) == "manual"):
        return True
    owner = session.scalar(select(SourceLot).where(
        SourceLot.processed_lot_id == lot.id,
        SourceLot.source_system == source,
        SourceLot.external_id == external,
    ).limit(1))
    if owner is None:
        return False
    if result is not None:
        cadastre = getattr(result, "cadastral_number", None)
        return _verified_field(owner, "cadastral_number", cadastre) if cadastre else _verified_field(
            owner, "address", getattr(lot, "address", None),
        )
    return _verified_field(owner, "cadastral_number", getattr(lot, "cadastral_number", None)) or _verified_field(
        owner, "address", getattr(lot, "address", None),
    )


def geographic_source_identity_condition():
    """SQL-side eligibility gate for exact v3 field evidence.

    SQL checks the persisted identity/value binding and proof version. The
    Python gate and the read-only integrity audit additionally recompute the
    SHA-256 of the actual value before a GEO write is accepted.
    """
    is_imported = and_(ProcessedLot.source_system.in_(_TB_SOURCES), or_(
        *(or_(column == prefix, column.like(prefix + "?%"), column.like(prefix + "#%"))
          for column in (ProcessedLot.lot_url, ProcessedLot.source_url)
          for prefix in _TB_PREFIXES),
    ))
    unscoped = or_(*(
        and_(
            ProcessedLot.source_system == source,
            ProcessedLot.external_id.regexp_match(r"^(?:" + source.replace(".", r"\.") + r":)?\d+$"),
        )
        for source in ("sistematorg.com", "aukcioncenter.ru")
    ))

    def proven(name):
        proof = SourceLot.raw_data["verified_source_fields"][name]
        value = getattr(ProcessedLot, name)
        proof_url = proof["source_url"].as_string()
        evidence_sha = SourceLot.raw_data["repair_evidence_sha256"].as_string()
        return and_(
            value.is_not(None),
            getattr(SourceLot, name) == value,
            proof["proof_version"].as_integer() == 3,
            proof["field"].as_string() == name,
            proof["value"].as_string() == value,
            proof["value_sha256"].as_string().regexp_match(r"^[a-f0-9]{64}$"),
            proof["field_evidence_sha256"].as_string().regexp_match(r"^[a-f0-9]{64}$"),
            proof["sha256"].as_string() == evidence_sha,
            proof["evidence_sha256"].as_string() == evidence_sha,
            proof["source_system"].as_string() == SourceLot.source_system,
            proof["external_id"].as_string() == SourceLot.external_id,
            or_(proof_url == SourceLot.source_url, proof_url == SourceLot.lot_url),
        )

    owned = select(SourceLot.id).where(
        SourceLot.processed_lot_id == ProcessedLot.id,
        SourceLot.source_system == ProcessedLot.source_system,
        SourceLot.external_id == ProcessedLot.external_id,
        or_(proven("cadastral_number"), proven("address")),
    ).correlate(ProcessedLot).exists()
    return and_(unscoped.is_not(True), or_(is_imported.is_not(True), owned))
