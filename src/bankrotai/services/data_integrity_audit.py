"""Read-only, batched audit of GEO provenance, source links and auction invariants."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from bankrotai.db import CanonicalLot, LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.logic import normalize_status
from bankrotai.services.data_integrity_provenance import (
    _DEFAULT_BUSINESS_TIMEZONE,
    _age_bucket,
    _as_utc,
    _geo_status,
)
from bankrotai.services.report_quality_signals import bidexpert_gis_candidate, publication_review_signals
from bankrotai.services.source_verification_metadata import source_field_value_sha256


_DEFAULT_DUPLICATE_EDGE_LIMIT = 250_000


def _source_scan_columns(*, report_signals: bool) -> list[Any]:
    return [
        SourceLot.id.label("id"),
        SourceLot.canonical_lot_id.label("canonical_lot_id"),
        SourceLot.processed_lot_id.label("processed_lot_id"),
        SourceLot.source_system.label("source_system"),
        SourceLot.external_id.label("external_id"),
        SourceLot.source_status.label("source_status"),
        *([SourceLot.address.label("address"), SourceLot.cadastral_number.label("cadastral_number"),
           SourceLot.raw_data.label("raw_data"), SourceLot.auction_type.label("auction_type")]
          if report_signals else []),
        SourceLot.is_active.label("is_active"),
        SourceLot.is_archived.label("is_archived"),
        SourceLot.archived_at.label("archived_at"),
        SourceLot.created_at.label("created_at"),
        SourceLot.application_start_at.label("application_start_at"),
        SourceLot.application_deadline.label("application_deadline"),
        SourceLot.auction_at.label("auction_at"),
        SourceLot.published_at.label("published_at"),
        SourceLot.auction_timezone.label("auction_timezone"),
    ]


def _source_link_columns() -> list[Any]:
    return [
        SourceLot.id.label("id"),
        SourceLot.canonical_lot_id.label("canonical_lot_id"),
        SourceLot.processed_lot_id.label("processed_lot_id"),
        SourceLot.source_system.label("source_system"),
        SourceLot.external_id.label("external_id"),
    ]


def _source_proof_columns() -> list[Any]:
    return [
        SourceLot.id.label("id"),
        SourceLot.canonical_lot_id.label("canonical_lot_id"),
        SourceLot.processed_lot_id.label("processed_lot_id"),
        SourceLot.source_system.label("source_system"),
        SourceLot.external_id.label("external_id"),
        SourceLot.source_url.label("source_url"),
        SourceLot.lot_url.label("lot_url"),
        SourceLot.address.label("address"),
        SourceLot.cadastral_number.label("cadastral_number"),
        SourceLot.title.label("title"),
        SourceLot.description.label("description"),
        SourceLot.region_code.label("region_code"),
        SourceLot.region_name.label("region_name"),
        SourceLot.source_status.label("source_status"),
        SourceLot.raw_data.label("raw_data"),
    ]


def _group_summary(grouped: Counter[tuple[str, str, str, str]]) -> dict[str, Any]:
    by_source: dict[str, Counter[str]] = defaultdict(Counter)
    by_age: dict[str, Counter[str]] = defaultdict(Counter)
    by_status: dict[str, Counter[str]] = defaultdict(Counter)
    rows: list[dict[str, Any]] = []
    for (source, age, status, issue), count in sorted(grouped.items()):
        by_source[source][issue] += count
        by_age[age][issue] += count
        by_status[status][issue] += count
        rows.append({
            "source_system": source,
            "age_bucket": age,
            "status": status,
            "issue_type": issue,
            "count": count,
        })
    return {
        "by_source": {key: dict(value) for key, value in sorted(by_source.items())},
        "by_age_bucket": {key: dict(value) for key, value in sorted(by_age.items())},
        "by_status": {key: dict(value) for key, value in sorted(by_status.items())},
        "by_source_age_status_issue": rows,
    }


def audit_data_integrity(
    session: Session,
    *,
    now: datetime | None = None,
    sample_limit: int = 100,
    batch_size: int = 250,
    duplicate_edge_limit: int = _DEFAULT_DUPLICATE_EDGE_LIMIT,
    report_signals: bool = False,
) -> dict[str, Any]:
    """Inspect source links, GEO lineage and date/status invariants without writes.

    Rows are read in keyset-paginated batches. Only bounded samples and aggregate
    counters are retained; the full processed/source/snapshot tables are never
    materialized in Python.
    """
    if not 1 <= int(sample_limit) <= 500:
        raise ValueError("sample_limit must be between 1 and 500")
    if not 1 <= int(batch_size) <= 2000:
        raise ValueError("batch_size must be between 1 and 2000")
    if not 1 <= int(duplicate_edge_limit) <= 1_000_000:
        raise ValueError("duplicate_edge_limit must be between 1 and 1000000")
    current = now or datetime.now(timezone.utc)
    now_utc = _as_utc(current)
    assert now_utc is not None

    totals = {
        "processed_lots": int(session.scalar(select(func.count()).select_from(ProcessedLot)) or 0),
        "source_lots": int(session.scalar(select(func.count()).select_from(SourceLot)) or 0),
        "canonical_lots": int(session.scalar(select(func.count()).select_from(CanonicalLot)) or 0),
        "geo_snapshots": int(session.scalar(select(func.count()).select_from(LotGeoSnapshot)) or 0),
    }
    counts: Counter[str] = Counter()
    samples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    grouped: Counter[tuple[str, str, str, str]] = Counter()

    def add(
        issue: str,
        sample: dict[str, Any],
        *,
        source_system: Any,
        status: Any,
        observed_at: datetime | None,
    ) -> None:
        counts[issue] += 1
        if len(samples[issue]) < sample_limit:
            samples[issue].append(sample)
        source_key = str(source_system or "unknown")
        status_key = normalize_status(str(status or "")) or "unknown"
        age_key = _age_bucket(observed_at, now_utc)
        grouped[(source_key, age_key, status_key, issue)] += 1

    # Source-side scan: detect broken FKs, identity mismatches and date/status anomalies.
    last_source_id = 0
    while True:
        source_query = (
            select(
                *_source_scan_columns(report_signals=report_signals),
                ProcessedLot.id.label("target_processed_id"),
                ProcessedLot.source_system.label("target_source_system"),
                ProcessedLot.external_id.label("target_external_id"),
                ProcessedLot.auction_status.label("target_auction_status"),
                ProcessedLot.is_archived.label("target_is_archived"),
                CanonicalLot.id.label("canonical_exists_id"),
            )
            .select_from(SourceLot)
            .outerjoin(ProcessedLot, ProcessedLot.id == SourceLot.processed_lot_id)
            .outerjoin(CanonicalLot, CanonicalLot.id == SourceLot.canonical_lot_id)
            .where(SourceLot.id > last_source_id)
            .order_by(SourceLot.id)
            .limit(batch_size)
        )
        source_batch = [dict(row) for row in session.execute(source_query).mappings().all()]
        if not source_batch:
            break
        last_source_id = int(source_batch[-1]["id"])

        cross_refs = {row["id"]: target for row in source_batch
                      if (target := bidexpert_gis_candidate(row)) is not None}
        gis_projections = dict(session.execute(select(ProcessedLot.external_id, ProcessedLot.id).where(
            ProcessedLot.source_system == "torgi.gov.ru",
            ProcessedLot.external_id.in_(set(cross_refs.values())),
        )).all()) if cross_refs else {}
        for source in source_batch:
            source_status = normalize_status(str(source.get("source_status") or ""))
            target_exists = source.get("target_processed_id") is not None
            identity_matches = bool(
                target_exists
                and source.get("source_system") == source.get("target_source_system")
                and source.get("external_id") == source.get("target_external_id")
            )
            source_sample = {"source_lot_id": source["id"], "processed_lot_id": source.get("processed_lot_id")}
            created_at = source.get("created_at")
            if source.get("processed_lot_id") is None:
                add("source_without_processed", source_sample, source_system=source.get("source_system"),
                    status=source_status, observed_at=created_at)
            elif not target_exists:
                add("source_processed_missing", source_sample, source_system=source.get("source_system"),
                    status=source_status, observed_at=created_at)
            elif not identity_matches:
                add("source_identity_mismatch", source_sample, source_system=source.get("source_system"),
                    status=source_status, observed_at=created_at)
            if source.get("canonical_exists_id") is None:
                add("source_canonical_missing", source_sample, source_system=source.get("source_system"),
                    status=source_status, observed_at=created_at)
            if source_status == "closed":
                if not source.get("is_archived"):
                    add("source_closed_not_archived", source_sample, source_system=source.get("source_system"),
                        status=source_status, observed_at=created_at)
                if source.get("is_active"):
                    add("source_closed_flag_active", source_sample, source_system=source.get("source_system"),
                        status=source_status, observed_at=created_at)
            elif source_status in {"active", "scheduled"}:
                if source.get("is_archived"):
                    add("source_active_archived", source_sample, source_system=source.get("source_system"),
                        status=source_status, observed_at=created_at)
                if not source.get("is_active"):
                    add("source_active_flag_false", source_sample, source_system=source.get("source_system"),
                        status=source_status, observed_at=created_at)
            if source.get("is_archived") and source.get("archived_at") is None:
                add("source_archive_timestamp_missing", source_sample, source_system=source.get("source_system"),
                    status=source_status, observed_at=created_at)
            if not source.get("is_archived") and source.get("archived_at") is not None:
                add("source_archive_timestamp_stale", source_sample, source_system=source.get("source_system"),
                    status=source_status, observed_at=created_at)

            business_tz = str(source.get("auction_timezone") or _DEFAULT_BUSINESS_TIMEZONE)
            try:
                ZoneInfo(business_tz)
            except ZoneInfoNotFoundError:
                add("invalid_auction_timezone", {"source_lot_id": source["id"]},
                    source_system=source.get("source_system"), status=source_status, observed_at=created_at)
                business_tz = _DEFAULT_BUSINESS_TIMEZONE
            start = _as_utc(source.get("application_start_at"), naive_timezone=business_tz)
            deadline = _as_utc(source.get("application_deadline"), naive_timezone=business_tz)
            auction_at = _as_utc(source.get("auction_at"), naive_timezone=business_tz)
            published_at = _as_utc(source.get("published_at"), naive_timezone=business_tz)
            if start is not None and deadline is not None and deadline < start:
                add("application_interval_inverted", {"source_lot_id": source["id"]},
                    source_system=source.get("source_system"), status=source_status, observed_at=created_at)
            if published_at is not None and published_at > now_utc + timedelta(days=1):
                add("publication_date_in_future", {"source_lot_id": source["id"]},
                    source_system=source.get("source_system"), status=source_status, observed_at=created_at)

            # These are review candidates, not automatic invalidations: some source
            # contracts keep a lot active while the auction itself is underway.
            if source_status == "active" and deadline is not None and deadline < now_utc:
                add("active_with_expired_application_deadline_candidate", {"source_lot_id": source["id"]},
                    source_system=source.get("source_system"), status=source_status, observed_at=created_at)
            if source_status == "active" and auction_at is not None and auction_at < now_utc - timedelta(days=1):
                add("active_with_past_auction_at_candidate", {"source_lot_id": source["id"]},
                    source_system=source.get("source_system"), status=source_status, observed_at=created_at)
            if source_status == "scheduled" and auction_at is not None and auction_at < now_utc - timedelta(days=1):
                add("scheduled_with_past_auction_at_candidate", {"source_lot_id": source["id"]},
                    source_system=source.get("source_system"), status=source_status, observed_at=created_at)
            if (report_signals and identity_matches and source_status in {"active", "scheduled", "paused"}
                    and not source.get("is_archived")):
                for issue in publication_review_signals(source):
                    add(issue, source_sample, source_system=source.get("source_system"),
                        status=source_status, observed_at=created_at)
                counterpart = gis_projections.get(cross_refs.get(source["id"]))
                if counterpart is not None:
                    add("explicit_cross_source_publication_review_candidate",
                        {**source_sample, "counterpart_processed_lot_id": counterpart},
                        source_system=source.get("source_system"), status=source_status, observed_at=created_at)
            if identity_matches:
                target_status = normalize_status(str(source.get("target_auction_status") or ""))
                if (
                    source_status in {"active", "scheduled", "closed"}
                    and target_status in {"active", "scheduled", "closed"}
                    and source_status != target_status
                ):
                    add("source_processed_status_conflict", {
                        "source_lot_id": source["id"], "processed_lot_id": source["target_processed_id"],
                        "source_status": source_status, "processed_status": target_status,
                    }, source_system=source.get("source_system"), status=source_status, observed_at=created_at)

    # Processed-side scan: verify that the exact source identity is linked to this row.
    last_processed_id = 0
    while True:
        lot_query = select(
            ProcessedLot.id.label("id"),
            ProcessedLot.source_system.label("source_system"),
            ProcessedLot.external_id.label("external_id"),
            ProcessedLot.auction_status.label("auction_status"),
            ProcessedLot.is_archived.label("is_archived"),
            ProcessedLot.duplicate_of_id.label("duplicate_of_id"),
            ProcessedLot.current_geo_lat.label("current_geo_lat"),
            ProcessedLot.current_geo_lon.label("current_geo_lon"),
            ProcessedLot.current_geo_source.label("current_geo_source"),
            ProcessedLot.current_geo_confidence.label("current_geo_confidence"),
            ProcessedLot.current_geo_observed_at.label("current_geo_observed_at"),
            ProcessedLot.title.label("title"),
            ProcessedLot.description.label("description"),
            ProcessedLot.address.label("address"),
            ProcessedLot.cadastral_number.label("cadastral_number"),
            ProcessedLot.region_code.label("region_code"),
            ProcessedLot.region_name.label("region_name"),
            ProcessedLot.last_update.label("last_update"),
            ProcessedLot.archived_at.label("archived_at"),
        ).where(ProcessedLot.id > last_processed_id).order_by(ProcessedLot.id).limit(batch_size)
        lot_batch = [dict(row) for row in session.execute(lot_query).mappings().all()]
        if not lot_batch:
            break
        last_processed_id = int(lot_batch[-1]["id"])
        lot_ids = [int(row["id"]) for row in lot_batch]

        linked_rows = [
            dict(row) for row in session.execute(
                select(*_source_link_columns()).where(SourceLot.processed_lot_id.in_(lot_ids))
            ).mappings().all()
        ]
        exact_rows = [
            dict(row) for row in session.execute(
                select(*_source_link_columns())
                .join(
                    ProcessedLot,
                    and_(
                        SourceLot.source_system == ProcessedLot.source_system,
                        SourceLot.external_id == ProcessedLot.external_id,
                    ),
                )
                .where(ProcessedLot.id.in_(lot_ids))
            ).mappings().all()
        ]
        geo_exact_rows = [
            dict(row) for row in session.execute(
                select(*_source_proof_columns())
                .join(
                    ProcessedLot,
                    and_(
                        SourceLot.source_system == ProcessedLot.source_system,
                        SourceLot.external_id == ProcessedLot.external_id,
                    ),
                )
                .where(
                    ProcessedLot.id.in_(lot_ids),
                    ProcessedLot.current_geo_lat.is_not(None),
                    ProcessedLot.current_geo_lon.is_not(None),
                )
            ).mappings().all()
        ]
        linked_by_processed: dict[int, dict[str, Any]] = {
            int(row["processed_lot_id"]): row
            for row in linked_rows if row.get("processed_lot_id") is not None
        }
        exact_by_identity: dict[tuple[str, str], dict[str, Any]] = {
            (str(row["source_system"]), str(row["external_id"])): row for row in exact_rows
        }
        geo_exact_by_identity: dict[tuple[str, str], dict[str, Any]] = {
            (str(row["source_system"]), str(row["external_id"])): row for row in geo_exact_rows
        }
        canonical_ids = {
            int(row["canonical_lot_id"])
            for row in [*linked_rows, *exact_rows, *geo_exact_rows]
            if row.get("canonical_lot_id") is not None
        }
        canonical_regions: dict[int, str | None] = {}
        if canonical_ids:
            canonical_regions = {
                int(row[0]): row[1]
                for row in session.execute(
                    select(CanonicalLot.id, CanonicalLot.region_code).where(CanonicalLot.id.in_(canonical_ids))
                ).all()
            }

        # One matching snapshot per processed lot; the window keeps history bounded.
        ranked_snapshots = (
            select(
                LotGeoSnapshot.id.label("snapshot_id"),
                func.row_number().over(
                    partition_by=LotGeoSnapshot.lot_id,
                    order_by=(LotGeoSnapshot.observed_at.desc(), LotGeoSnapshot.id.desc()),
                ).label("snapshot_rank"),
            )
            .join(ProcessedLot, ProcessedLot.id == LotGeoSnapshot.lot_id)
            .where(
                ProcessedLot.id.in_(lot_ids),
                ProcessedLot.current_geo_lat.is_not(None),
                ProcessedLot.current_geo_lon.is_not(None),
                LotGeoSnapshot.centroid_lat == ProcessedLot.current_geo_lat,
                LotGeoSnapshot.centroid_lon == ProcessedLot.current_geo_lon,
                or_(
                    ProcessedLot.current_geo_observed_at.is_(None),
                    LotGeoSnapshot.observed_at == ProcessedLot.current_geo_observed_at,
                ),
            )
            .subquery()
        )
        snapshot_rows = [
            dict(row) for row in session.execute(
                select(
                    LotGeoSnapshot.id.label("id"),
                    LotGeoSnapshot.lot_id.label("lot_id"),
                    LotGeoSnapshot.geo_source.label("geo_source"),
                    LotGeoSnapshot.geo_method.label("geo_method"),
                    LotGeoSnapshot.geo_confidence.label("geo_confidence"),
                    LotGeoSnapshot.centroid_lat.label("centroid_lat"),
                    LotGeoSnapshot.centroid_lon.label("centroid_lon"),
                    LotGeoSnapshot.observed_at.label("observed_at"),
                    LotGeoSnapshot.metadata_json.label("metadata_json"),
                )
                .join(ranked_snapshots, ranked_snapshots.c.snapshot_id == LotGeoSnapshot.id)
                .where(ranked_snapshots.c.snapshot_rank == 1)
            ).mappings().all()
        ]
        snapshots_by_lot = {int(row["lot_id"]): row for row in snapshot_rows}
        any_snapshot_lot_ids = {
            int(row[0]) for row in session.execute(
                select(LotGeoSnapshot.lot_id).where(LotGeoSnapshot.lot_id.in_(lot_ids)).distinct()
            ).all()
        }

        duplicate_target_ids = {
            int(row[0]) for row in session.execute(
                select(ProcessedLot.id).where(
                    ProcessedLot.id.in_([
                        int(row["duplicate_of_id"]) for row in lot_batch
                        if row.get("duplicate_of_id") is not None
                    ])
                )
            ).all()
        } if any(row.get("duplicate_of_id") is not None for row in lot_batch) else set()

        for lot in lot_batch:
            lot_id = int(lot["id"])
            identity = (str(lot["source_system"]), str(lot["external_id"]))
            linked = linked_by_processed.get(lot_id)
            exact = exact_by_identity.get(identity)
            status = normalize_status(str(lot.get("auction_status") or ""))
            observed_at = lot.get("last_update")

            if exact is None or exact.get("processed_lot_id") != lot_id:
                add("processed_without_source", {"processed_lot_id": lot_id},
                    source_system=lot.get("source_system"), status=status, observed_at=observed_at)
                if exact is not None:
                    add("source_wrong_processed_link", {
                        "processed_lot_id": lot_id, "source_lot_id": exact["id"],
                        "linked_processed_lot_id": exact.get("processed_lot_id"),
                    }, source_system=lot.get("source_system"), status=status, observed_at=observed_at)
            if linked is None:
                add("processed_link_absent", {"processed_lot_id": lot_id},
                    source_system=lot.get("source_system"), status=status, observed_at=observed_at)
            elif (
                linked.get("source_system") != lot.get("source_system")
                or linked.get("external_id") != lot.get("external_id")
            ):
                add("processed_link_identity_mismatch", {
                    "processed_lot_id": lot_id, "source_lot_id": linked["id"],
                }, source_system=lot.get("source_system"), status=status, observed_at=observed_at)

            duplicate_target = lot.get("duplicate_of_id")
            if duplicate_target is not None and (
                int(duplicate_target) == lot_id or int(duplicate_target) not in duplicate_target_ids
            ):
                add("duplicate_target_invalid", {
                    "processed_lot_id": lot_id, "duplicate_of_id": duplicate_target,
                }, source_system=lot.get("source_system"), status=status, observed_at=observed_at)

            if status == "closed" and not lot.get("is_archived"):
                add("closed_not_archived", {"processed_lot_id": lot_id},
                    source_system=lot.get("source_system"), status=status, observed_at=observed_at)
            if status in {"active", "scheduled"} and lot.get("is_archived"):
                add("active_archived", {"processed_lot_id": lot_id},
                    source_system=lot.get("source_system"), status=status, observed_at=observed_at)
            if lot.get("is_archived") and lot.get("archived_at") is None:
                add("processed_archive_timestamp_missing", {"processed_lot_id": lot_id},
                    source_system=lot.get("source_system"), status=status, observed_at=observed_at)
            if not lot.get("is_archived") and lot.get("archived_at") is not None:
                add("processed_archive_timestamp_stale", {"processed_lot_id": lot_id},
                    source_system=lot.get("source_system"), status=status, observed_at=observed_at)

            geo_source = geo_exact_by_identity.get(identity)
            canonical_region = None
            if geo_source is not None and geo_source.get("canonical_lot_id") is not None:
                canonical_region = canonical_regions.get(int(geo_source["canonical_lot_id"]))
            snapshot = snapshots_by_lot.get(lot_id)
            geo_state, geo_reasons = _geo_status(
                lot, geo_source, snapshot, canonical_region, lot_id in any_snapshot_lot_ids,
            )
            if geo_state != "absent":
                add("geo_provenance_" + geo_state, {
                    "processed_lot_id": lot_id,
                    "source_system": lot.get("source_system"),
                    "snapshot_id": snapshot.get("id") if snapshot else None,
                    "reasons": geo_reasons,
                    "address_sha256": source_field_value_sha256(geo_source.get("address")) if geo_source and geo_source.get("address") else None,
                    "cadastral_sha256": source_field_value_sha256(geo_source.get("cadastral_number")) if geo_source and geo_source.get("cadastral_number") else None,
                }, source_system=lot.get("source_system"), status=status,
                    observed_at=snapshot.get("observed_at") if snapshot else observed_at)

    # Keep only the two integer IDs per duplicate edge in memory. Full ProcessedLot
    # rows are not loaded; the edge count is bounded to prevent runaway memory use.
    duplicate_links: dict[int, int] = {}
    last_duplicate_id = 0
    duplicate_scan_truncated = False
    while True:
        remaining = duplicate_edge_limit + 1 - len(duplicate_links)
        if remaining <= 0:
            duplicate_scan_truncated = True
            break
        edge_rows = session.execute(
            select(ProcessedLot.id, ProcessedLot.duplicate_of_id)
            .where(
                ProcessedLot.id > last_duplicate_id,
                ProcessedLot.duplicate_of_id.is_not(None),
            )
            .order_by(ProcessedLot.id)
            .limit(min(batch_size, remaining))
        ).all()
        if not edge_rows:
            break
        last_duplicate_id = int(edge_rows[-1][0])
        for row in edge_rows:
            duplicate_links[int(row[0])] = int(row[1])
        if len(duplicate_links) > duplicate_edge_limit:
            duplicate_scan_truncated = True
            break

    if duplicate_scan_truncated:
        add(
            "duplicate_cycle_scan_truncated",
            {"edge_limit": duplicate_edge_limit, "observed_edges": len(duplicate_links)},
            source_system="unknown",
            status="unknown",
            observed_at=None,
        )
    else:
        visit_state: dict[int, int] = {}
        cycle_nodes: set[int] = set()
        cycle_tails: set[int] = set()
        for start_id in duplicate_links:
            if visit_state.get(start_id, 0) == 2:
                continue
            path: list[int] = []
            path_positions: dict[int, int] = {}
            node_id = start_id
            while node_id in duplicate_links and visit_state.get(node_id, 0) == 0:
                visit_state[node_id] = 1
                path_positions[node_id] = len(path)
                path.append(node_id)
                node_id = duplicate_links[node_id]

            if node_id in path_positions:
                cycle_start = path_positions[node_id]
                cycle_nodes.update(path[cycle_start:])
                cycle_tails.update(path[:cycle_start])
            elif node_id in cycle_nodes or node_id in cycle_tails:
                cycle_tails.update(path)

            for path_id in path:
                visit_state[path_id] = 2

        for issue, ids in (
            ("duplicate_cycle", cycle_nodes),
            ("duplicate_chain_reaches_cycle", cycle_tails),
        ):
            ordered_ids = sorted(ids)
            for offset in range(0, len(ordered_ids), batch_size):
                id_batch = ordered_ids[offset:offset + batch_size]
                detail_rows = session.execute(
                    select(
                        ProcessedLot.id.label("processed_lot_id"),
                        ProcessedLot.source_system.label("source_system"),
                        ProcessedLot.auction_status.label("auction_status"),
                        ProcessedLot.last_update.label("last_update"),
                    ).where(ProcessedLot.id.in_(id_batch))
                ).mappings().all()
                for row in detail_rows:
                    add(issue, {"processed_lot_id": row["processed_lot_id"]},
                        source_system=row["source_system"], status=row["auction_status"],
                        observed_at=row["last_update"])

    return {
        "report": "data_integrity_audit",
        "version": 4,
        "user_report_signals_enabled": report_signals,
        "user_report_signal_semantics": {
            "population": "Exact-linked active, scheduled or paused nonarchived source publications only.",
            "applicable_dates": "Only known procedure types; unavailable or unproven dates are not counted as wrong.",
            "no_trusted_preview_stored": "Absence from the projection, not evidence about photos at the source.",
            "explicit_cross_source_publication_review_candidate": "Same provider lot link; review procedure clocks and asset composition before merge.",
        },
        "geo_provenance_semantics": {
            "lineage_confirmed": "Persisted v3 source/field and GEO input hashes agree; original source bytes are not independently verified.",
            "confirmed": "Reserved for independent primary-source evidence verification; not emitted by this audit.",
        },
        "generated_at_utc": now_utc.isoformat(),
        "read_only": True,
        "database_writes": 0,
        "batch_size": batch_size,
        "duplicate_edge_limit": duplicate_edge_limit,
        "totals": totals,
        "issue_counts": dict(sorted(counts.items())),
        "issues": dict(samples),
        "samples_truncated": {key: counts[key] > len(value) for key, value in samples.items()},
        "groups": _group_summary(grouped),
        "date_semantics": {
            "business_timezone": "SourceLot.auction_timezone; Europe/Moscow fallback for legacy rows",
            "active_past_deadline": "review candidate only; not an automatic invalidation",
            "active_past_auction_at": "review candidate only; source may remain active during an auction",
        },
        "repair_policy": "Автоматическое исправление, удаление и GEO backfill отключены. Для ремонта нужен отдельный dry-run с digest плана, проверенный backup и rollback.",
    }
