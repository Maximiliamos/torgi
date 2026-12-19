"""Read-only inventory of active primary publications, not just mapped lots."""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

from sqlalchemy import select, text

from bankrotai.connectors.registry import connector_registry
from bankrotai.db import ProcessedLot, SessionLocal, SourceLot
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.individual_lot_identity import unscoped_procedure_identity
from bankrotai.services.ingestion import ACTIVE_STATUSES
from bankrotai.services.linked_timing import evidence as linked_evidence
from bankrotai.services.map_auction_dates import RECEIPT, VERSION, catalogue_on_hold, source_access_error
from bankrotai.services.map_lifecycle import terminal_status_condition
from bankrotai.services.mets_identity_aliases import mets_native_identity
from bankrotai.services.source_auction_facts import AUCTION_DATE_FIELDS, auction_timing_kind, source_auction_date
from bankrotai.services.source_resilience import source_resilience_status
from bankrotai.services.torgi_gov_normalization import GIS_NO_AUCTION_KINDS, gis_timing_receipt

EXCLUDED = frozenset({"tbankrot", "tbankrot.ru"})
NON_CLOCK = frozenset({"notice", "minimum_price", "public_offer", "sealed_bids"})
ERRORS = frozenset({"parser_error", "schema_mismatch", "detail_empty", "source_access_error", "publication_unavailable"})
RESPONSE_REASONS = (
    "not_applicable", "schema_mismatch", "parser_error", "detail_empty", "source_access_error", "publication_unavailable",
    "observed_empty", "observed_partial", "unscoped_identity", "no_exact_source",
    "source_blocked", "no_exact_receipt", "hidden_legacy_value",
)
MAX_SAMPLE = 3


def _receipt(row, raw, now):
    item = raw.get(RECEIPT)
    if (not isinstance(item, dict) or type(item.get("version")) is not int or item.get("version") != VERSION
            or item.get("source_system") != row.source_system or item.get("external_id") != row.external_id):
        return {}
    timestamp = parse_timestamp(item.get("checked_at_utc"))
    return item if timestamp is not None and timestamp <= now else {}


def _auction_not_applicable(row, raw, receipt):
    # A row's title, inferred form, date-only text, or empty observation alone
    # is not proof that an auction clock does not apply.
    gis = gis_timing_receipt(row.source_system, row.external_id, raw)
    if gis.get("kind") in GIS_NO_AUCTION_KINDS and "auction_at" not in gis.get("conflicts", ()):
        return True
    if linked_evidence(row).get("kind") in NON_CLOCK:
        return True
    if (raw.get("auction_at_applicable") is False
            and raw.get("detail_identity_verified") is True
            and raw.get("detail_external_id") == row.external_id):
        return auction_timing_kind(row) in NON_CLOCK
    return (receipt.get("status") in {"completed", "no_date_found"}
            and receipt.get("auction_at_applicable") is False
            and bool(re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("sha256", ""))))
            and bool(receipt.get("observed_auction_type"))
            and auction_timing_kind(row) in NON_CLOCK)


def _problem_reason(row, receipt, blocked):
    outcome = receipt.get("outcome")
    if receipt.get("status") == "error" and isinstance(outcome, str) and outcome in ERRORS:
        return outcome
    if blocked:
        return "source_blocked"
    if receipt.get("status") in {"completed", "no_date_found"}:
        observed = receipt.get("observed_fields")
        if isinstance(observed, list) and any(field in observed for field in AUCTION_DATE_FIELDS):
            return "observed_partial"
        return "observed_empty"
    return "no_exact_receipt"


