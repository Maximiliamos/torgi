"""Bounded, resumable shadow jobs. Never change a production coordinate or active tile."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import hashlib
from pathlib import Path
import re
import tempfile
from typing import Any

from sqlalchemy import select, update

from bankrotai.db import AppSetting, ProcessedLot, SaleObjectWork, SourceLot, utc_now
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.geo import resolve_lot_geo, validate_geocoding_result
from bankrotai.services.geo_feature_precision import address_precision_rejection, property_street
from bankrotai.services.geo_geometry import centroid_from_geometry
from bankrotai.services.lot_location_documents import _tool, read_attachment, attachment_bytes, lot_section, asset_address, BAD
from bankrotai.services.source_resilience import classify_source_error
from bankrotai.services.sale_evidence import facts_for, digest, resolution_inputs
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
from bankrotai.services.map_auction_dates import fetch_dates, source_access_error
from bankrotai.services.geo_backfill import is_geocoding_paused
from bankrotai.services.map_lifecycle import active_map_condition


def inspect_page(blob, page):
    """Read one PDF page at a time. Reuse the sandbox limits for every command."""
    if not blob.startswith(b"%PDF"):
        text, method = read_attachment(blob)
        return text, method, 1
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "input").write_bytes(blob)
        count = re.search(r"(?m)^Pages:\s+(\d+)", _tool(["pdfinfo", "input"], directory))
        if not count or not 1 <= page <= int(count[1]):
            raise ValueError("unverified_page_count")
        bounds = ["-f", str(page), "-l", str(page)]
        text = _tool(["pdftotext", *bounds, "-layout", "input", "-"], directory)
        if len(re.findall("[А-Яа-я]", text)) > 60:
            return text, "pdf", int(count[1])
        _tool(["pdftoppm", *bounds, "-singlefile", "-scale-to", "2200", "-png", "input", "page"], directory)
        return _tool(["tesseract", "page.png", "stdout", "-l", "rus"], directory), "ocr", int(count[1])


def document_step(facts, result, fetch=attachment_bytes):
    cursor = result.setdefault("cursor", {"file": 0, "page": 1})
    index, page = cursor["file"], cursor["page"]
    docs = facts["documents"]
    if index >= len(docs):
        return False
    doc = docs[index]
    blob = fetch(doc)
    if not blob:
        raise ValueError("attachment_not_read")
    sha = hashlib.sha256(blob).hexdigest()
    if cursor.get("sha") not in (None, sha):
        raise ValueError("document_changed")
    text, method, total = inspect_page(blob, page)
    if not method or not text.strip() or len(text.encode()) >= 500000:
        raise ValueError("incomplete_document")
    section = lot_section(text, doc["lot"], doc["scope"] == "noticeAttachments" or total > 1)
    scoped = "\n".join(line for line in section.splitlines() if not BAD.search(line))
    result.setdefault("pages", []).append({
        "file": doc["fileId"], "sha": sha, "page": page, "total": total, "method": method,
        "state": "review" if scoped else "unattributed", "address": asset_address(scoped),
        "numbers": extract_cadastral_numbers(scoped),
        "dates": list(dict.fromkeys(re.findall(r"\b\d\d\.\d\d\.\d{4}(?:\s+\d\d:\d\d)?", scoped))),
    })
    result["cursor"] = ({"file": index, "page": page + 1, "sha": sha}
                        if page < total else {"file": index + 1, "page": 1})
    return result["cursor"]["file"] < len(docs)


def locate(asset, facts, resolver=resolve_lot_geo):
    cad, address = asset["cadastre"], asset["address"]
    if not cad and not address:
        return {"state": "missing_input"}
    inputs = dict(cadastral_number=cad, address=address, region_name=facts.get("region"),
                  region_code=facts.get("region_code"))
    answer = resolver(**inputs, bulk=True)
    if answer and answer.status == "GEOCODING_DEGRADED":
        raise ConnectionError("geocoding_degraded")
    if answer and answer.error and any(a.get("operational") for a in answer.attempts):
        raise ConnectionError("geocoding_degraded")
    if not answer or answer.error:
        return {"state": "no_match"}
    ok, reason = validate_geocoding_result(answer, **inputs)
    if not ok or answer.source == "photon_locality":
        return {"state": "conflict", "reason": reason if not ok else "locality"}
    if cad and cad != answer.cadastral_number:
        return {"state": "conflict", "reason": "unconfirmed_cadastre"}
    point = answer.lat, answer.lon
    geometry = answer.geometry_json or {}
    if geometry.get("type") in {"Polygon", "MultiPolygon"}:
        point = centroid_from_geometry(geometry)
        if point[0] is None or point[1] is None or not (-90 <= point[0] <= 90 and -180 <= point[1] <= 180):
            return {"state": "conflict", "reason": "invalid_geometry"}
    if not cad and (not property_street(address) or address_precision_rejection(address, answer.address)):
        return {"state": "conflict", "reason": "address_not_proven"}
    return {"state": "matched_number" if cad else "matched_building", "provider": answer.source,
            "point": list(point), "cadastre": cad, "observed_at": utc_now().isoformat(),
            "geometry": geometry, "confidence": answer.confidence}


def proposed_changes(old, new):
    for name in ("address", "objects", *old["events"]):
        before, after = (old.get(name), new.get(name)) if name in {"address", "objects"} else (
            old["events"].get(name), new["events"].get(name))
        if after and after != before and (name != "objects" or any(v["cadastre"] for v in after)):
            present = any(v["cadastre"] for v in before) if name == "objects" else bool(before)
            yield {"field": name, "before": before, "after": after, "reason": "conflict" if present else "missing",
                   "source_url": new["url"], "evidence_sha256": digest(new)}


def eligible_query():
    return (select(SaleObjectWork, SourceLot, ProcessedLot)
            .join(SourceLot, (SourceLot.source_system == SaleObjectWork.source) &
                  (SourceLot.external_id == SaleObjectWork.external_id))
            .join(ProcessedLot, (SourceLot.processed_lot_id == ProcessedLot.id) &
                  (ProcessedLot.external_id == SourceLot.external_id) &
                  (ProcessedLot.source_system == SourceLot.source_system))
            .where(SourceLot.is_active.is_(True), ProcessedLot.duplicate_of_id.is_(None),
                   active_map_condition(), SaleObjectWork.state.in_(("pending", "retry", "continue")),
                   SaleObjectWork.updated_at <= utc_now()))


def next_step(facts, outcome):
    if facts["unresolved"] and "changes" not in outcome:
        return "detail"
    if facts["documents"] and not outcome.get("documents_done"):
        return "document"
    return "object"


def finish_objects(facts, outcome):
    assets = outcome["objects"]
    if len(assets) < len(facts["objects"]):
        return "continue"
    if (all(a["state"] == "matched_number" for a in assets)
            and not any(outcome.get(k) for k in ("changes", "pages", "failures"))):
        return "matched"
    return "review"


def failed_step(stage, facts, outcome, exc):
    """Exhaust retries for this step only. Preserve the index of each object."""
    outcome["last_error"] = type(exc).__name__
    outcome["attempts"] = outcome.get("attempts", 0) + 1
    if outcome["attempts"] < 3:
        return "retry"
    failure = {"stage": stage, "error": outcome["last_error"], "attempts": outcome["attempts"]}
    outcome.setdefault("failures", []).append(failure)
    if stage == "detail":
        # An identity error may mean that the original card no longer applies.
        if not isinstance(exc, (TimeoutError, ConnectionError)) and not classify_source_error(exc).retryable:
            return "review"
        outcome["changes"] = []
    elif stage == "document":
        cursor = outcome.setdefault("cursor", {"file": 0, "page": 1})
        failure.update(file=cursor["file"], page=cursor["page"])
        index = cursor["file"] + 1
        outcome["cursor"] = {"file": index, "page": 1}
        outcome["documents_done"] = index >= len(facts["documents"])
    else:
        assets = outcome.setdefault("objects", [])
        failure["object"] = len(assets)
        assets.append({"state": "unavailable", "reason": outcome["last_error"]})
        return finish_objects(facts, outcome)
    return "continue"


async def advance(connector, card, facts, outcome):
    stage = next_step(facts, outcome)
    state = "continue"
    try:
        if stage == "detail":
            fresh = await fetch_dates(connector, card)
            if not is_sale_real_estate_lot(fresh):
                state = "review"
                outcome["blocked"] = "fresh_eligibility_unconfirmed"
            else:
                exact = facts_for(fresh)
                outcome["changes"] = list(proposed_changes(facts, exact))
                outcome["fresh"] = exact
        elif stage == "document":
            outcome["documents_done"] = not await asyncio.to_thread(document_step, facts, outcome)
        else:
            assets = outcome.setdefault("objects", [])
            asset = facts["objects"][len(assets)]
            assets.append(await asyncio.to_thread(locate, asset, facts))
            state = finish_objects(facts, outcome)
    except Exception as exc:
        state = failed_step(stage, facts, outcome, exc)
    if state != "retry":
        outcome.pop("last_error", None)
        outcome.pop("attempts", None)
    return state


def paused_stage(session, stage: str) -> bool:
    """Keep deferred stages resumable. Document access requires explicit opt-in."""
    key = {"detail": "catalogue_paused", "document": "document_review_paused"}.get(stage)
    if not key:
        return False
    value = session.scalar(select(AppSetting.value).where(AppSetting.key == key))
    if stage == "document":
        return value != "false"
    return str(value).strip().casefold() in {"1", "true", "yes", "on"}


async def run_shadow(factory, source: str, limit: int):
    """At most one card, document page or object per work item per invocation."""
    from bankrotai.connectors.registry import connector_registry
    from bankrotai.services.map_property_eligibility import map_property_eligible
    from bankrotai.services.source_lot_exclusions import excluded_ids
    from copy import deepcopy
    if not 1 <= limit <= 100:
        raise ValueError("batch limit must be 1..100")
    connector = connector_registry.create(source)
    query = eligible_query().where(SaleObjectWork.source == source)
    with factory() as session:
        ids = session.scalars(query.order_by(SaleObjectWork.updated_at, SaleObjectWork.id).limit(limit)).all()
        keys = [item.id for item in ids]
    counts: dict[str, int] = {}
    for key in keys:
        with factory() as session:
            if source_access_error(session, source) or is_geocoding_paused(session):
                counts["paused"] = 1
                break
            row = session.execute(query.where(SaleObjectWork.id == key)).first()
            if not row:
                continue
            work, card, lot = row
            raw = card.raw_data or {}
            allowed = map_property_eligible(dict(identity_source_system=source, identity_external_id=card.external_id,
                title=card.title, description=card.description, category=card.category, address=card.address,
                source_sale_eligible=raw.get("source_sale_eligibility"), source_transaction=raw.get("typeTransaction"),
                official_transaction=(raw.get("raw") or {}).get("typeTransaction")
                if isinstance(raw.get("raw"), dict) else None, auction_type=card.auction_type))
            if not allowed or excluded_ids(session, source, [card.external_id]) or lot.current_geo_source == "manual":
                session.execute(update(SaleObjectWork).where(SaleObjectWork.id == key,
                    SaleObjectWork.version == work.version).values(state="excluded"))
                session.commit()
                continue
            version, stamp, facts = work.version, work.updated_at, work.facts
            outcome: dict[str, Any] = deepcopy(work.resolution)
            facts = resolution_inputs(facts, outcome)
            if paused_stage(session, next_step(facts, outcome)):
                counts["paused"] = counts.get("paused", 0) + 1
                continue
            card_stamp = card.last_seen_at
            session.expunge(card)
        state = await advance(connector, card, facts, outcome)
        with factory() as session:
            current = session.execute(eligible_query().where(SaleObjectWork.id == key)
                                      .with_for_update()).first()
            if (not current or current[0].version != version or current[0].updated_at != stamp
                    or current[1].last_seen_at != card_stamp or current[2].current_geo_source == "manual"
                    or excluded_ids(session, source, [card.external_id])):
                counts["stale"] = counts.get("stale", 0) + 1
                continue
            current[0].resolution = outcome
            current[0].state = state
            current[0].updated_at = utc_now() + (timedelta(minutes=30) if state == "retry" else timedelta())
            session.commit()
            counts[state] = counts.get(state, 0) + 1
        if state == "retry":
            break
    return counts
