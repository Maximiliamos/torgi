"""Preview a bounded stale-active review queue without fetching pages or writing data."""
import argparse
import json

from sqlalchemy import text

from bankrotai.db import SessionLocal
from bankrotai.services.stale_status_review import plan_stale_status_reviews


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument("--scan-limit", type=int, default=250)
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    with SessionLocal() as session:
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '5s'"))
        elif dialect == "sqlite":
            session.execute(text("PRAGMA query_only = ON"))
        else:
            raise RuntimeError("Unsupported database dialect for read-only review")
        try:
            result = plan_stale_status_reviews(session, **vars(args))
        finally:
            session.rollback()
            if dialect == "sqlite":
                session.execute(text("PRAGMA query_only = OFF"))
                session.rollback()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
