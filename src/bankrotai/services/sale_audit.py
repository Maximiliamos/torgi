"""Reconciliation by exact publication, using one snapshot and no production writes."""
from __future__ import annotations

from collections import Counter

from sqlalchemy import select

from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncSourceRun, SaleObjectWork, SalePage, SourceLot, ProcessedLot
from bankrotai.services.map_lifecycle import active_map_condition
from bankrotai.services.map_property_eligibility import map_property_eligible
from bankrotai.services.scheduled_ingestion_modes import SCHEDULED_SOURCE_IDS
from bankrotai.services.sale_evidence import digest, facts_for, resolution_inputs


def active_sales(session, source=None):
    query = (select(ProcessedLot, SourceLot, SaleObjectWork)
        .outerjoin(SourceLot, (SourceLot.source_system == ProcessedLot.source_system) &
                   (SourceLot.external_id == ProcessedLot.external_id))
        .outerjoin(SaleObjectWork, (SaleObjectWork.source == ProcessedLot.source_system) &
                   (SaleObjectWork.external_id == ProcessedLot.external_id))
        .where(ProcessedLot.duplicate_of_id.is_(None), active_map_condition()))
    if source:
        query = query.where(ProcessedLot.source_system == source)
    for lot, card, work in session.execute(query.execution_options(yield_per=250)):
        raw = (card.raw_data if card else {}) or {}
        if not map_property_eligible(dict(
            identity_source_system=lot.source_system, identity_external_id=lot.external_id,
            category=lot.category, title=lot.title, description=lot.description,
            address=lot.address, auction_type=card.auction_type if card else None,
            source_transaction=raw.get("typeTransaction"),
            official_transaction=(raw.get("raw") or {}).get("typeTransaction")
            if isinstance(raw.get("raw"), dict) else None,
            source_sale_eligible=raw.get("source_sale_eligibility"))):
            continue
        yield lot, card, work


def compare_reference(pages, reference):
    """A reference is the independent target ID set for this exact run, after exclusions."""
    expected = set(reference)
    observed = set()
    issues: Counter[str] = Counter()
    previous = None
    cursors = set()
    for index, evidence in enumerate(pages):
        if evidence["cursor"] != previous:
            issues["cursor_gap"] += 1
        if index and previous is None:
            issues["after_end"] += 1
        if evidence["cursor"] in cursors:
            issues["cursor_cycle"] += 1
        cursors.add(evidence["cursor"])
        previous = evidence["next"]
        if evidence.get("pagination") in (None, "unknown"):
            issues["unknown"] += 1
        if evidence.get("quarantine"):
            issues["quarantine"] += 1
        for row in evidence["rows"]:
            if row["outcome"] == "accepted":
                observed.add(row["id"])
            if row["outcome"] in {"review", "retry_detail", "quarantine"}:
                issues[row["outcome"]] += 1
        observed.update(evidence.get("reused", []))
    if not pages or previous is not None or pages[-1].get("pagination") not in {"terminal", "end"}:
        issues["end_missing"] += 1
    if len(reference) != len(expected):
        issues["duplicate_reference"] += 1
    return {"expected": len(expected), "observed": len(observed),
            "missing": sorted(expected - observed), "extra": sorted(observed - expected),
            "issues": dict(issues), "verified": bool(expected and observed == expected and not issues)}


def recent_cycles(runs):
    """Newest first. Never bridge a missing checkpoint or skip a failed full run."""
    chain: list[LotSyncSourceRun] = []
    count = 0
    for run in runs:
        if chain and chain[-1].checkpoint_json.get("resumed_from_run_id") != run.sync_run_id:
            yield list(reversed(chain))
            count += 1
            if count == 3:
                return
            chain = []
        chain.append(run)
    if chain:
        yield list(reversed(chain))


