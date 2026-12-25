"""Bounded read-only lot canary of the licensed reserve, no GEO or map writes."""
from __future__ import annotations

import argparse
import json
import re
from sqlalchemy import select

from bankrotai.db import ProcessedLot, SessionLocal
from bankrotai.services import yandex_geocoder as provider
from bankrotai.services.geographic_source_identity import geographic_source_identity_condition
from bankrotai.services.map_lifecycle import active_map_condition
from bankrotai.services.geo_resilience import GeoProviderUnavailable


def probe_lots(ids: list[int]) -> dict:
    if not 1 <= len(ids) <= 10 or len(set(ids)) != len(ids) or any(i < 1 for i in ids):
        raise ValueError("Expected 1..10 distinct positive lot IDs")
    licensed = provider.policy()
    if licensed is None:
        return {"status": "disabled", "reason": "dedicated_key_and_storage_contract_required", "requested": len(ids), "calls": 0}
    lots = {}
    with SessionLocal() as session:
        for lot in session.scalars(select(ProcessedLot).where(
            ProcessedLot.id.in_(ids), ProcessedLot.duplicate_of_id.is_(None),
            active_map_condition(), geographic_source_identity_condition(),
            ProcessedLot.current_geo_lat.is_(None), ProcessedLot.current_geo_lon.is_(None),
        )):
            lots[lot.id] = (lot.category, lot.address, lot.region_name, lot.region_code,
                            lot.cadastral_number, lot.cadastral_numbers,
                            lot.title, lot.description)
    calls = accepted = 0
    outcomes: list[dict] = []
    for id in ids:
        lot = lots.get(id)
        if lot is None:
            outcomes.append({"lot_id": id, "reason": "current_source_or_unmapped_scope_unverified"})
            continue
        category, address, region, code, cad, alternatives, title, description = lot
        if cad or alternatives or re.search(r'(?<!\d)\d{1,2}:\d{1,2}:\d{3,9}:\d+(?!\d)', ' '.join(v for v in (title, description) if v)):
            outcomes.append({"lot_id": id, "reason": "cadastral_priority"})
            continue
        query, reason = provider.prepare_query(address, region, code, category)
        if query is None:
            outcomes.append({"lot_id": id, "reason": reason})
            continue
        try:
            calls += 1
            result, reason = provider.lookup(query, source_address=address, region_name=region,
                                             region_code=code, active_policy=licensed)
        except (provider.BudgetWait, GeoProviderUnavailable) as exc:
            outcomes.append({"lot_id": id, "reason": exc.category if isinstance(exc, GeoProviderUnavailable) else str(exc)})
            break
        if result is not None:
            accepted += 1
        outcomes.append({"lot_id": id, "reason": reason, "accepted": result is not None})
    return {"status": "canary", "requested": len(ids), "lookup_attempts": calls,
            "accepted": accepted, "outcomes": outcomes, "saved": 0}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lot-id", type=int, action="append", required=True)
    args = parser.parse_args()
    print(json.dumps(probe_lots(args.lot_id), ensure_ascii=False))

if __name__ == "__main__":
    main()