def _sample_url(row):
    """Build only allowlisted first-party URLs with an exact native card ID.

    Future templates should not use title/address values or arbitrary stored URLs.
    Shared trade URLs (e.g. SistemaTorg and NISTP) do not select an exact lot.
    """
    source, identity = row.source_system, row.external_id
    for system, pattern, template in (
        ("bidexpert.ru", r"bidexpert:([1-9][0-9]{0,19})", "https://bidexpert.ru/bids/lot/?n={}"),
        ("torgi-russia.ru", r"torgi-russia:([1-9][0-9]{0,19})", "https://xn----etbpba5admdlad.xn--p1ai/lot/{}"),
        ("torgi.gov.ru", r"torgi_gov:([0-9]{20}_[1-9][0-9]{0,7})", "https://torgi.gov.ru/new/public/lots/lot/{}/(lotInfo:info)"),
        ("arbbitlot.ru", r"arbbitlot[.]ru:(auctions|contests|public-offers)-([1-9][0-9]{0,14})",
         "https://torgi.arbbitlot.ru/public/{}/lots/view/{}/"),
        ("centerr.ru", r"centerr[.]ru:(auctions|contests|public-offers)-([1-9][0-9]{0,14})",
         "https://bankrupt.centerr.ru/public/{}/lots/view/{}/"),
    ):
        if source == system and (match := re.fullmatch(pattern, identity)):
            return template.format(*match.groups())
    if source == "m-ets.ru" and (native := mets_native_identity(source, identity)):
        return f"https://m-ets.ru/{native}"
    if source == "aukcioncenter.ru":
        from bankrotai.connectors.etp_sources.aukcioncenter import detail_request_url

        try:
            return detail_request_url(identity)
        except ValueError:
            return None
    if source == "lot-online.ru" and (match := re.fullmatch(r"lot-online:([1-9][0-9]{0,14})", identity)):
        # There are two valid stored URL forms; preserve only the verified path
        # and the canonical single provider ID, never unrelated query values.
        for value in (row.source_url, row.lot_url):
            if not isinstance(value, str) or len(value) > 1024:
                continue
            try:
                url = urlsplit(value)
                if url.scheme != "https" or url.netloc != "catalog.lot-online.ru":
                    continue
                query = parse_qs(url.query, keep_blank_values=True, max_num_fields=16)
                ids = query.get("product_id", [])
                if url.path.rstrip("/") == f"/lot/{match[1]}" and ids in ([], [match[1]]):
                    return f"https://catalog.lot-online.ru/lot/{match[1]}"
                if url.path == "/index.php" and ids == [match[1]] and query.get("dispatch") == ["products.view"]:
                    return "https://catalog.lot-online.ru/index.php?" + urlencode({
                        "dispatch": "products.view", "product_id": match[1],
                    })
            except ValueError:
                continue
    return None


def _rows(session, sources):
    return session.execute(select(
        ProcessedLot.source_system.label("projection_source"),
        SourceLot.source_system, SourceLot.external_id, SourceLot.source_url, SourceLot.lot_url,
        SourceLot.auction_type, SourceLot.application_start_at, SourceLot.application_deadline,
        SourceLot.auction_at, SourceLot.raw_data, SourceLot.is_active, SourceLot.is_archived,
        terminal_status_condition(SourceLot.source_status).label("source_terminal"),
    ).outerjoin(SourceLot, (ProcessedLot.id == SourceLot.processed_lot_id)
                & (ProcessedLot.source_system == SourceLot.source_system)
                & (ProcessedLot.external_id == SourceLot.external_id)).where(
        ProcessedLot.source_system.in_(sources),
        ProcessedLot.auction_status.in_(ACTIVE_STATUSES),
        ProcessedLot.is_archived.is_(False),
        ProcessedLot.duplicate_of_id.is_(None),
    ).order_by(ProcessedLot.source_system, ProcessedLot.external_id).execution_options(yield_per=400))