def validate_chain(chain, batches):
    if not chain or len(chain) != len(batches) or chain[0].checkpoint_json.get("resumed_from_run_id"):
        return False
    signature = chain[0].checkpoint_json.get("filter_signature")
    for i, (run, pages) in enumerate(zip(chain, batches, strict=True)):
        cp = run.checkpoint_json
        if (not pages or not signature or signature != cp.get("filter_signature")
                or any(p.get("filter") != signature for p in pages)
                or run.items_failed or cp.get("review_pending") or cp.get("quarantined_records")):
            return False
        if i + 1 < len(chain):
            cursor = cp.get("resume_cursor")
            if (run.status not in {"partial", "failed"} or not cursor
                    or chain[i + 1].checkpoint_json.get("resumed_from_run_id") != run.sync_run_id
                    or not isinstance(cp.get("connector_checkpoint"), dict)
                    or pages[-1].get("checkpoint_sha256") != digest(cp["connector_checkpoint"])
                    or pages[-1].get("next") != cursor or not batches[i + 1]
                    or batches[i + 1][0]["cursor"] != cursor):
                return False
    return bool(chain[-1].status == "success" and chain[-1].checkpoint_json.get("catalogue_end_reached"))


def read_journal(session, source, run_id):
    query = select(SalePage.evidence).where(SalePage.source == source,
        SalePage.run_id == run_id).order_by(SalePage.ordinal).execution_options(yield_per=20)
    for page in session.scalars(query):
        # Retain the comparison keys only. Attachments and card facts can be large.
        yield {key: page.get(key) for key in ("cursor", "next", "pagination", "quarantine",
            "rows", "filter", "checkpoint_sha256")} | {"reused": page.get("reused", [])}


def survey(session, references=None):
    from bankrotai.services.map_auction_dates import needs_date_refresh
    from bankrotai.services.geo_backfill import is_geocoding_paused
    counters: dict[str, Counter[str]] = {key: Counter() for key in connector_registry.source_ids()}
    for lot, card, work in active_sales(session):
        stat = counters.setdefault(lot.source_system, Counter())
        stat["sales"] += 1
        stat["coordinates"] += int(lot.current_geo_lat is not None and lot.current_geo_lon is not None)
        stat["missing_address"] += int(not (lot.address or "").strip())
        stat["missing_cadastre"] += int(not (lot.cadastral_number or lot.cadastral_numbers))
        stat["bad_link"] += int(card is None or card.processed_lot_id != lot.id)
        stat["date_refresh"] += int(card is None or needs_date_refresh(card))
        for name in ("application_start_at", "application_deadline", "auction_at"):
            stat["missing_" + name] += int(not getattr(card, name, None))
        if work is None:
            stat["without_object_inventory"] += 1
            continue
        stat["work_" + work.state] += 1
        stat["objects"] += len(resolution_inputs(work.facts, work.resolution)["objects"])
        resolved = work.resolution.get("objects", [])
        stat["matched_numbers"] += sum(item["state"] == "matched_number" for item in resolved)
        for item in resolved:
            stat["object_" + item["state"]] += 1
        for failure in work.resolution.get("failures", []):
            stat["exhausted_" + failure["stage"]] += 1
    report = {}
    for source, stat in sorted(counters.items()):
        runs = session.scalars(select(LotSyncSourceRun).where(
            LotSyncSourceRun.source_system == source,
            LotSyncSourceRun.checkpoint_json["full_walk_requested"].as_boolean().is_(True))
            .order_by(LotSyncSourceRun.id.desc()).execution_options(yield_per=5))
        cycles = []
        for chain in recent_cycles(runs):
            run = chain[-1]
            batches = [list(read_journal(session, source, part.sync_run_id)) for part in chain]
            pages = [p for batch in batches for p in batch]
            ref = (references or {}).get(source, {}).get(run.sync_run_id)
            if ref is not None and (not isinstance(ref, list) or not all(isinstance(v, str) and v for v in ref)):
                raise ValueError("Invalid reference list")
            checkpoint = run.checkpoint_json or {}
            cycles.append({"run": run.sync_run_id, "status": run.status,
                "finished": run.finished_at, "pages": run.pages_scanned, "journal_batches": len(pages),
                "parts": [part.sync_run_id for part in chain],
                "walk": validate_chain(chain, batches) and not compare_reference(pages, [])["issues"],
                "review": checkpoint.get("review_pending"), "quarantine": checkpoint.get("quarantined_records"),
                "comparison": compare_reference(pages, ref) if ref is not None else None})
        report[source] = {"scheduled": source in SCHEDULED_SOURCE_IDS, "counters": dict(stat),
            "coordinate_percent": 100 * stat["coordinates"] / stat["sales"] if stat["sales"] else None,
            "cycles": cycles, "three_verified": len(cycles) == 3 and all(
                c["status"] == "success" and c["walk"] and (c["comparison"] or {}).get("verified") for c in cycles)}
    return {"geo_paused": is_geocoding_paused(session), "sources": report}


