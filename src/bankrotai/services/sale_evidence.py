"""Persist evidence alongside the page it describes, independent of archive permission."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Any

from sqlalchemy import select, insert

from bankrotai.db import SalePage, SaleObjectWork, utc_now
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.services.ingestion_quarantine import normalized_lot_rejection_reason
from bankrotai.services.real_estate_filter import has_disallowed_real_estate_terms
from bankrotai.services.source_eligibility_evidence import exclusion_reason

EVENTS = ("published_at", "application_start_at", "application_deadline", "deposit_deadline",
          "auction_at", "public_offer_schedule", "next_price_reduction_at",
          "results_at", "cancelled_at", "suspended_at", "rescheduled_at")


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def candidate_for_detail(lot: Any) -> bool:
    return (not has_disallowed_real_estate_terms(lot.title, lot.description)
            and not exclusion_reason(lot)
            and str(lot.category or "").lower() in {"", "other", "unknown", "unclassified"}
            and lot.detail_level != "detail")


def object_addresses(description, numbers):
    """Bind addresses only inside unambiguous, separate property clauses."""
    from bankrotai.services.lot_location_documents import BAD, asset_address

    candidates: dict[str, set[str]] = {}
    for clause in re.split(r"[;\r\n]+", description or ""):
        identifiers = extract_cadastral_numbers(clause)
        if len(identifiers) != 1 or identifiers[0] not in numbers or BAD.search(clause):
            continue
        address = asset_address(clause)
        if address and not extract_cadastral_numbers(address):
            candidates.setdefault(identifiers[0], set()).add(address)
    return {key: next(iter(values)) for key, values in candidates.items() if len(values) == 1}


def resolution_inputs(facts: dict, outcome: dict) -> dict:
    """Supplement shadow inputs only with non-conflicting, identity-checked detail."""
    fresh = outcome.get("fresh") or {}
    if not fresh.get("identity_verified"):
        return facts
    old = [o["cadastre"] for o in facts["objects"] if o["cadastre"]]
    new = [o["cadastre"] for o in fresh["objects"] if o["cadastre"]]
    if old and new and set(old) != set(new):
        return facts
    if facts["address"] and fresh["address"] and facts["address"] != fresh["address"]:
        return facts
    address = facts["address"] or fresh["address"]
    objects = facts["objects"] if old else fresh["objects"]
    if len(old) > 1 and new:
        by_number = {item["cadastre"]: item["address"] for item in fresh["objects"]}
        objects = [dict(item, address=item["address"] or by_number[item["cadastre"]]) for item in objects]
    if len(objects) == 1:
        objects = [dict(objects[0], address=address)]
    return dict(facts, objects=objects, address=address,
                documents=facts["documents"] or fresh["documents"])


def facts_for(lot: Any, *, historical_numbers=None) -> dict:
    raw = lot.raw_data or {}
    values = raw.get("cadastral_numbers") or []
    if not isinstance(values, (tuple, list)):
        values = [values]
    numbers = extract_cadastral_numbers("; ".join(str(v) for v in [lot.cadastral_number, *values] if v))
    restored = []
    if isinstance(historical_numbers, list):
        # Historical projections can outlive the raw list. Require independent
        # support in the exact source card before reusing a projected number.
        from bankrotai.services.lot_location_documents import BAD, LOT
        text = lot.description or ""
        if not LOT.search(text):
            evidence = {n for part in re.split(r"[;\r\n]+", text) if not BAD.search(part)
                        for n in extract_cadastral_numbers(part)}
            for n in extract_cadastral_numbers("; ".join(map(str, historical_numbers))):
                if n in evidence and n not in numbers:
                    numbers.append(n)
                    restored.append(n)
    events = {k: getattr(lot, k, None) or raw.get(k) for k in EVENTS}
    todo = [k for k in ("application_start_at", "application_deadline", "auction_at")
            if not events[k] and not (k == "auction_at" and events["public_offer_schedule"])]
    if not numbers:
        todo.append("cadastral_numbers")
    if not lot.address:
        todo.append("address")
    if raw.get("detail_enrichment_status") == "failed":
        todo.append("detail")
    address = lot.address if len(numbers) <= 1 else None
    payload: Any = raw.get("raw") if isinstance(raw.get("raw"), dict) else raw
    documents = []
    if lot.source_system == "torgi.gov.ru":
        for group in ("lotAttachments", "noticeAttachments"):
            for doc in payload.get(group) or []:
                if isinstance(doc, dict) and re.search(r"\.(?:pdf|docx?|png|jpe?g)$", str(doc.get("fileName")), re.I):
                    documents.append({"scope": group, "lot": payload.get("lotNumber"),
                                      "fileId": doc.get("fileId"), "fileSize": doc.get("fileSize")})
    object_numbers: list[str | None] = list(numbers) or [None]
    addresses = object_addresses(lot.description, numbers) if len(numbers) > 1 else {}
    facts = {
        "parser": 2, "url": lot.lot_url or lot.source_url, "level": getattr(lot, "detail_level", "historical"),
        "events": events, "timezone": getattr(lot, "auction_timezone", None),
        "address": lot.address, "region": lot.region_name, "region_code": raw.get("region_code") or getattr(lot, "region_code", None),
        "objects": [{"cadastre": c, "address": addresses.get(c, address)} for c in object_numbers],
        "unresolved": todo, "documents": documents,
        "identity_verified": bool(raw.get("detail_identity_verified")),
    }
    if restored:
        facts["restored_from_description"] = restored
    return json.loads(json.dumps(facts, default=str))


@dataclass
class Walk:
    source: str
    cursors: set[str] = field(default_factory=set)
    signatures: set[tuple[str, str]] = field(default_factory=set)
    seen: set[tuple[str, str]] = field(default_factory=set)

    def page(self, cursor: str | None, page: Any) -> dict:
        meta = page.metadata
        nxt = page.next_cursor
        if cursor is not None:
            self.cursors.add(cursor)
        if nxt is not None and (not str(nxt).strip() or nxt in self.cursors):
            raise RuntimeError(f"{self.source}: catalogue cursor cycle")
        scope = str(meta.get("region_id") or meta.get("requested_category_group")
                    or meta.get("current_category") or self.source)
        if self.source == "torgi-russia.ru" and meta.get("region_walk_retry") is True:
            scope += ":retry"
        rows = []
        for index, lot in enumerate(page.items):
            reason = normalized_lot_rejection_reason(lot, expected_source=self.source)
            rows.append({"id": getattr(lot, "external_id", None) or None, "position": index,
                         "error": reason})
        ids = [str(row["id"]) for row in rows if row["id"]]
        raw = list(meta.get("raw_ids") or [])
        if self.source == "torgi-russia.ru" and meta.get("catalogue_ids"):
            raw = ["torgi-russia:" + str(v) for v in meta["catalogue_ids"]]
        signature = digest(sorted(set(raw or ids)))
        # Cross-category repeats are expected. Never compare different scopes.
        if ((meta.get("body_sha256") or (meta.get("page") and self.source not in {
            "torgi.gov.ru", "torgi-russia.ru", "lot-online.ru", "bidexpert.ru", "fedresurs.ru"
        })) and ids):
            if (scope, signature) in self.signatures:
                raise RuntimeError(f"{self.source}: repeated catalogue identities")
            self.signatures.add((scope, signature))
            for key in set(ids):
                if (scope, key) in self.seen:
                    meta["catalogue_pagination"] = "unknown"
                self.seen.add((scope, key))
        pagination = meta.get("catalogue_pagination")
        if pagination in {"more", "next"} and nxt is None:
            pagination = "unknown"
        if pagination is None:
            if nxt is not None:
                pagination = "more"
            elif (meta.get("terminal_verified") is True or meta.get("terminal_page_proven") is True
                  or meta.get("complete_selected_filter_inventory") is True
                  or (self.source == "torgi-russia.ru" and meta.get("has_more") is False
                      and meta.get("region_index", -2) == meta.get("regions_total", 0) - 1)
                  or (self.source == "fedresurs.ru" and meta.get("regions_total")
                      and meta.get("regions_total") == meta.get("regions_completed"))):
                pagination = "terminal"
            else:
                pagination = "unknown"
        return {"scope": scope, "cursor": cursor, "next": nxt, "rows": rows,
                "raw_ids": raw, "signature": signature, "body_sha256": meta.get("body_sha256"),
                "subpages": meta.get("page_manifest", []), "page": meta.get("page"),
                "total": meta.get("total_items", meta.get("total")),
                "pagination": pagination,
                "reused": meta.get("reused_existing_ids", []),
                "rejected": meta.get("rejection_codes", {}),
                "quarantine": meta.get("quarantine_reasons", {})}


def record_page(session, run_id, result, accepted, excluded, candidates, previous_ids):
    evidence = result.page_evidence
    if not evidence:
        return
    accepted_ids = {lot.external_id for lot in accepted}
    candidates_by_id = {lot.external_id: lot for lot in candidates}
    seen = set()
    for row in evidence["rows"]:
        key = row["id"]
        lot = candidates_by_id.get(key)
        if row["error"]:
            state = "quarantine"
        elif key in excluded:
            state = "user_excluded"
        elif key in seen or key in previous_ids:
            state = "duplicate"
        elif lot and (lot.raw_data or {}).get("detail_enrichment_status") == "failed":
            state = "retry_detail"
        elif key in accepted_ids:
            state = "accepted"
        elif lot and has_disallowed_real_estate_terms(lot.title, lot.description):
            state = "excluded_share_or_heritage"
        else:
            state = (exclusion_reason(lot) if lot else None) or "review"
        row["outcome"] = state
        seen.add(key)
    evidence["counts"] = dict(Counter(row["outcome"] for row in evidence["rows"]))
    evidence["filter"] = result.filter_signature
    evidence["checkpoint_sha256"] = digest(result.connector_checkpoint)
    # The resume manifest can contain every procedure in the country. Do not copy
    # that growing structure to each page. The full manifest lives on the run.
    evidence["resume_cursor"] = result.resume_cursor
    evidence["facts"] = facts = {lot.external_id: facts_for(lot) for lot in accepted}
    result.review_pending += sum(evidence["counts"].get(k, 0) for k in ("retry_detail", "review", "quarantine"))
    session.add(SalePage(run_id=run_id, source=result.source_system,
                         ordinal=result.pages_scanned, evidence=evidence))
    if not facts:
        return
    existing = {w.external_id: w for w in session.scalars(select(SaleObjectWork).where(
        SaleObjectWork.source == result.source_system, SaleObjectWork.external_id.in_(facts)
    ).with_for_update())}
    additions = []
    for key, payload in facts.items():
        work = existing.get(key)
        version = digest(payload)
        if work is None:
            additions.append(dict(source=result.source_system, external_id=key,
                                  version=version, state="pending", facts=payload, resolution={}))
            continue
        elif work.version == version:
            continue
        work.version = version
        work.facts = payload
        work.updated_at = utc_now()
        work.state = "pending"
        work.resolution = {}
    if additions:
        session.execute(insert(SaleObjectWork), additions)