def build_inventory(session, *, now=None, sample_per_source=0):
    """Never use inventory output as a write manifest or as access approval."""
    if not 0 <= sample_per_source <= MAX_SAMPLE:
        raise ValueError(f"sample_per_source must be between 0 and {MAX_SAMPLE}")
    now = now or datetime.now(timezone.utc)
    sources = set(connector_registry.source_ids()) - EXCLUDED
    counts = {source: Counter({name: 0 for name in (
        "projection_active", "active", "exact_active", "without_exact_source", "inactive_source", "unscoped_id",
        "all_stored_null", "all_effective_missing", "complete_applicable", "unresolved", *RESPONSE_REASONS,
    )}) for source in sources}
    fields = {source: {field: Counter({name: 0 for name in (
        "stored_null", "effective_present", "unresolved", *RESPONSE_REASONS,
    )}) for field in AUCTION_DATE_FIELDS} for source in sources}
    paused = catalogue_on_hold(session)
    gates = {}
    samples = {}
    for source in sorted(sources):
        health = source_resilience_status(session, source, now=now)
        blocked = source_access_error(session, source) is not None
        gates[source] = {
            "date_refresh_blocked": blocked,
            "scheduled_catalogue_pause": paused,
            "provider_access_hold": bool(health["provider_access_hold"]),
            "circuit_open_or_half_open": health["circuit_state"] in ("open", "half_open"),
        }

    for row in _rows(session, sources):
        source = row.projection_source
        count = counts[source]
        count["projection_active"] += 1
        if row.source_system is not None and (not row.is_active or row.is_archived or row.source_terminal):
            count["inactive_source"] += 1
            continue
        count["active"] += 1
        if row.source_system is None:
            count["without_exact_source"] += 1
            count["no_exact_source"] += 1
            count["unresolved"] += 1
            for field in AUCTION_DATE_FIELDS:
                fields[source][field]["unresolved"] += 1
                fields[source][field]["no_exact_source"] += 1
            continue

        count["exact_active"] += 1
        stored = {field: getattr(row, field) for field in AUCTION_DATE_FIELDS}
        unscoped = unscoped_procedure_identity(source, row.external_id)
        count["unscoped_id"] += int(unscoped)
        count["all_stored_null"] += int(all(value is None for value in stored.values()))
        raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        receipt = _receipt(row, raw, now)
        values = {field: None if unscoped else source_auction_date(row, field) for field in AUCTION_DATE_FIELDS}
        count["all_effective_missing"] += int(all(value is None for value in values.values()))
        flags = set()
        missing = []
        blocked = gates[source]["date_refresh_blocked"] or paused
        for field in AUCTION_DATE_FIELDS:
            stats = fields[source][field]
            stats["stored_null"] += int(stored[field] is None)
            if values[field] is not None:
                stats["effective_present"] += 1
                continue
            if not unscoped and field == "auction_at" and _auction_not_applicable(row, raw, receipt):
                stats["not_applicable"] += 1
                flags.add("not_applicable")
                continue
            missing.append(field)
            stats["unresolved"] += 1
            reason = "unscoped_identity" if unscoped else _problem_reason(row, receipt, blocked)
            stats[reason] += 1
            flags.add(reason)
            if stored[field] is not None:
                stats["hidden_legacy_value"] += 1
                flags.add("hidden_legacy_value")
        count.update(flags)
        count["unresolved" if missing else "complete_applicable"] += 1
        if missing and not unscoped and sample_per_source and (url := _sample_url(row)):
            selected = samples.setdefault(source, [])
            rank = (-len(missing), row.external_id)
            selected.append((rank, {"url": url, "missing_fields": missing}))
            selected.sort(key=lambda item: item[0])
            del selected[sample_per_source:]

    return {
        "schema_version": 1,
        "as_of_utc": now.isoformat(),
        "scope": "active_primary_projections_of_registered_sources_except_tbankrot_all_categories",
        "excluded_sources": sorted(EXCLUDED),
        "sources": {source: {
            **counts[source], "fields": fields[source], "gate": gates[source],
            "samples": [item[1] for item in samples.get(source, [])],
        } for source in sorted(sources)},
        "notes": {
            "active": "Active normalized projection, not archived or duplicate; an exact inactive, terminal "
                      "or archived source is excluded. Rows without an exact source remain unresolved. "
                      "The same selection rule is used across snapshots; membership can change.",
            "null_vs_missing": "Stored-null and all-effective-missing apply only to exact source rows. "
                               "Missing is not evidence that the publisher supplied no date.",
            "counts": "Field unresolved reasons are exclusive except hidden_legacy_value (a separate flag). "
                      "Lot-level reason flags may overlap. Proven non-applicability applies to auction_at only.",
            "samples": "Optional allowlisted public exact-card URLs, most missing fields first; never access approval. "
                       "Providers with only shared procedure URLs may have no sample.",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample-per-source", type=int, default=0, choices=range(MAX_SAMPLE + 1))
    args = parser.parse_args()
    with SessionLocal() as session:
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '120s'"))
        elif dialect == "sqlite":
            session.execute(text("PRAGMA query_only=ON"))
            session.execute(text("BEGIN"))
        else:
            raise RuntimeError("Read-only transaction guard unavailable")
        try:
            report = build_inventory(session, sample_per_source=args.sample_per_source)
        finally:
            session.rollback()
    print(json.dumps({"read_only": True, **report}, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
