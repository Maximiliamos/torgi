"""Read-only exact-ID bundle object evidence canary; local confidential output."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from sqlalchemy import text

from bankrotai.db import SessionLocal
from bankrotai.services.geo_bundle_asset_canary import selected_asset_canaries


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lot_ids", nargs="+", type=int)
    parser.add_argument("--receipts", type=Path, help="Local trusted NSPD receipt map keyed by exact cadastre")
    args = parser.parse_args()
    receipts = {}
    if args.receipts:
        if args.receipts.stat().st_size > 100_000_000:
            raise ValueError("Receipt file too large")
        receipts = json.loads(args.receipts.read_text(encoding="utf-8-sig"))
        if not isinstance(receipts, dict) or len(receipts) > 40:
            raise ValueError("Expected a bounded receipt map")
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        result = selected_asset_canaries(session, args.lot_ids, receipts, now=datetime.now(timezone.utc))
        print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
