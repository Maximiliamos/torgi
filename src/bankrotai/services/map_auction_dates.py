"""Recheck exact publications under the ingestion lease. Catalogue absence cannot prove closure."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import func, select, text

from bankrotai.services.auction_review_queue import interleave_reviews, interleave_form_reviews
from bankrotai.business_time import to_moscow_datetime
from bankrotai.connectors.exact_publication_unavailable import ExactPublicationUnavailable
from bankrotai.db import AppSetting, LotSyncRun, LotSyncSourceRun, MapDataset, MapTile, ProcessedLot, SourceHealthState, SourceLot, utc_now
from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.logic import log_action
from bankrotai.services.fedresurs_access import automatic_access_error
from bankrotai.services.fedresurs_request_budget import retry_after_seconds
from bankrotai.services.incremental_detail_cache import parse_timestamp
from bankrotai.services.ingestion import NationwideIngestionService
from bankrotai.services.ingestion_concurrency import run_bounded_sources
from bankrotai.services.ingestion_models import SourceSyncResult, SourceSyncSpec
from bankrotai.services.source_auction_facts import (
    has_public_offer_period as has_public_offer_period, needs_date_refresh as needs_date_refresh,
    clock_outcome, required_gap, AUCTION_DATE_FIELDS, TIMING_FORM_RECEIPT, auction_timing_kind, exact_timing_form_receipt, source_auction_date, update_akosta_sealed_timing,
)
from bankrotai.services.stale_status_review import record_status_review, stale_clock, status_observation
from bankrotai.services.publication_recovery import _torgi_russia_url_matches
from bankrotai.services.mets_identity_aliases import mets_native_identity
from bankrotai.services.map_sale_evidence import coincident_bidexpert_rows
from bankrotai.services.date_review_budget import prioritize_card_review, wave_ids
from bankrotai.services.source_resilience import (
    SourceFailureClassification, classify_source_error, record_source_outcome,
    source_global_network_blocks, source_resilience_status,
)

VERSION = 1
RECEIPT = "map_auction_dates_refresh"
MAX_AGE = timedelta(hours=12)
STALE_CATALOGUE_AGE = timedelta(days=30)
CATALOGUE_TRIGGERS = ("scheduled_incr", "scheduled_full", "manual_full")
DATE_REFRESH_OUTCOMES = (
    "submitted", "accepted", "completed", "no_date_found", "source_access_error",
    "parser_error", "schema_mismatch", "detail_empty", "publication_unavailable", "not_attempted",
)


def _date_refresh_error_outcome(exc: BaseException, failure: SourceFailureClassification) -> str:
    """Classify detail failures; deterministic page/identity errors precede network fallback."""
    current: BaseException | None = exc
    seen: set[int] = set()
    messages: list[str] = []
    explicit_statuses: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        messages.append(f"{type(current).__name__}: {current}")
        response = getattr(current, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            explicit_statuses.add(status)
        match = re.search(
            r"\bHTTP(?:\s+status(?:\s+code)?)?\s*(401|403|429|451)\b"
            r"|\b(401|403|429|451)\s+(?:client error|too many requests)\b",
            str(current),
            flags=re.IGNORECASE,
        )
        if match:
            explicit_statuses.update(int(value) for value in match.groups() if value)
        current = current.__cause__ or current.__context__

    message = " | ".join(messages).casefold()
    if explicit_statuses.intersection({401, 403, 429, 451}):
        return "source_access_error"
    if failure.category in {"authentication", "access_limited", "http_429"}:
        return "source_access_error"

    if any(marker in message for marker in (
        "placeholder", "interstitial", "empty or script-only",
        "detail page is empty", "detail html is empty", "lot page is empty",
        "empty detail", "blank detail", "no detail content",
    )):
        return "detail_empty"
    if any(marker in message for marker in (
        "identity", "sku", "schema", "main product form",
        "outside the exact source", "requested detail", "primary detail",
        "redirect changed source", "contradicts url",
    )):
        return "schema_mismatch"

    if failure.category in {
        "parser_contract", "validation", "internal_error",
        "database_integrity", "coverage_guard",
    } or isinstance(exc, (ValueError, TypeError, KeyError, AssertionError)):
        return "parser_error"
    if failure.operational:
        return "source_access_error"
    return "parser_error"


def published_map_lot_ids(session) -> list[int]:
    dataset = session.scalar(select(MapDataset.id).where(MapDataset.is_current.is_(True)))
    if dataset is None:
        return []
    if session.get_bind().dialect.name == "postgresql":
        return list(session.scalars(text("""
            SELECT DISTINCT (f->>'id')::bigint
            FROM map_tiles t CROSS JOIN LATERAL json_array_elements(t.payload_json->'features') f
            WHERE t.dataset_id=:dataset AND t.z=12 AND f->>'kind'='lot'
        """), {"dataset": dataset}))
    return sorted({f["id"] for payload in session.scalars(select(MapTile.payload_json).where(
        MapTile.dataset_id == dataset, MapTile.z == 12))
        for f in payload.get("features", []) if f.get("kind") == "lot"})


def _exact_publications(published_ids):
    # The unique source + external_id pair already identifies the primary
    # publication. Check it directly instead of correlating another wide scan.
    from bankrotai.services.map_lifecycle import terminal_status_condition

    return select(SourceLot.id, SourceLot.source_system).join(
        ProcessedLot, (ProcessedLot.id == SourceLot.processed_lot_id)
        & (ProcessedLot.source_system == SourceLot.source_system)
        & (ProcessedLot.external_id == SourceLot.external_id)
    ).where(
        *([ProcessedLot.id.in_(published_ids)] if published_ids is not None else []),
        ProcessedLot.is_archived.is_(False), ~terminal_status_condition(ProcessedLot.auction_status),
        SourceLot.is_archived.is_not(True), ~terminal_status_condition(SourceLot.source_status),
    )


_DATE_BATCH = 400


def _candidate_rows(session, published_ids, source):
    # Filter IDs before fetching large raw JSON. Each detail query has
    # a bounded result even when a marketplace has tens of thousands of lots.
    ids = session.scalars(_exact_publications(published_ids).where(
        SourceLot.source_system == source
    )).all()
    for offset in range(0, len(ids), _DATE_BATCH):
        query = select(SourceLot.id, SourceLot.external_id, SourceLot.source_system,
                       SourceLot.application_start_at, SourceLot.application_deadline, SourceLot.auction_at,
                       SourceLot.auction_type, SourceLot.raw_data, SourceLot.last_seen_at, SourceLot.is_active,
                       SourceLot.address, SourceLot.cadastral_number, SourceLot.start_price, SourceLot.current_price).where(
            SourceLot.id.in_(ids[offset:offset + _DATE_BATCH]), SourceLot.source_system == source,
        ).execution_options(yield_per=100)
        yield from session.execute(query)


def _latest_catalogue_start(session, source: str) -> datetime | None:
    step = LotSyncSourceRun
    stamp = session.scalar(select(func.max(step.started_at)).join(
        LotSyncRun, LotSyncRun.id == step.sync_run_id
    ).where(step.source_system == source, step.pages_scanned > 0, step.finished_at.is_not(None),
            LotSyncRun.trigger_type.in_(CATALOGUE_TRIGGERS)))
    return stamp.replace(tzinfo=timezone.utc) if stamp and stamp.tzinfo is None else stamp


def _properties_observed(detail) -> tuple[bool, list[str]]:
    raw = detail.raw_data if isinstance(detail.raw_data, dict) else {}
    numbers_raw = raw.get("cadastral_numbers") or []
    if not isinstance(numbers_raw, (list, tuple)):
        numbers_raw = [numbers_raw]
    numbers = extract_cadastral_numbers("; ".join(str(x) for x in [detail.cadastral_number, *numbers_raw] if x))
    return bool((detail.address or "").strip()), numbers


def _review_priority(item, now, latest_catalogue) -> int | None:
    seen = item.last_seen_at
    if seen and seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    if seen and (seen <= now - STALE_CATALOGUE_AGE or (latest_catalogue and seen < latest_catalogue)):
        return 0
    start = source_auction_date(item, "application_start_at")
    deadline = source_auction_date(item, "application_deadline")
    if (start and deadline and start > deadline) or item.raw_data.get("date_conflicts"):
        return 1
    if item.source_system == "bidexpert.ru":
        receipt = item.raw_data.get(RECEIPT)
        if (not isinstance(receipt, dict) or not receipt.get("bidexpert_facts_checked")) and (
            not getattr(item, "start_price", None) or not item.raw_data.get("bidexpert_gallery_v1")
        ):
            return 2
    if not (item.address or "").strip() or not (item.cadastral_number or "").strip():
        return 2
    return None


def candidates(session, published_ids: list[int] | None, source: str, *, now=None,
               include_complete=False, prioritize_zero=False, prioritize_review=False) -> list[int]:
    if published_ids == []:
        return []
    from bankrotai.services.individual_lot_identity import unscoped_procedure_identity
    current = now or datetime.now(timezone.utc)
    rows = _candidate_rows(session, published_ids, source)
    result: list[tuple[datetime, int, int]] = []
    overdue: set[int] = set()
    zero: set[int] = set()
    priority: list[tuple[datetime, int, int]] = []
    form_priority: list[tuple[datetime, int]] = []
    latest_catalogue = _latest_catalogue_start(session, source) if prioritize_review else None
    unresolved_points = coincident_bidexpert_rows(session) if prioritize_review and source == "bidexpert.ru" else set()
    for row in rows:
        # A known legacy procedure ID cannot address an individual card. Keep
        # its stored history, but do not let three such refusals stop valid lots.
        if unscoped_procedure_identity(row.source_system, row.external_id):
            continue
        raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        receipt = raw.get(RECEIPT)
        if not isinstance(receipt, dict):
            receipt = {}
        checked = parse_timestamp(receipt.get("checked_at_utc"))
        exact_receipt = (receipt.get("version") == VERSION
                         and receipt.get("source_system") == row.source_system
                         and receipt.get("external_id") == row.external_id)
        if not exact_receipt or (checked is not None and checked > current):
            checked = None
        item = SimpleNamespace(**row._mapping)
        item.raw_data = raw
        if checked is not None and current - checked < MAX_AGE:
            if (not required_gap(item)
                    or ((receipt.get("gap_checked") or not receipt.get("outcome"))
                        and current - checked < timedelta(hours=1))):
                continue
            if not receipt.get("gap_checked") and receipt.get("outcome"):
                checked = None
        if include_complete and stale_clock(item, current) is not None:
            overdue.add(row.id)
        core_missing = needs_date_refresh(item)
        from bankrotai.services.roseltorg_dates import confirmed_day
        start_missing = (source_auction_date(item, "application_start_at") is None and not confirmed_day(item)
                         and auction_timing_kind(item) != "direct_sale")
        from bankrotai.services.publication_fields import reasons, RESOLVED
        price_gap = prioritize_review and any(f == "price" and k not in RESOLVED for f, k in reasons(item, raw))
        if price_gap and not core_missing and not start_missing:
            priority.append((checked or datetime.min.replace(tzinfo=timezone.utc), -2, row.id))
        elif (prioritize_review and source == "bidexpert.ru" and not row.start_price
                and (not exact_receipt or not receipt.get("bidexpert_facts_checked")
                     or (receipt.get("initial_price_observed") is True
                         and not receipt.get("bidexpert_facts_attempted_v1")))):
            # One verified card read can repair both price and schedule.
            rank = -3 if core_missing or start_missing else -2
            priority.append((datetime.min.replace(tzinfo=timezone.utc), rank, row.id))
        elif (row.id in unresolved_points and "bidexpert_gis_navigation_v1" not in raw
                and "bidexpert_gis_publication_v1" not in raw and not receipt.get("bidexpert_facts_checked")):
            # Use existing review slots, retaining the retry interval and source budget.
            priority.append((datetime.min.replace(tzinfo=timezone.utc), -1, row.id))
        # A second property issue must not move date gaps into the slower review queue.
        elif (prioritize_review and (reason := _review_priority(item, current, latest_catalogue)) is not None
              and (reason < 2 or not (core_missing or start_missing))):
            priority.append((checked or datetime.min.replace(tzinfo=timezone.utc), reason, row.id))
        elif (prioritize_review and source not in {"tbankrot.ru", "fedresurs.ru"}
              and getattr(item, "is_active", False) is True and not core_missing and not start_missing
              and (checked is None or current - checked >= MAX_AGE)
              and not (exact_receipt and receipt.get("outcome") in {"source_access_error", "publication_unavailable", "schema_mismatch"})):
            # Only form-only candidates reach this final lane. Existing price,
            # property, status, and date priorities are not displaced.
            from bisect import insort
            from bankrotai.services.trade_form import trade_form_payload
            if not trade_form_payload(item, include_auction_end=False)["trade_type_verified"]:
                insort(form_priority, (checked or datetime.min.replace(tzinfo=timezone.utc), row.id))
                if len(form_priority) > 6:
                    form_priority.pop()
        if core_missing and start_missing and prioritize_zero and all(
            source_auction_date(item, field) is None for field in ("application_deadline", "auction_at")
        ):
            zero.add(row.id)
        if core_missing or start_missing or include_complete:
            if source == "lot-online.ru" and exact_receipt and receipt.get("sales_deferred") and (core_missing or start_missing):
                checked = None  # Give previously skipped schedules a turn after cooldown.
            rank = 0 if core_missing else (1 if start_missing else 2)
            if source == "torgi-russia.ru" and (start_missing or (core_missing and not source_auction_date(item, "application_deadline"))):
                rank = -1
            result.append((checked or datetime.min.replace(tzinfo=timezone.utc), rank, row.id))
    # Reserve part of each wave for incomplete schedules. Keep a second
    # oldest-first lane so recurring gaps cannot starve lifecycle checks.
    ordered = sorted(result)
    gaps = [entry for entry in ordered if entry[1] < 2]
    complete = [entry for entry in ordered if entry[1] == 2]
    # Keep the existing gap/closure allocation: order stale clocks first
    # only inside its closure lane, never mark their projection closed.
    if include_complete:
        complete.sort(key=lambda entry: (entry[0], entry[2] not in overdue, entry[2]))
    if zero:
        without_dates = deque(entry[2] for entry in gaps if entry[2] in zero)
        partial = deque(entry[2] for entry in gaps if entry[2] not in zero)
        closures = deque(entry[2] for entry in complete)
        scheduled: list[int] = []
        # Preserve the three-gap/one-closure cadence. Within the gap slots
        # reserve two for the oldest zero-date rows, while a continuous
        # stream of zero-date rows still cannot starve the partial lane.
        while without_dates or partial or closures:
            for index in range(3):
                use_zero = bool(without_dates) and (index < 2 or not partial)
                lane = without_dates if use_zero else partial
                if lane:
                    scheduled.append(lane.popleft())
            if closures:
                scheduled.append(closures.popleft())
        return interleave_form_reviews(interleave_reviews(scheduled, priority), form_priority)
    if not include_complete or not complete:
        return interleave_form_reviews(interleave_reviews([entry[2] for entry in ordered], priority), form_priority)
    if not gaps:
        return interleave_form_reviews(interleave_reviews([entry[2] for entry in complete], priority), form_priority)
    output: list[int] = []
    for i in range(max((len(gaps) + 2) // 3, len(complete))):
        output.extend(entry[2] for entry in gaps[i * 3:i * 3 + 3])
        if i < len(complete):
            output.append(complete[i][2])
    return interleave_form_reviews(interleave_reviews(output, priority), form_priority)


def catalogue_on_hold(session) -> bool:
    value = session.scalar(select(AppSetting.value).where(AppSetting.key == "catalogue_paused"))
    return str(value).strip().casefold() in {"1", "true", "yes", "on"}


def source_access_error(session, source: str) -> str | None:
    paused = session.scalar(select(AppSetting.value).where(AppSetting.key == f"source_paused:{source}"))
    if paused is None:
        paused = "true" if source == "tbankrot.ru" else "false"
    if str(paused).strip().casefold() in {"1", "true", "yes", "on"}:
        return "Source paused; automatic date refresh deferred"
    if source_global_network_blocks(session):
        return "Global source network circuit; date refresh deferred"
    if source == "fedresurs.ru":
        return automatic_access_error(session)
    status = source_resilience_status(session, source)
    if status.get("provider_access_hold"):
        from bankrotai.services.source_resilience import provider_access_hold_reason
        return provider_access_hold_reason(source)
    challenge = source == "electro-torgi.ru" and status.get("electro_verification")
    category = status["last_error_category"]
    if category == "authentication" or (category == "access_limited" and not challenge):
        return "Provider access was refused; automatic date refresh stopped"
    if status["circuit_state"] in {"open", "half_open"}:
        return "Provider circuit cooldown; date refresh deferred"
    if status["next_retry_at"] and status["next_retry_at"] > utc_now().replace(tzinfo=None):
        return "Provider retry delay; date refresh deferred"
    return None


def _template(row: SourceLot) -> NormalizedLot:
    return NormalizedLot(external_id=row.external_id, source=row.source_system, source_system=row.source_system,
        title=row.title or "", description=row.description or "", category=row.category or "other",
        region_slug=row.region_code, region_name=row.region_name, address=None,
        cadastral_number=None, vin=None, area=None, start_price=None, current_price=None,
        auction_status="unknown", lot_url=row.lot_url, source_url=row.source_url,
        detail_level="search", raw_data={})


def _mets_url_matches(url: object, native_identity: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    path_id = parsed.path.strip("/")
    observed = mets_native_identity("m-ets.ru", path_id)
    return (
        parsed.scheme == "https"
        and parsed.hostname in {"m-ets.ru", "meetings.m-ets.ru"}
        and observed == native_identity
    )


def _lot_online_url_matches(url: object, external_id: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlsplit(url)
        ids = parse_qs(parsed.query).get("product_id", [])
    except ValueError:
        return False
    native_id = ids[0] if len(ids) == 1 else None
    if native_id is None:
        match = re.fullmatch(r"/lot/(\d+)/?", parsed.path)
        native_id = match.group(1) if match else None
    return (
        parsed.scheme == "https"
        and parsed.hostname == "catalog.lot-online.ru"
        and native_id == external_id.removeprefix("lot-online:")
    )


class StoredPublicationIdentityError(ValueError):
    """The local identity is insufficient to submit a first-party request."""


def _date_conflicts(detail: NormalizedLot) -> set[str]:
    raw = detail.raw_data if isinstance(detail.raw_data, dict) else {}
    conflicts = raw.get("date_conflicts")
    if not isinstance(conflicts, (list, tuple)):
        return set()
    return {value for value in conflicts if isinstance(value, str) and value in AUCTION_DATE_FIELDS}


def _parsed_detail_dates(detail: NormalizedLot) -> dict[str, datetime]:
    # Connector objects normally carry datetime; reject unclocked strings
    # here rather than letting the general time formatter invent midnight.
    observed = {}
    conflicts = _date_conflicts(detail)
    for field in AUCTION_DATE_FIELDS:
        if field in conflicts:
            continue
        value = getattr(detail, field)
        if isinstance(value, str):
            value = value.strip()
            if not re.fullmatch(
                r"(?:\d{4}-\d{2}-\d{2}[T ]|\d{2}\.\d{2}\.\d{4} )"
                r"\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?",
                value,
            ):
                continue
            if value[2] == ".":
                value = f"{value[6:10]}-{value[3:5]}-{value[:2]}T{value[11:]}"
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
        if clock := to_moscow_datetime(value):
            observed[field] = clock
    return observed


async def fetch_dates(
    connector,
    row: SourceLot,
    *,
    on_submit: Callable[[], None] | None = None,
) -> NormalizedLot:
    """Fetch one exact publication; on_submit marks dispatch to its connector."""
    def mark_submitted() -> None:
        if on_submit is not None:
            on_submit()

    expected_mets_native: str | None = None
    if row.source_system == "cdtrf.ru":
        from bankrotai.services.etp_cdtrf_canary import fetch_verified_cdtrf_lot
        raw = row.raw_data or {}
        trade, number = str(raw.get("trade_id") or ""), str(raw.get("trade_lot_id") or "")
        if row.external_id != "cdtrf:" + number:
            raise StoredPublicationIdentityError("CDTRF publication has no exact trade/lot binding")
        mark_submitted()
        lot = await asyncio.to_thread(fetch_verified_cdtrf_lot, trade, number, session=connector.session)
    elif row.source_system == "alfalot.ru":
        mark_submitted()
        lot = await connector.fetch_saved_publication(
            external_id=row.external_id, lot_url=row.lot_url,
            procedure_number=row.procedure_number, raw_data=row.raw_data or {},
        )
    elif row.source_system == "m-ets.ru":
        # Bare and source-prefixed IDs denote the same exact trade/lot pair.
        # Any other legacy spelling requires the stored verified provider ID.
        raw = row.raw_data or {}
        native = mets_native_identity(row.source_system, row.external_id)
        proven = raw.get("primary_provider_external_id")
        if native is None and raw.get("stored_id_spelling_verified") is True and isinstance(proven, str):
            native = mets_native_identity(row.source_system, proven)
            stored = row.external_id.removeprefix("m-ets.ru:")
            if native is not None:
                if not re.fullmatch(r"\d{4,9}-\d{1,5}", stored) or tuple(map(int, stored.split("-"))) != tuple(map(int, native.split("-"))):
                    raise StoredPublicationIdentityError("M-ETS legacy publication identity conflicts with provider ID")
        if native is None:
            raise StoredPublicationIdentityError("M-ETS publication lacks an exact native trade/lot identity")
        expected_mets_native = native
        if not _mets_url_matches(row.source_url or row.lot_url, native):
            raise StoredPublicationIdentityError("M-ETS stored publication URL does not match its trade/lot identity")
        requested = native
        fetch = getattr(connector, "fetch_auction_dates", connector.fetch_lot)
        mark_submitted()
        lot = await fetch(requested)
        if (lot.source_system, lot.external_id) == (row.source_system, requested):
            lot = replace(lot, external_id=row.external_id)
    elif "detail_enrichment" in connector.capabilities and not ({"detail", "fetch_lot"} & connector.capabilities):
        lot = _template(row)
        if row.source_system == "lot-online.ru":
            if (
                not row.external_id.startswith("lot-online:")
                or not _lot_online_url_matches(row.source_url or row.lot_url, row.external_id)
            ):
                raise StoredPublicationIdentityError("Lot-online stored publication URL does not match its product identity")
        elif row.source_system == "torgi-russia.ru":
            if not _torgi_russia_url_matches(row.source_url or row.lot_url, row.external_id):
                raise StoredPublicationIdentityError("Torgi Russia stored publication URL does not match its lot identity")
        mark_submitted()
        enriched = await getattr(connector, "enrich_schedule", connector.enrich_lot)(lot)
        if isinstance(enriched, NormalizedLot):
            lot = enriched
    else:
        fetch = getattr(connector, "fetch_auction_dates", None)
        mark_submitted()
        lot = await (fetch if callable(fetch) else connector.fetch_lot)(row.external_id)
    if (lot.source_system, lot.external_id) != (row.source_system, row.external_id):
        raise ValueError("Auction date response identity differs from exact publication")
    if row.source_system == "m-ets.ru":
        detail_url = lot.lot_url or lot.source_url
        if expected_mets_native is None or not _mets_url_matches(detail_url, expected_mets_native):
            raise ValueError("M-ETS detail URL does not match the exact trade/lot identity")
    if row.source_system == "torgi-russia.ru":
        raw = lot.raw_data or {}
        expected_url = row.source_url or row.lot_url
        if (
            raw.get("detail_identity_verified") is not True
            or raw.get("detail_external_id") != row.external_id
            or not _torgi_russia_url_matches(expected_url, row.external_id)
            or not _torgi_russia_url_matches(raw.get("torgi_russia_url"), row.external_id)
        ):
            raise ValueError("Torgi Russia exact publication URL or detail identity evidence mismatch")
    if row.source_system == "lot-online.ru":
        raw = lot.raw_data or {}
        stored_url = row.source_url or row.lot_url
        if (
            not row.external_id.startswith("lot-online:")
            or raw.get("detail_identity_verified") is not True
            or raw.get("detail_external_id") != row.external_id
            or raw.get("requested_url") != stored_url
            or not _lot_online_url_matches(stored_url, row.external_id)
            or not _lot_online_url_matches(raw.get("url"), row.external_id)
        ):
            raise ValueError("Lot-online exact publication URL or detail identity evidence mismatch")
        fingerprint = raw.get("detail_schema_fingerprint")
        if not isinstance(fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
            raise ValueError("Lot-online detail schema fingerprint is missing or invalid")
    return lot


def apply_dates(session, *, source_id: int, detail: NormalizedLot, fetched_at: datetime, run_id: str | None = None,
                check_card_facts: bool = False) -> dict:
    row = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
    if row is None or (row.source_system, row.external_id) != (detail.source_system, detail.external_id):
        raise ValueError("Auction date target identity changed")
    raw = dict(row.raw_data or {})
    previous_receipt = raw.get(RECEIPT)
    previous_receipt = previous_receipt if isinstance(previous_receipt, dict) else {}
    previous_form_receipt = exact_timing_form_receipt(row, raw)
    proofs = dict(raw.get("verified_source_fields") or {})
    checked = parse_timestamp(previous_receipt.get("checked_at_utc")) if (
        previous_receipt.get("source_system"), previous_receipt.get("external_id")
    ) == (row.source_system, row.external_id) else None
    if checked is not None and checked > fetched_at:
        raise ValueError("A newer auction date observation already exists")
    observed = _parsed_detail_dates(detail)
    effective = {}
    for field in ("application_start_at", "application_deadline"):
        proof_time = parse_timestamp((proofs.get(field) or {}).get("checked_at_utc"))
        effective[field] = (observed[field] if field in observed and not (proof_time and proof_time > fetched_at)
                            else to_moscow_datetime(getattr(row, field)))
    start, deadline = effective["application_start_at"], effective["application_deadline"]
    if start is not None and deadline is not None and start > deadline:
        raise ValueError("Source application interval is inverted")
    # This digest binds the parsed, exact-source date observation, not an
    # unrelated whole-page response or another publication of the same asset.
    schema_fingerprint = (detail.raw_data or {}).get("detail_schema_fingerprint")
    detail_raw = detail.raw_data if isinstance(detail.raw_data, dict) else {}
    source_url = row.source_url or row.lot_url
    detail_url = detail_raw.get("url") or detail.source_url or detail.lot_url
    requested_url = detail_raw.get("requested_url") or source_url
    primary_auction_url = detail_raw.get("primary_auction_url")
    evidence = {
        "source_system": row.source_system,
        "external_id": row.external_id,
        "source_lot_id": row.id,
        "processed_lot_id": row.processed_lot_id,
        "source_url": source_url,
        "detail_url": detail_url,
        "requested_url": requested_url,
        "primary_auction_url": primary_auction_url,
        "observed": {k: v.isoformat() for k, v in observed.items()},
        "observed_auction_type": detail.auction_type,
        "auction_at_applicable": not (auction_timing_kind(detail) in {
            "public_offer", "minimum_price", "sealed_bids", "notice", "competition", "own_price", "direct_sale"} and "auction_at" not in observed),
    }
    if isinstance(schema_fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", schema_fingerprint):
        evidence["schema_fingerprint"] = schema_fingerprint
    if row.source_system in {"cdtrf.ru", "m-ets.ru"} and detail_raw.get("sealed_result_at") and not detail.auction_at:
        from bankrotai.services.etp_cdtrf_canary import _official_moscow_time
        result_at = to_moscow_datetime(_official_moscow_time(detail_raw["sealed_result_at"]))
        end = observed.get("application_deadline")
        if result_at and end and result_at >= end:
            evidence.update(sealed_result_at=result_at.isoformat(), sealed_deadline=end.isoformat(), auction_at_applicable=False)
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    previous_proofs = {field: proofs.get(field) for field in observed}
    changes = {}
    for field, value in observed.items():
        proof_time = parse_timestamp((proofs.get(field) or {}).get("checked_at_utc"))
        if proof_time and proof_time > fetched_at:
            continue
        before = getattr(row, field)
        if before != value:
            changes[field] = {"before": str(before) if before else None, "after": value.isoformat()}
            setattr(row, field, value)
        proofs[field] = {
            "sha256": digest,
            "checked_at_utc": fetched_at.isoformat(),
            "value": value.isoformat(),
            "source_system": row.source_system,
            "external_id": row.external_id,
            "source_url": source_url,
            "evidence_kind": "parsed_exact_source_dates",
        }
    if (row.source_system == "torgi-russia.ru"
            and detail_raw.get("detail_enrichment_version") in (7, 8, 9)
            and detail_raw.get("detail_identity_verified") is True
            and detail_raw.get("detail_external_id") == row.external_id
            and _torgi_russia_url_matches(detail_raw.get("torgi_russia_url"), row.external_id)):
        # Do not upgrade legacy media or unrelated fields on a dates-only fetch.
        raw["verified_timing_links"] = {key: detail_raw.get(key) for key in (
            "detail_identity_verified", "detail_external_id", "detail_enrichment_version",
            "torgi_russia_url", "gis_torgi_url", "etp_url", "date_conflicts")}
    if row.source_system == "bidexpert.ru":
        from bankrotai.services.bidexpert_gis_evidence import (
            KEY, NAVIGATION_KEY, bidexpert_gis_notice, native_navigation_observation,
        )

        observed_link, navigation = native_navigation_observation(detail_raw, row.external_id)
        if observed_link:
            raw[NAVIGATION_KEY] = navigation
        # A normal date wave is often the first time we read the exact card.
        # Keep its scoped canonical GIS link for independent display-side
        # clock corroboration, without replacing an explicit notice number.
        notice = bidexpert_gis_notice(detail_raw, row.source_system, row.external_id)
        if detail_raw.get("date_conflicts"):
            raw.pop(KEY, None)
        elif KEY in detail_raw:
            if notice and (row.notice_number is None or row.notice_number == notice):
                raw[KEY] = detail_raw[KEY]
                row.notice_number = notice
            else:
                raw.pop(KEY, None)
    from bankrotai.services.torgi_gov_normalization import GIS_TIMING_KEY, gis_timing_receipt
    gis_receipt = gis_timing_receipt(row.source_system, row.external_id, detail_raw)
    if gis_receipt:
        raw[GIS_TIMING_KEY] = gis_receipt
    if (row.source_system in {"cdtrf.ru", "m-ets.ru"} and detail_raw.get("price_periods")
            and detail.auction_type in {"Публичный голландский аукцион", "Аукцион «Своя цена»"}):
        raw["price_periods"] = detail_raw["price_periods"]
    update_akosta_sealed_timing(row, detail, detail_raw, observed, raw)
    raw["verified_source_fields"] = proofs
    outcome = clock_outcome(detail, observed)
    conflicts = _date_conflicts(detail)
    not_applicable = {"auction_at"} if not evidence["auction_at_applicable"] and "auction_at" not in conflicts else set()
    property_address, property_numbers = _properties_observed(detail)
    raw[RECEIPT] = {
        "version": VERSION, "checked_at_utc": fetched_at.isoformat(),
        "status": outcome, "outcome": outcome, "outcome_version": 1, "gap_checked": True,
        **({"start_day_proof": detail_raw["start_day_proof"]} if detail_raw.get("start_day_proof") else {}),
        "sales_deferred": detail_raw.get("sales_deferred") is True,
        **({"auction_end_at": detail_raw["auction_end_at"]} if "auction_end_at" in detail_raw else {}),
        "positive_price_seen": any(v and v > 0 for v in (detail.start_price, detail.current_price)),
        "observed_fields": sorted(observed), "sha256": digest,
        "unobserved_date_fields": sorted(set(AUCTION_DATE_FIELDS) - set(observed) - not_applicable - set(conflicts)),
        "not_applicable_date_fields": sorted(not_applicable), "conflicting_date_fields": sorted(conflicts),
        "property_fields_observed": [field for field, present in (
            ("address", property_address), ("cadastral_number", bool(property_numbers)),
        ) if present],
        **({"bidexpert_facts_checked": check_card_facts, "bidexpert_facts_attempted_v1": check_card_facts,
            "gallery_observed": bool(detail.raw_data.get("bidexpert_gallery_v1")),
            "initial_price_state": detail.raw_data.get("initial_price_state"),
            "initial_price_observed": detail.start_price is not None}
           if row.source_system == "bidexpert.ru" and (detail.raw_data or {}).get("source") == "bidexpert_detail_html" else {}),
        "observed_auction_type": detail.auction_type,
        "auction_at_applicable": evidence["auction_at_applicable"],
        **{key: evidence[key] for key in ("sealed_result_at", "sealed_deadline") if key in evidence},
        "source_system": row.source_system, "external_id": row.external_id,
        "source_lot_id": row.id, "processed_lot_id": row.processed_lot_id,
        "source_url": source_url, "detail_url": detail_url,
        "requested_url": requested_url, "primary_auction_url": primary_auction_url,
        "run_id": run_id,
    }
    if isinstance(schema_fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", schema_fingerprint):
        raw[RECEIPT]["schema_fingerprint"] = schema_fingerprint
    if isinstance(detail.auction_type, str) and detail.auction_type.strip():
        raw[TIMING_FORM_RECEIPT] = dict(raw[RECEIPT])
    elif previous_form_receipt:
        raw[TIMING_FORM_RECEIPT] = previous_form_receipt
    row.raw_data = raw
    log_action(session, "system", "map_auction_dates_refresh", "lot", str(row.processed_lot_id),
               {"source_lot_id": row.id, "run_id": run_id, "changes": changes, "observed_fields": sorted(observed),
                "evidence_sha256": digest, "checked_at_utc": fetched_at.isoformat(),
                "previous_verification": previous_proofs, "previous_date_receipt": previous_receipt})
    session.flush()
    return changes


class MapAuctionDateRefresh(NationwideIngestionService):
    """Bounded resumable waves using the existing durable ingestion lease."""

    def __init__(self, session_factory, *, limit_per_source=None, interval=1.0, max_seconds=1200,
                 include_unmapped=False, refresh_closures=False, refresh_geo_inputs=False,
                 exact_torgi_russia_ids=None, scheduled=False, refresh_card_facts=False, **kwargs):
        self.refresh_card_facts = scheduled or refresh_card_facts
        self.scheduled = scheduled
        super().__init__(session_factory, **kwargs)
        self.adaptive_budget = scheduled and limit_per_source is None
        limit_per_source = 500 if limit_per_source is None else limit_per_source
        if not 1 <= limit_per_source <= 2000 or not 0 <= interval <= 10 or not 1 <= max_seconds <= 1800:
            raise ValueError("Invalid auction date refresh budget")
        self.limit_per_source, self.interval = limit_per_source, interval
        self.max_seconds = max_seconds
        self.deadline = float("inf")
        self.exact_ids = None if exact_torgi_russia_ids is None else tuple(dict.fromkeys(exact_torgi_russia_ids))
        if self.exact_ids is not None and (not self.exact_ids or len(self.exact_ids) > limit_per_source
                or not all(re.fullmatch(r"torgi-russia:[1-9][0-9]*", value) for value in self.exact_ids)):
            raise ValueError("Exact refresh requires a bounded list of Torgi Russia publication IDs")
        self.include_unmapped = bool(include_unmapped)
        self.refresh_closures = bool(refresh_closures)
        self.closed_publications = self.restored_publications = 0
        self.refresh_geo_inputs = bool(refresh_geo_inputs)
        self.geo_inputs_filled = 0
        self.geo_field_counts: Counter = Counter()
        self.bidexpert_card_facts: Counter = Counter()
        self.bidexpert_observations: Counter = Counter()
        self.waiting_sources: set[str] = set()
        self.scope = "active_publication_auction_dates" if self.include_unmapped else "published_map_auction_dates"
        self.published_ids: list[int] | None = []
        self.more_sources: set[str] = set()
        self.field_counts: Counter = Counter()
        self.outcome_counts: dict[str, Counter] = defaultdict(Counter)

    def _result_payload(self, result: SourceSyncResult) -> dict:
        payload = super()._result_payload(result)
        counts = self.outcome_counts.get(result.source_system, Counter())
        payload["outcomes"] = {name: counts.get(name, 0) for name in DATE_REFRESH_OUTCOMES}
        return payload

    def _access_error(self, session, source):
        if self.scheduled and catalogue_on_hold(session):
            return "Catalogue paused; scheduled date refresh deferred"
        return source_access_error(session, source)

    async def _run_active(self, run_id, specs):
        self.deadline = time.monotonic() + self.max_seconds
        if self.exact_ids is not None:
            if len(specs) != 1 or specs[0].source_id != "torgi-russia.ru":
                raise ValueError("Exact refresh cannot include another marketplace")
            self.published_ids = None
        else:
            with self.session_factory() as session:
                self.published_ids = None if self.include_unmapped else published_map_lot_ids(session)
        linked_sources = sorted({spec.source_id for spec in specs} & {"torgi-russia.ru", "roseltorg.ru"})
        if self.exact_ids is None and self.include_unmapped and self.refresh_closures and linked_sources:
            from bankrotai.services.linked_refresh import pending, refresh_links
            now = datetime.now(timezone.utc)
            with self.session_factory() as session:
                rows = (row for name in linked_sources for row in _candidate_rows(session, None, name))
                groups = pending(rows, now)
            count = await refresh_links(self, run_id, groups, now, self._access_error)
            if count:
                self.field_counts["linked_timing"] += count
        self.waiting_sources = {spec.source_id for spec in specs}
        results = await run_bounded_sources(run_id, specs, max_concurrent_sources=self.max_concurrent_sources,
            sync_source=self._refresh_source, checkpoint_writer=self._upsert_source_run)
        failed = [r.source_system for r in results if r.status == "failed" or r.items_failed]
        incomplete = [r.source_system for r in results if r.status == "partial"]
        return {"status": "partial" if failed or incomplete or self.more_sources else "success",
            "scope": self.scope,
            "sources": [self._result_payload(r) for r in results], "expired_after_auction": 0,
            "profile": {}, "more_sources": sorted(self.more_sources), "failed_sources": failed,
            "incomplete_sources": incomplete, "date_fields_updated": dict(self.field_counts),
            "restored_publications": self.restored_publications,
            "closed_publications": self.closed_publications, "geo_inputs_filled": self.geo_inputs_filled,
            "geo_fields_filled": dict(self.geo_field_counts),
            "bidexpert_observations": dict(self.bidexpert_observations),
            "bidexpert_card_facts": dict(self.bidexpert_card_facts)}

    async def _refresh_source(self, run_id, spec):
        self.waiting_sources.discard(spec.source_id)
        result = SourceSyncResult(source_system=spec.source_id, source_scope=self.scope)
        started = utc_now()
        self._upsert_source_run(run_id, result, started_at=started)
        with self.session_factory() as session:
            if self.exact_ids is not None:
                ids = session.scalars(_exact_publications(None).where(
                    SourceLot.source_system == "torgi-russia.ru", SourceLot.external_id.in_(self.exact_ids),
                    SourceLot.is_active.is_(True), ProcessedLot.duplicate_of_id.is_(None),
                ).order_by(SourceLot.id)).all()
            else:
                ids = candidates(session, self.published_ids, spec.source_id, include_complete=self.refresh_closures,
                                 prioritize_zero=spec.source_id != "tbankrot.ru",
                                 prioritize_review=prioritize_card_review(self, spec))
            if self.refresh_closures and self.published_ids is None and spec.source_id == "torgi-russia.ru":
                from bankrotai.services.publication_recovery import conflicting_ids
                ids = list(dict.fromkeys(conflicting_ids(session, self.exact_ids) + list(ids)))
            error = self._access_error(session, spec.source_id) if ids else None
        result.progress_total = len(ids)
        outcomes = self.outcome_counts[spec.source_id]
        if error:
            outcomes["source_access_error"] += 1
            outcomes["not_attempted"] += len(ids)
            result.status, result.error, result.phase = "failed", error, "access_deferred"
            self._upsert_source_run(run_id, result, finished_at=utc_now())
            return result
        connector = self.connector_factory(spec.source_id) if ids else None
        from bankrotai.services.browser_reserve import attach
        attach(connector, spec.source_id)
        last_request = 0.0
        failures = 0
        stopped = False
        for source_id in wave_ids(ids, result, self.limit_per_source, self.adaptive_budget, self.waiting_sources):
            if time.monotonic() >= self.deadline:
                break
            self._raise_if_stalled(run_id)
            with self.session_factory() as session:
                row = session.get(SourceLot, source_id)
            if row is None or row.source_system != spec.source_id or row.is_archived:
                outcomes["not_attempted"] += 1
                result.items_seen += 1
                result.progress_current = result.items_seen
                result.resume_cursor = str(source_id)
                self._upsert_source_run(run_id, result)
                continue
            wait = self.interval - (time.monotonic() - last_request)
            if wait > 0:
                await asyncio.sleep(wait)
                if time.monotonic() >= self.deadline:
                    break
            # A pause, provider circuit or network hold may be activated
            # while a long wave is running. Recheck before every request.
            with self.session_factory() as session:
                error = self._access_error(session, spec.source_id)
            if error:
                outcomes["source_access_error"] += 1
                result.error, result.phase = error, "access_deferred"
                stopped = True
                break
            submitted = False

            def on_submit():
                nonlocal last_request, submitted
                outcomes["submitted"] += 1
                last_request = time.monotonic()
                submitted = True

            try:
                fetched_at = datetime.now(timezone.utc)
                detail = await self._await_with_lease_heartbeat(
                    run_id,
                    fetch_dates(connector, row, on_submit=on_submit),
                )
                outcomes["accepted"] += 1
                observed_fields = _parsed_detail_dates(detail)
                restored = closed = False
                card_facts = set()
                geo_updated = 0
                geo_fields: dict[str, int] = {}
                with self.session_factory() as session:
                    check_facts = bool(self.refresh_card_facts and self.refresh_closures
                                       and row.source_system in {"bidexpert.ru", "roseltorg.ru"})
                    changes = apply_dates(session, source_id=source_id, detail=detail, fetched_at=fetched_at,
                                          run_id=run_id, check_card_facts=check_facts)
                    if check_facts:
                        from bankrotai.services.roseltorg_exact_card_facts import apply_requested_card_facts
                        card_facts = apply_requested_card_facts(
                            session, source_id=source_id, detail=detail, fetched_at=fetched_at, run_id=run_id)
                    if self.refresh_closures:
                        from bankrotai.services.publication_closure import apply_observed_closure
                        status = status_observation(detail)
                        if status == "terminal":
                            closed = apply_observed_closure(
                                session, source_id=source_id, detail=detail, fetched_at=fetched_at, run_id=run_id)
                        elif status == "open":
                            from bankrotai.services.publication_recovery import restore_confirmed_status
                            restored = restore_confirmed_status(
                                session, source_id=source_id, detail=detail, fetched_at=fetched_at, run_id=run_id)
                        observed_row = session.get(SourceLot, source_id)
                        if observed_row is not None and not restored:
                            record_status_review(
                                observed_row, fetched_at=fetched_at, outcome=status, detail=detail, run_id=run_id)
                            if status == "unknown" and observed_row.source_system == "torgi-russia.ru":
                                from bankrotai.services.publication_recovery import hold_unconfirmed_projection
                                if hold_unconfirmed_projection(session, observed_row, run_id):
                                    changes["projection_status"] = "unverified"
                    if self.refresh_geo_inputs and row.processed_lot_id is not None:
                        from bankrotai.services.source_detail_geo_repair import repair_source_details_for_geo
                        repair = repair_source_details_for_geo(
                            session, details=[(row.processed_lot_id, detail)], apply=True)
                        geo_updated = repair["updated"]
                        geo_fields = {k: repair[k] for k in ("addresses_filled", "cadastres_filled", "geo_requeued")
                                      if repair[k]}
                    session.commit()
                self.geo_field_counts.update(geo_fields)
                self.restored_publications += restored
                self.closed_publications += closed
                self.geo_inputs_filled += geo_updated
                self.bidexpert_card_facts.update(card_facts if row.source_system == "bidexpert.ru" else ())
                if row.source_system == "bidexpert.ru" and self.scheduled:
                    payload = detail.raw_data or {}
                    self.bidexpert_observations["price_" + str(payload.get("initial_price_state") or "unknown")] += 1
                    self.bidexpert_observations["gallery_found" if payload.get("bidexpert_gallery_v1") else "gallery_absent"] += 1
                outcomes[clock_outcome(detail, observed_fields)] += 1
                changed = bool(changes or closed or restored or geo_updated or card_facts)
                result.items_updated += changed
                result.items_unchanged += not changed
                self.field_counts.update(changes.keys())
                failures = 0
            except Exception as exc:
                unavailable = (submitted and isinstance(exc, ExactPublicationUnavailable)
                               and exc.source_system == spec.source_id)
                if unavailable:
                    # An exactly missing individual publication is not
                    # evidence of a source outage or of auction closure.
                    result.items_unchanged += 1
                else:
                    result.items_failed += 1
                    result.error = str(exc)[:500]
                local_identity_error = isinstance(exc, StoredPublicationIdentityError) and not submitted
                if not local_identity_error and not unavailable:
                    failures += 1
                failure = classify_source_error(exc)
                outcome = "publication_unavailable" if unavailable else _date_refresh_error_outcome(exc, failure)
                outcomes[outcome] += 1
                # Persist the exact attempted publication and its classified
                # outcome. A later wave can distinguish access, schema and parser
                # failures without treating any of them as a successful parse.
                with self.session_factory() as session:
                    failed_row = session.scalar(select(SourceLot).where(SourceLot.id == source_id).with_for_update())
                    if failed_row is not None and (failed_row.source_system, failed_row.external_id) == (
                        row.source_system, row.external_id
                    ):
                        raw = dict(failed_row.raw_data or {})
                        last = raw.get(RECEIPT)
                        checked = parse_timestamp(last.get("checked_at_utc")) if (
                            isinstance(last, dict) and (last.get("source_system"), last.get("external_id"))
                            == (row.source_system, row.external_id)
                        ) else None
                        if checked is None or checked <= fetched_at:
                            if form := exact_timing_form_receipt(failed_row, raw):
                                raw[TIMING_FORM_RECEIPT] = form
                            raw[RECEIPT] = {
                                "version": VERSION, "checked_at_utc": fetched_at.isoformat(),
                                "status": "error", "outcome": outcome, "outcome_version": 1, "gap_checked": True,
                                "category": failure.category, "error_type": type(exc).__name__,
                                "source_system": failed_row.source_system, "external_id": failed_row.external_id,
                                "source_lot_id": failed_row.id, "processed_lot_id": failed_row.processed_lot_id,
                                "source_url": failed_row.source_url or failed_row.lot_url,
                                "run_id": run_id,
                            }
                            failed_row.raw_data = raw
                            if self.refresh_closures:
                                record_status_review(
                                    failed_row, fetched_at=fetched_at, outcome=outcome, run_id=run_id)
                            session.commit()
                refused = failure.http_status in {401, 403, 429, 451} or failure.category in {"authentication", "access_limited"}
                # Account for the final detail outcome, not the generic exception class.
                # Empty/schema-invalid detail pages are not transport outages.
                if outcome == "source_access_error":
                    response = getattr(exc, "response", None)
                    headers = getattr(response, "headers", {})
                    delay = retry_after_seconds(headers.get("Retry-After"), reference_date=headers.get("Date"))
                    recorded_error = (f"{exc}; retry-after: {delay}" if delay is not None else exc)
                    with self.session_factory() as session:
                        record_source_outcome(session, spec.source_id, success=False, error=recorded_error)
                        if delay is not None:
                            state = session.scalar(select(SourceHealthState).where(SourceHealthState.source_system == spec.source_id))
                            assert state is not None
                            until = datetime.now(timezone.utc) + timedelta(seconds=delay)
                            state.metadata_json = {**(state.metadata_json or {}), "next_retry_at": until.isoformat()}
                        session.commit()
                if refused or failures >= 3:
                    result.phase = "source_stopped"
                    stopped = True
                    break
            finally:
                result.items_seen += 1
                result.pages_scanned += int(submitted)
                result.progress_current = result.items_seen
                result.resume_cursor = str(source_id)
                self._upsert_source_run(run_id, result)
        remaining = max(0, len(ids) - result.items_seen)
        if remaining:
            outcomes["not_attempted"] += remaining
            if not stopped:
                self.more_sources.add(spec.source_id)
                result.phase = "wave_complete"
        if stopped and result.items_seen == 0:
            result.status = "failed"
        elif stopped or result.items_failed or remaining:
            result.status = "partial"
        else:
            result.status = "success"
        self._upsert_source_run(run_id, result, finished_at=utc_now())
        return result


def date_refresh_specs(session_factory, *, sources=None, include_unmapped=False) -> tuple[SourceSyncSpec, ...]:
    with session_factory() as session:
        ids = None if include_unmapped else published_map_lot_ids(session)
        if ids == []:
            return ()
        found = session.scalars(_exact_publications(ids).with_only_columns(SourceLot.source_system).distinct()).all()
        # A global deadline can leave the alphabetical tail with no requests
        # on every wave. Zero-page checkpoints must not count as a turn.
        recent = {name: stamp for name, stamp in session.execute(
            select(LotSyncSourceRun.source_system, func.max(LotSyncSourceRun.started_at))
            .join(LotSyncRun, LotSyncRun.id == LotSyncSourceRun.sync_run_id)
            .where(LotSyncRun.trigger_type == "auction_dates", LotSyncSourceRun.pages_scanned > 0)
            .group_by(LotSyncSourceRun.source_system)
        )}
    allowed = set(sources) if sources is not None else set(found)
    ordered = sorted(set(found) & allowed, key=lambda source: (recent.get(source) or datetime.min, source))
    return tuple(SourceSyncSpec(source, {}, reconcile_missing=False) for source in ordered)