def historical_candidates(session, source):
    for lot, card, work in active_sales(session, source):
        if not card or card.processed_lot_id != lot.id:
            yield {"id": lot.external_id, "reason": "unverified_source_link", "processed_id": lot.id}
        elif work and (work.resolution.get("changes") or work.state in {"retry", "review"}
                       or work.resolution.get("failures")):
            outcome = work.resolution
            yield {"id": lot.external_id, "version": work.version, "state": work.state,
                   "reason": "review_detail" if outcome.get("changes") else "review_resolution",
                   "changes": outcome.get("changes", []), "failures": outcome.get("failures", []),
                   "last_error": outcome.get("last_error"), "blocked": outcome.get("blocked"),
                   "documents": outcome.get("pages", []),
                   "objects": [{k: obj[k] for k in ("state", "reason", "provider", "cadastre") if k in obj}
                               for obj in outcome.get("objects", [])]}
        elif not work:
            yield {"id": lot.external_id, "reason": "missing_inventory", "source_id": card.id}


def seed_history(session, source, limit):
    """Populate only the shadow queue, leaving the original card untouched."""
    from bankrotai.services.source_lot_exclusions import excluded_ids
    from bankrotai.services.real_estate_filter import is_sale_real_estate_lot
    if not 1 <= limit <= 500:
        raise ValueError("limit must be 1..500")
    count = 0
    for lot, card, work in active_sales(session, source):
        if work or not card or card.processed_lot_id != lot.id or not card.is_active or lot.current_geo_source == "manual":
            continue
        if not card.title or not is_sale_real_estate_lot(card) or excluded_ids(session, source, [card.external_id]):
            continue
        facts = facts_for(card, historical_numbers=lot.cadastral_numbers)
        session.add(SaleObjectWork(source=source, external_id=card.external_id, state="pending",
                                   version=digest(facts), facts=facts))
        count += 1
        if count >= limit:
            break
    return count


def snapshot_pairs(session, source):
    for lot, card, work in active_sales(session, source):
        objects = resolution_inputs(work.facts, work.resolution)["objects"] if work else [{"cadastre": lot.cadastral_number}]
        results = work.resolution.get("objects", []) if work else []
        # Keep the original point visible even when it cannot be assigned to
        # one of several newly recovered assets. Never clone it onto siblings.
        has_old = lot.current_geo_lat is not None and lot.current_geo_lon is not None
        old_key = lot.cadastral_number
        if not old_key and len(objects) == 1:
            old_key = objects[0].get("cadastre") or "address"
        if has_old and not any((obj.get("cadastre") or "address") == old_key for obj in objects):
            unbound = {"source_system": source, "external_id": lot.external_id,
                       "object_id": "unassigned_baseline", "input_hash": None, "identity_hash": None}
            yield dict(unbound, lat=lot.current_geo_lat, lon=lot.current_geo_lon, evidence="ambiguous"), unbound
        for index, asset in enumerate(objects):
            identity = asset.get("cadastre") or "address"
            base = {"source_system": source, "external_id": lot.external_id, "object_id": identity,
                    "input_hash": work.version if work else None, "identity_hash": None}
            old = dict(base)
            if has_old and identity == old_key:
                old.update(lat=lot.current_geo_lat, lon=lot.current_geo_lon, evidence="ambiguous")
            new = dict(base)
            if work:
                new["input_hash"] = digest(resolution_inputs(work.facts, work.resolution))
            if index < len(results) and results[index].get("point"):
                lat, lon = results[index]["point"]
                new.update(lat=lat, lon=lon, evidence="ambiguous")
            yield old, new
