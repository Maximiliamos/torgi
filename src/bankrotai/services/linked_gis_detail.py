"""Only read an exact linked GIS publication absent from the local inventory."""
import asyncio
from datetime import datetime, timezone
import logging
import socket
import time
from types import SimpleNamespace

import requests

from bankrotai.db import SourceLot
from bankrotai.services.linked_timing import target
from bankrotai.services.source_resilience import record_source_outcome
from bankrotai.services.torgi_gov_normalization import torgi_gov_root_status

GIS = "torgi.gov.ru"
log = logging.getLogger(__name__)


def publication(lot, now):
    raw = lot.raw_data or {}
    payload = raw.get("raw")
    if lot.source_system != GIS or raw.get("source") != "torgi_gov_detail_json" or not isinstance(payload, dict):
        return None
    status = torgi_gov_root_status(payload)
    accepting = status in {"PUBLISHED", "APPLICATIONS_SUBMISSION", "APPLICATIONS_ACCEPTANCE"}
    if not accepting and status not in {"FAILED", "SUCCEED", "COMPLETED", "DETERMINING_WINNER", "BIDDING"}:
        return None
    return SimpleNamespace(
        source_system=GIS, external_id=lot.external_id, lot_url=lot.lot_url,
        is_active=accepting, is_archived=False, auction_type=lot.auction_type,
        schedule_status=None if accepting else status, cadastral_number=getattr(lot, "cadastral_number", None),
        start_price=getattr(lot, "start_price", None),
        application_start_at=lot.application_start_at, application_deadline=lot.application_deadline,
        auction_at=lot.auction_at, raw_data={**raw, "ingestion_observed_at": now.isoformat()},
    )


def _dns_failure(exc):
    """Requests wraps urllib3's resolution error in a connection failure."""
    seen = set()
    while isinstance(exc, BaseException) and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, socket.gaierror):
            return True
        exc = getattr(exc, "reason", None) or exc.__cause__ or exc.__context__
    return False


async def _read_detail(worker, run_id, client, identity, source, access_error, stop):
    async def read():
        return await worker._await_with_lease_heartbeat(
            run_id, asyncio.to_thread(client.fetch_lot_detail, identity))

    try:
        return await read()
    except requests.ConnectionError as exc:
        delay = max(3, worker.interval)
        if exc.response is not None or not _dns_failure(exc) or time.monotonic() + delay >= stop:
            raise
        await asyncio.sleep(delay)
        worker._raise_if_stalled(run_id)
        with worker.session_factory() as db:
            if time.monotonic() >= stop or access_error(db, GIS) or access_error(db, source):
                raise
    return await read()


async def refresh_missing(worker, run_id, entries, access_error, save):
    from bankrotai.scrapers import TorgiGovClient, TorgiGovClientError

    stop = min(worker.deadline - 30, time.monotonic() + 80)
    changed = 0
    fetched: dict[str, SimpleNamespace | None] = {}
    with requests.Session() as session:
        client = TorgiGovClient(session=session, timeout=(4, 9), allow_html_fallback=False)
        for row_id, key in entries:
            if time.monotonic() >= stop:
                break
            worker._raise_if_stalled(run_id)
            with worker.session_factory() as db:
                if access_error(db, GIS):
                    break
                row = db.get(SourceLot, row_id)
                if (not row or not row.is_active or row.is_archived or key != target(row)
                        or key[0] != GIS or access_error(db, row.source_system)):
                    continue
            identity = key[1]
            if identity not in fetched:
                if len(fetched) >= min(25, worker.limit_per_source):
                    break
                if fetched:
                    await asyncio.sleep(max(2, worker.interval))
                try:
                    detail = await _read_detail(worker, run_id, client, identity, row.source_system, access_error, stop)
                    fetched[identity] = publication(detail, datetime.now(timezone.utc))
                except requests.RequestException as exc:
                    if exc.response is None or exc.response.status_code not in {404, 410}:
                        with worker.session_factory() as db:
                            record_source_outcome(db, GIS, success=False, error=exc)
                            db.commit()
                        log.warning("Linked GIS request deferred (%s)", type(exc).__name__)
                        break
                    fetched[identity] = None
                except (TorgiGovClientError, ValueError):
                    log.warning("Linked GIS publication could not be verified")
                    fetched[identity] = None
            with worker.session_factory() as db:
                row = db.get(SourceLot, row_id, with_for_update=True)
                if row and row.is_active and not row.is_archived and target(row) == key:
                    changed += save(row, key, fetched[identity], datetime.now(timezone.utc))
                    db.commit()
    return changed
