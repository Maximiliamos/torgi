"""Single-flight production gate for an explicitly requested Chrome run on Windows."""

import sys

from redis import Redis
from sqlalchemy import select

from bankrotai.core import get_settings
from bankrotai.db import AppSetting, SessionLocal
from bankrotai.services.fedresurs_access import SOURCE, automatic_access_error
from bankrotai.services.fedresurs_request_budget import wait_for_request
from bankrotai.services.map_auction_dates import source_global_network_blocks
from bankrotai.services.source_resilience import record_source_outcome


def main():
    client = Redis.from_url(get_settings().redis_url, socket_timeout=5)
    lock = client.lock("bankrotai:fedresurs:chrome:owner", timeout=180, blocking=False)
    if not lock.acquire():
        raise RuntimeError("Another Chrome run is active")
    try:
        initial = None
        for line in sys.stdin:
            op = line.strip()
            lock.reacquire()
            with SessionLocal() as db:
                if op in {"401", "403", "429", "451", "challenge"}:
                    message = "Fedresurs HTTP " + op if op.isdigit() else "Fedresurs access_limited: challenge"
                    record_source_outcome(db, SOURCE, success=False, error=message)
                    db.commit()
                    print("STOP", flush=True)
                    break
                error = automatic_access_error(db)
                if error or source_global_network_blocks(db):
                    raise RuntimeError(error or "Network circuit open")
                # One manual browser pass while the HTTP scheduler stays paused.
                flags = dict(
                    db.execute(
                        select(AppSetting.key, AppSetting.value).where(
                            AppSetting.key.in_(
                                ("catalogue_paused", "catalogue_discovery_paused", "source_paused:" + SOURCE)
                            )
                        )
                    ).all()
                )
                if flags.get("source_paused:" + SOURCE) != "true" or any(
                    flags.get(k, "false").lower() not in ("0", "false", "off")
                    for k in ("catalogue_paused", "catalogue_discovery_paused")
                ):
                    raise RuntimeError("Scheduler state changed or global pause")
                if initial is None:
                    initial = flags
                if initial != flags or op != "next":
                    raise RuntimeError("Invalid run state")
            wait_for_request(2.1)
            print("OK", flush=True)
    finally:
        if lock.owned():
            lock.release()


if __name__ == "__main__":
    main()
