"""Offline, version-bound document evidence; never writes auction fields."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from bankrotai.db import LotDocument, LotDocumentVersion, SourceLot
from bankrotai.services.document_formats import MAX_BYTES, Rejected, decode_document

_LABELS = {
    "начальная цена продажи": "start_price",
    "начальная цена лота": "start_price",
    "начальная цена имущества": "start_price",
    "дата и время начала приема заявок": "application_start_at",
    "дата и время окончания приема заявок": "application_deadline",
    "дата и время проведения аукциона": "auction_at",
    "форма торгов": "auction_type",
    "кадастровый номер объекта": "cadastral_number",
    "адрес объекта недвижимости": "address",
}
_FORMS = {"аукцион": "auction", "публичное предложение": "public_offer",
          "продажа без объявления цены": "no_price",
          "аукцион с закрытой формой подачи предложений": "sealed_bids"}
_HEADER = re.compile(r"(?im)^\s*лот\s*(?:№|номер)\s*(\d{1,6})\s*$")
_CONFLICT = re.compile(r"(?i)смежн|соседн|гранича|организатор|место приема|контакт|задаток|правообладател|телефон|паспорт|снилс|электронн\w+ почт")


def _normalize(field: str, value: str) -> str | None:
    value = value.strip()
    if field == "start_price":
        match = re.fullmatch(r"([0-9 ]{1,15}(?:[.,]\d{1,2})?)\s*(?:руб\.?|рублей|₽)", value, re.I)
        if not match:
            return None
        try:
            price = Decimal(match[1].replace(" ", "").replace(",", "."))
            return format(price.quantize(Decimal("0.01")), "f") if 0 < price < Decimal("10000000000000") else None
        except InvalidOperation:
            return None
    if field.endswith("_at") or field == "application_deadline":
        match = re.fullmatch(r"(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2})\s+(МСК|UTC)", value, re.I)
        if not match:
            return None
        try:
            zone = timezone(timedelta(hours=3)) if match[2].upper() == "МСК" else timezone.utc
            return datetime.strptime(match[1], "%d.%m.%Y %H:%M").replace(tzinfo=zone).astimezone(timezone.utc).isoformat()
        except ValueError:
            return None
    if field == "auction_type":
        return _FORMS.get(value.casefold())
    if field == "cadastral_number":
        return value if re.fullmatch(r"\d{2}:\d{2}:\d{6,7}:\d{1,10}", value) else None
    if field == "address":
        # Only explicit property line; never contacts, apartment owner, or arbitrary text.
        if (8 <= len(value) <= 250 and not _CONFLICT.search(value)
                and re.search(r"(?i)\b(?:ул\.|улица|проспект|пер\.|переулок)\s", value)
                and re.search(r"(?i)\b(?:д\.|дом)\s*\d", value)
                and not re.search(r"[@;\n]|\b\d{10,}\b", value)):
            return " ".join(value.split())
    return None


def interpret_fields(text: str, *, lot_number: str) -> dict[str, dict[str, Any]]:
    """Require a single exact native lot section; no procedure-wide fallback."""
    if not re.fullmatch(r"[1-9]\d{0,5}", lot_number) or len(text) > 500_000:
        return {}
    headers = list(_HEADER.finditer(text))
    # Unknown/duplicate lot markers prevent mixing the section with another asset.
    if len(headers) != 1 or headers[0][1] != lot_number:
        return {}
    if len(re.findall(r"(?i)\bлот\s*(?:№|номер)\s*\d", text)) != 1:
        return {}
    found: dict[str, set[str]] = defaultdict(set)
    invalid: set[str] = set()
    for line in text[headers[0].end():].splitlines():
        label, sep, value = line.strip().partition(":")
        field = _LABELS.get(" ".join(label.casefold().replace("ё", "е").split()))
        if not sep or field is None:
            continue
        normalized = _normalize(field, value)
        if normalized is None:
            invalid.add(field)
        else:
            found[field].add(normalized)
    result: dict[str, dict[str, Any]] = {}
    for field in found.keys() | invalid:
        candidates = found[field]
        if len(candidates) == 1 and field not in invalid:
            result[field] = {"state": "candidate", "value": next(iter(candidates))}
        else:
            result[field] = {"state": "review", "reason": "conflicting_or_invalid_label"}
    if "cadastral_number" in result and len(set(re.findall(
            r"(?<![\d:])\d{2}:\d{2}:\d{6,7}:\d{1,10}(?![\d:])", text))) != 1:
        result["cadastral_number"] = {"state": "review", "reason": "multiple_object_numbers"}
    clocks = [result.get(k, {}).get("value") for k in
              ("application_start_at", "application_deadline", "auction_at")]
    observed = [clock for clock in clocks if clock is not None]
    if observed != sorted(observed):
        for field in ("application_start_at", "application_deadline", "auction_at"):
            if field in result:
                result[field] = {"state": "review", "reason": "date_order_conflict"}
    if result.get("auction_type", {}).get("value") in {"public_offer", "sealed_bids", "no_price"} and "auction_at" in result:
        result["auction_at"] = {"state": "review", "reason": "form_clock_conflict"}
    return result


def inspect_version(session: Session, *, version_id: int, source_id: int,
                    source_system: str, external_id: str, content: bytes) -> dict[str, Any]:
    """Exact current-version binding, immutable bytes, bounded offline interpreter."""
    source = session.get(SourceLot, source_id)
    version = session.get(LotDocumentVersion, version_id)
    document = session.get(LotDocument, version.document_id) if version else None
    if (source is None or version is None or document is None
            or document.source_lot_id != source_id
            or source.source_system != source_system or source.external_id != external_id
            or not source.is_active or source.is_archived
            or any(x in source_system.casefold() for x in ("tbankrot", "fedresurs", "efrsb"))):
        return {"state": "review", "reason": "source_version_identity"}
    newest = session.scalar(select(LotDocumentVersion.id)
                            .where(LotDocumentVersion.document_id == document.id)
                            .order_by(LotDocumentVersion.fetched_at.desc(), LotDocumentVersion.id.desc()).limit(1))
    if newest != version_id:
        return {"state": "review", "reason": "superseded_version"}
    if (not 0 < len(content) <= MAX_BYTES or version.size_bytes != len(content)
            or hashlib.sha256(content).hexdigest() != version.sha256):
        return {"state": "review", "reason": "content_integrity"}
    meta = version.metadata_json if isinstance(version.metadata_json, dict) else {}
    raw = source.raw_data if isinstance(source.raw_data, dict) else {}
    lot_number = raw.get("lotNumber") or raw.get("lot_number")
    if (meta.get("scope") != "lot" or meta.get("source_external_id") != external_id
            or meta.get("native_lot_number") != str(lot_number)
            or document.document_kind not in {"notice", "auction_notice"}):
        return {"state": "review", "reason": "native_attachment_scope"}
    try:
        decoded = decode_document(content, version.mime_type)
    except Rejected as exc:
        return {"state": "review", "reason": str(exc)}
    if decoded.review:
        return {"state": "review", "reason": decoded.review, "format": decoded.mode}
    normalized_lines = [(locator, line) for locator, line in decoded.lines]
    fields = interpret_fields("\n".join(line for _, line in normalized_lines), lot_number=str(lot_number))
    locations: dict[str, list[str]] = defaultdict(list)
    seen_header = False
    for locator, line in normalized_lines:
        if _HEADER.fullmatch(line):
            seen_header = True
            continue
        if not seen_header:
            continue
        label, sep, _ = line.strip().partition(":")
        field = _LABELS.get(" ".join(label.casefold().replace("ё", "е").split()))
        if sep and field in fields:
            locations[field].append(locator)
    for field, finding in fields.items():
        if finding["state"] != "candidate":
            continue
        existing = getattr(source, field, None)
        if existing is not None:
            if field == "start_price":
                equivalent = Decimal(str(existing)) == Decimal(finding["value"])
            elif field.endswith("_at") or field == "application_deadline":
                # DB timestamps are UTC-naive; compare without guessing document zone.
                value = existing.replace(tzinfo=timezone.utc) if existing.tzinfo is None else existing
                equivalent = value == datetime.fromisoformat(finding["value"])
            else:
                equivalent = str(existing).strip() == finding["value"]
            finding["state"] = "corroborated" if equivalent else "review"
            if not equivalent:
                finding["reason"] = "stored_value_conflict"
                finding.pop("value")
    # Never publish raw text, actual addresses or source document URLs. Candidate
    # values are internal and require independent review before any DB write.
    return {"state": "candidate_review" if fields else "review", "version_id": version_id,
            "sha256": version.sha256, "format": decoded.mode, "fields": fields, "field_locations": dict(locations)}
