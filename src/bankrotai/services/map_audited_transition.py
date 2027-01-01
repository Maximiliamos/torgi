"""One revision transition for independently certified obsolete map members."""
from datetime import datetime, timedelta, timezone
import hashlib
import json

from sqlalchemy import and_, or_, select

from bankrotai.db import AuditLog, LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.services.geo_address_candidates import is_region_only_address
from bankrotai.services.geo_feature_precision import address_precision_rejection
from bankrotai.services.map_dataset_version import dataset_pipeline_revision
from bankrotai.services.individual_lot_identity import unscoped_procedure_identity
from bankrotai.services.map_confirmed_closures import confirmed_source_closure_ids
from bankrotai.services.geographic_source_identity import geographic_source_identity_condition

GEO_POLICY_AUDITS = ("geo_projection_policy_repair", "published_geo_projection_policy_audit")


def audited_transition_ids(session, *, previous, candidate, old_points, new_ids):
    """Discount proven closures and one bounded correction of obsolete geometry/IDs.

    Missing geometry, a stale status, another revision, a changed snapshot or
    a generic archive flag never certifies a geometry/status removal. Known
    legacy procedure IDs follow an explicit individual-identity scope change. Unexplained losses
    remain subject to the original global, source and regional coverage ratios.
    """
    if (previous is None or candidate is None or previous.published_at is None
            or candidate.created_at is None):
        return set()
    quality_transition = (dataset_pipeline_revision(previous.version) == "r11"
                          and dataset_pipeline_revision(candidate.version) == "r12")
    from bankrotai.services.reported_lot_repair import _state
    from bankrotai.logic import normalize_status

    missing = set(old_points) - set(new_ids)
    events = list(session.scalars(select(AuditLog).where(
        AuditLog.entity_type == "lot",
        or_(and_(AuditLog.user_id == "operator",
                 AuditLog.action.in_((*GEO_POLICY_AUDITS, "exact_verified_source_source_repair"))),
            and_(AuditLog.user_id == "system", AuditLog.action.in_(("exact_source_closure_refresh", "bidexpert_exact_card_facts")))),
        AuditLog.created_at > previous.published_at,
        AuditLog.created_at <= candidate.created_at,
    )))
    relevant = []
    for event in events:
        text_id = str(event.entity_id or "")
        if text_id.isascii() and text_id.isdigit() and int(text_id) in missing:
            if quality_transition or event.action not in GEO_POLICY_AUDITS:
                relevant.append((int(text_id), event))
    raw_snapshot_ids = {(event.metadata_json or {}).get("snapshot_id") for _, event in relevant
                    if event.action in GEO_POLICY_AUDITS}
    snapshot_ids = {i for i in raw_snapshot_ids if isinstance(i, int) and not isinstance(i, bool)}
    snapshots = {}
    ids = sorted(snapshot_ids)
    for start in range(0, len(ids), 1000):
        snapshots.update({g.id: g for g in session.scalars(select(LotGeoSnapshot).where(
            LotGeoSnapshot.id.in_(ids[start:start+1000])))})
    accepted = confirmed_source_closure_ids(session, lot_ids=missing,
        previous_published_at=previous.published_at, candidate_created_at=candidate.created_at)
    # Review holds are reversible. Only account for exact primary identities
    # already on the previous map, with evidence at candidate creation time.
    if dataset_pipeline_revision(candidate.version) == "r21":
        from bankrotai.services.map_lifecycle import stale_publication_condition
        from datetime import timezone as tz
        stamp = candidate.created_at
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=tz.utc)
        missing_ids = sorted(missing)
        for offset in range(0, len(missing_ids), 900):
            accepted.update(session.scalars(select(ProcessedLot.id).join(SourceLot, and_(
                SourceLot.source_system == ProcessedLot.source_system,
                SourceLot.external_id == ProcessedLot.external_id,
                SourceLot.processed_lot_id == ProcessedLot.id,
            )).where(ProcessedLot.id.in_(missing_ids[offset:offset+900]),
                     stale_publication_condition(stamp), stale_publication_condition())))
    # Only the initial migration may discount pre-existing exact publications
    # excluded by the new visibility rule. This is not a closure certificate.
    if (dataset_pipeline_revision(previous.version) == "r14"
            and dataset_pipeline_revision(candidate.version) == "r15"):
        ids = sorted(missing)
        for offset in range(0, len(ids), 1000):
            accepted.update(session.scalars(select(ProcessedLot.id).join(
                SourceLot, and_(SourceLot.processed_lot_id == ProcessedLot.id,
                                SourceLot.source_system == ProcessedLot.source_system,
                                SourceLot.external_id == ProcessedLot.external_id),
            ).where(
                ProcessedLot.id.in_(ids[offset:offset+1000]),
                SourceLot.is_active.is_(False), SourceLot.last_seen_at <= previous.published_at,
                or_(and_(SourceLot.is_archived.is_(False),
                         SourceLot.archive_reason == "source_status_unverified",
                         SourceLot.source_status.in_(("unknown", "paused"))),
                    and_(SourceLot.is_archived.is_(True),
                         SourceLot.archive_reason == "missing_after_two_complete_syncs",
                         SourceLot.archived_at <= previous.published_at)),
            )))
    accepted.update(_verified_scope_exits(session, relevant))
    terminal_audits = {}
    terminal_times: dict[int, datetime] = {}
    for lot_id, event in relevant:
        data = event.metadata_json or {}
        if event.action == "bidexpert_exact_card_facts":
            continue
        if event.action in {"exact_verified_source_source_repair", "exact_source_closure_refresh"}:
            changes = data.get("changes") or {}
            status = changes.get("auction_status") or {}
            if (normalize_status(str(status.get("after") or "")) == "closed"
                    and status.get("before") != status.get("after")):
                if lot_id not in terminal_times or event.created_at > terminal_times[lot_id]:
                    terminal_audits[lot_id] = data
                    terminal_times[lot_id] = event.created_at
            continue
        snapshot_id = data.get("snapshot_id")
        if not isinstance(snapshot_id, int) or isinstance(snapshot_id, bool):
            continue
        snapshot = snapshots.get(snapshot_id)
        # A source refresh can clear a projection before the current-point audit.
        # A separate audit may certify its published historical point, bound to
        # this exact dataset and a snapshot that already existed at publication.
        if event.action == "published_geo_projection_policy_audit" and (
                data.get("dataset_id") != previous.id
                or data.get("dataset_version") != previous.version
                or snapshot is None or snapshot.observed_at > previous.published_at):
            continue
        if (data.get("source_fact_changes") != 0 or data.get("historical_snapshots_deleted") != 0
                or snapshot is None or snapshot.lot_id != lot_id
                or snapshot.geo_source not in {"photon", "nominatim"}
                or snapshot.observed_at > event.created_at
                or data.get("snapshot_state_sha256") != _state(snapshot, None)):
            continue
        point = old_points[lot_id]
        if (snapshot.centroid_lat != point.get("lat") or snapshot.centroid_lon != point.get("lon")):
            continue
        metadata = snapshot.metadata_json or {}
        if metadata.get("cadastral_number"):
            continue
        reason = ("region_only_address" if is_region_only_address(metadata.get("query"))
                  else address_precision_rejection(metadata.get("query"), metadata.get("address")))
        if reason and data.get("reason") == reason:
            accepted.add(lot_id)
    terminal_ids = sorted(terminal_audits)
    candidate_time = candidate.created_at.replace(tzinfo=timezone.utc)
    for start in range(0, len(terminal_ids), 1000):
        for record, source in session.execute(select(ProcessedLot, SourceLot).join(
            SourceLot, (SourceLot.processed_lot_id == ProcessedLot.id)
            & (SourceLot.source_system == ProcessedLot.source_system)
            & (SourceLot.external_id == ProcessedLot.external_id),
        ).where(ProcessedLot.id.in_(terminal_ids[start:start+1000]))):
            proof = (source.raw_data or {}).get("verified_source_fields", {}).get("auction_status") or {}
            audit = terminal_audits[record.id]
            try:
                checked = datetime.fromisoformat(proof["checked_at_utc"])
            except (KeyError, TypeError, ValueError):
                continue
            sha = proof.get("sha256")
            if audit.get("evidence_kind") == "parsed_exact_source_closure":
                # Bind the automatic detail certificate to the current exact
                # source proof, not just a plausible 64-character hash.
                evidence = {key: proof.get(key) for key in (
                    "source_system", "external_id", "source_url", "checked_at_utc", "value", "evidence_kind")}
                expected_sha = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
                if (sha != expected_sha or audit.get("sha256") != sha
                        or proof.get("source_system") != source.source_system
                        or proof.get("external_id") != source.external_id
                        or proof.get("source_url") not in {source.source_url, source.lot_url}
                        or proof.get("checked_at_utc") != audit.get("checked_at_utc")):
                    continue
            if checked.tzinfo is None or checked > candidate_time:
                continue
            # A stalled publication can span multiple days. Only retain an exact,
            # unchanged terminal event from this publication interval.
            if candidate_time - checked > timedelta(hours=24):
                observed = checked.astimezone(timezone.utc).replace(tzinfo=None)
                if (audit.get("evidence_kind") != "parsed_exact_source_closure"
                        or proof.get("evidence_kind") != audit["evidence_kind"]
                        or audit.get("source_lot_id") != source.id
                        or source.archive_reason != "source_status"
                        or source.archived_at != observed or record.archived_at != observed
                        or observed <= previous.published_at
                        or source.last_seen_at is None or source.last_seen_at > observed
                        or not timedelta(0) <= terminal_times[record.id] - observed <= timedelta(hours=24)):
                    continue
            if (not sha
                    or not isinstance(sha, str) or len(sha) != 64
                    or any(c not in "0123456789abcdef" for c in sha.lower())
                    or proof.get("value") != source.source_status
                    or normalize_status(source.source_status or "") != "closed"
                    or normalize_status(record.auction_status) != "closed"
                    or not record.is_archived or source.is_active or not source.is_archived
                    or audit.get("source_system") != source.source_system
                    or audit.get("external_id") != source.external_id
                    or audit["changes"]["auction_status"].get("after") != source.source_status):
                continue
            accepted.add(record.id)
    # These provider contracts require trade + lot. A procedure-only legacy
    # row remains in the database with its history; it cannot certify a public
    # individual property. This structural membership change applies once.
    remaining_ids = sorted(missing-accepted) if quality_transition else []
    for start in range(0, len(remaining_ids), 1000):
        # The same one-time scope correction covers imported TBankrot card
        # coordinates without a value/SHA bound to their exact SourceLot owner.
        # This certifies missing lineage, never a claim that the sale has ended.
        accepted.update(session.scalars(select(ProcessedLot.id).where(
            ProcessedLot.id.in_(remaining_ids[start:start+1000]),
            geographic_source_identity_condition().is_not(True),
        )))
        for lot_id, source_system, external_id in session.execute(select(
            ProcessedLot.id, ProcessedLot.source_system, ProcessedLot.external_id,
        ).where(ProcessedLot.id.in_(remaining_ids[start:start+1000]))):
            if unscoped_procedure_identity(source_system, external_id):
                accepted.add(lot_id)
    return accepted


