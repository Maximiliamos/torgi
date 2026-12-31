"""Exact-ID, read-only compound-lot review. Run only on an authorized database."""
import argparse
import json

from sqlalchemy import text

from bankrotai.db import SessionLocal
from bankrotai.services.geo_bundle_review import review_selected_bundle_lots


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lot_ids", type=int, nargs="+", help="1..100 exact processed lot IDs")
    args = parser.parse_args()
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        print(json.dumps(review_selected_bundle_lots(session, args.lot_ids), indent=2))


if __name__ == "__main__":
    main()
