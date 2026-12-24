"""Bounded companion pass under the date worker lease. Never changes native clocks."""
import asyncio
from datetime import timedelta
import logging
import time

import requests
from sqlalchemy import select

from bankrotai.db import SourceLot
from bankrotai.services import direct_sale
from bankrotai.services.linked_timing import KEY, linked_observation, target

log = logging.getLogger(__name__)


def fetch_trade(url):
    from bankrotai.connectors.registry.cdtrf_public import checked_url, parse_detail
    from bankrotai.services.etp_cdtrf_canary import _http_get
    url, _ = checked_url(url)
    with requests.Session() as client:
        response = _http_get(client, url, accepts="text/html")
        return parse_detail(response.text, url)


def pending(rows, now):
    groups: dict[str, list[tuple]] = {"torgi.gov.ru": [], "cdtrf.ru": [], "vtb": []}
    cutoff = (now - timedelta(hours=12)).isoformat()
    for row in rows:
        raw = row.raw_data if isinstance(row.raw_data, dict) else {}
        url = direct_sale.vtb_url(raw)
        if (url and row.source_system not in {"fedresurs.ru", "tbankrot.ru"}
                and not (row.application_start_at or row.application_deadline or row.auction_at)):
            last_vtb = direct_sale.last_check(row, raw)
            # An empty item shell is not a verified method. Retry gaps without
            # repeatedly fetching cards with an already confirmed method.
            interval = timedelta(days=1) if last_vtb and raw[direct_sale.KEY].get("method") else timedelta(hours=1)
            if last_vtb and direct_sale.normalized(raw[direct_sale.KEY].get("method")) == "торги":
                if len(raw[direct_sale.KEY].get("schedule") or {}) < 3:
                    interval = timedelta(hours=1)
            if not last_vtb or now - last_vtb >= interval:
                groups["vtb"].append((last_vtb.isoformat() if last_vtb else "", False, -row.id,
                                      (row.source_system, row.external_id, url)))
        if row.source_system == "roseltorg.ru" and row.application_start_at is not None:
            continue
        key = target(row)
        if not key:
            continue
        if row.auction_at and row.application_start_at and row.application_deadline:
            continue
        if key[0] == "cdtrf.ru" and (row.auction_at or not row.application_deadline):
            continue
        last = row.raw_data.get(KEY)
        checked = str(last.get("checked") or "") if isinstance(last, dict) and last.get("url") == key[2] else ""
        from bankrotai.services.source_auction_facts import required_gap
        retry = (isinstance(last, dict) and checked < (now - timedelta(hours=1)).isoformat()
                 and (last.get("status") == "unconfirmed" or required_gap(row)))
        if checked < cutoff or retry:
            sealed = "закрытой формой представления предложений" in str(row.raw_data.get("trade_form")).casefold()
            groups[key[0]].append((checked, not sealed, -row.id, key))
    return {name: [(-n, k) for _, _, n, k in sorted(items)] for name, items in groups.items()}


def save(row, key, official, now):
    if not row or target(row) != key or row.is_archived:
        return False
    item = linked_observation(row, official, now) if official is not None else None
    old = row.raw_data.get(KEY)
    if not isinstance(old, dict):
        old = {}
    record = item or {"checked": now.isoformat(), "url": key[2], "status": "unconfirmed"}
    row.raw_data = {**row.raw_data, KEY: record}
    return {k: v for k, v in old.items() if k != "checked"} != {
        k: v for k, v in record.items() if k != "checked"} and bool(item or old.get("external_id"))


def reconcile_gis(factory, entries, now, missing=None):
    changed = 0
    for offset in range(0, len(entries), 100):
        batch = dict(entries[offset:offset + 100])
        with factory() as session:
            officials = {r.external_id: r for r in session.scalars(select(SourceLot).where(
                SourceLot.source_system == "torgi.gov.ru",
                SourceLot.external_id.in_([key[1] for key in batch.values()])))}
            for row in session.scalars(select(SourceLot).where(SourceLot.id.in_(list(batch))).with_for_update()):
                key = batch[row.id]
                if missing is not None and key[1] not in officials:
                    # Preserve any still-valid proof while awaiting a network slot.
                    # Unattempted links must remain eligible on the next wave.
                    if not row.is_archived and row.is_active and target(row) == key:
                        missing.append((row.id, key))
                    continue
                changed += save(row, key, officials.get(key[1]), now)
            session.commit()
    return changed


async def refresh_links(worker, run_id, groups, now, access_error):
    updated = 0
    missing: list[tuple] = []
    for offset in range(0, min(len(groups["torgi.gov.ru"]), worker.limit_per_source), 100):
        if time.monotonic() >= worker.deadline:
            break
        worker._raise_if_stalled(run_id)
        batch = groups["torgi.gov.ru"][offset:min(offset + 100, worker.limit_per_source)]
        updated += reconcile_gis(worker.session_factory, batch, now, missing)
    if missing:
        from bankrotai.services.linked_gis_detail import refresh_missing
        updated += await refresh_missing(worker, run_id, missing, access_error, save)
    budget_end = min(worker.deadline - 26, time.monotonic() + 90)
    for i, (row_id, key) in enumerate(groups["cdtrf.ru"][:min(40, worker.limit_per_source)]):
        if time.monotonic() >= budget_end:
            break
        if i:
            await asyncio.sleep(max(1, worker.interval))
        worker._raise_if_stalled(run_id)
        with worker.session_factory() as session:
            if access_error(session, "cdtrf.ru"):
                break
        try:
            trade = await worker._await_with_lease_heartbeat(run_id, asyncio.to_thread(fetch_trade, key[2]))
        except requests.RequestException as exc:
            log.warning("Linked CDTRF request failed (%s)", type(exc).__name__)
            break
        except ValueError as exc:
            response = getattr(exc, "response", None)
            if response is not None and response.status_code not in (404, 410):
                log.warning("Linked CDTRF request deferred (%s)", response.status_code)
                break
            trade = None
        with worker.session_factory() as session:
            row = session.get(SourceLot, row_id, with_for_update=True)
            try:
                updated += save(row, key, trade, now)
            except ValueError:
                updated += save(row, key, None, now)
            session.commit()
    return updated + await refresh_methods(worker, run_id, groups.get("vtb", []), access_error)


async def refresh_methods(worker, run_id, entries, access_error):
    from datetime import datetime, timezone
    changed = 0
    stop = min(worker.deadline - 20, time.monotonic() + 120)
    for i, (row_id, (source, external_id, url)) in enumerate(entries[:min(50, worker.limit_per_source)]):
        if i:
            await asyncio.sleep(max(2, worker.interval))
        if time.monotonic() >= stop:
            break
        worker._raise_if_stalled(run_id)
        with worker.session_factory() as session:
            if access_error(session, source):
                break
        try:
            method, schedule = await worker._await_with_lease_heartbeat(run_id, asyncio.to_thread(direct_sale.fetch_method, url))
        except requests.RequestException as exc:
            log.warning("VTB sale method deferred (%s)", type(exc).__name__)
            break
        with worker.session_factory() as session:
            row = session.get(SourceLot, row_id, with_for_update=True)
            if (not row or row.is_archived or not row.is_active or row.source_system != source
                    or row.external_id != external_id or direct_sale.vtb_url(row.raw_data or {}) != url):
                continue
            record = {"source": source, "external_id": external_id, "url": url, "method": method, "schedule": schedule,
                      "checked": datetime.now(timezone.utc).isoformat()}
            row.raw_data = {**row.raw_data, direct_sale.KEY: record}
            session.commit()
            changed += int(bool(method))
    return changed