def _verified_scope_exits(session, events):
    from bankrotai.services.sale_evidence import digest

    audits = {}
    for lot_id, event in events:
        if event.action != "bidexpert_exact_card_facts":
            continue
        data = event.metadata_json or {}
        change = (data.get("changes") or {}).get("source_sale_eligibility") or {}
        if change.get("after") is False and change.get("before") is not False:
            audits[lot_id] = data
    ids = sorted(audits)
    for start in range(0, len(ids), 1000):
        for row in session.scalars(select(SourceLot).join(ProcessedLot, and_(
            SourceLot.processed_lot_id == ProcessedLot.id,
            SourceLot.external_id == ProcessedLot.external_id,
            SourceLot.source_system == ProcessedLot.source_system,
        )).where(SourceLot.source_system == "bidexpert.ru",
                 ProcessedLot.id.in_(ids[start:start+1000]))):
            raw = row.raw_data or {}
            proof = raw.get("source_sale_eligibility_evidence") or {}
            audit = audits[row.processed_lot_id]
            url = row.source_url or row.lot_url
            expected = {"source_system": row.source_system, "external_id": row.external_id,
                        "source_url": url, "checked_at_utc": audit.get("checked_at_utc")}
            if (not url or not expected["checked_at_utc"] or not isinstance(proof, dict)
                    or raw.get("source_sale_eligibility") is not False
                    or proof.get("reason") not in {"bidexpert_exact_lease", "bidexpert_exact_share", "bidexpert_forest_use"}
                    or any(audit.get(k) != v for k, v in expected.items())):
                continue
            payload = {**expected, "reason": proof["reason"], "value": False}
            if proof.get("value") is False and proof == {**payload, "sha256": digest(payload)}:
                yield row.processed_lot_id
