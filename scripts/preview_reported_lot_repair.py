"""Preview an exact report cohort with matching candidate code and an explicitly selected DB."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from bankrotai.services.reported_lot_repair import repair_reported_lots


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--first-report", type=int, required=True)
    parser.add_argument("--last-report", type=int, required=True)
    db = parser.add_mutually_exclusive_group(required=True)
    db.add_argument("--sqlite-copy", type=Path, help="Existing isolated copy, opened read-only")
    db.add_argument("--postgres-env", action="store_true",
                    help="Use independently approved read-only role in TORGI_PREVIEW_DATABASE_URL")
    args = parser.parse_args()
    if not 1 <= args.first_report <= args.last_report:
        parser.error("Expected an ascending positive report range")
    evidence = json.loads(args.evidence.read_text(encoding="utf-8-sig"))["items"]
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 100:
        parser.error("Evidence must contain 1..100 exact lot items")
    if args.sqlite_copy is not None:
        if not args.sqlite_copy.is_file():
            parser.error("Existing SQLite copy required")
        url = URL.create("sqlite+pysqlite", database=args.sqlite_copy.resolve().as_uri(),
                         query={"mode": "ro", "uri": "true"})
    else:
        value = os.environ.get("TORGI_PREVIEW_DATABASE_URL")
        if not value:
            parser.error("TORGI_PREVIEW_DATABASE_URL is required (no default database)")
        try:
            url = make_url(value)
        except SQLAlchemyError:
            parser.error("Invalid PostgreSQL connection configuration")
        if url.get_backend_name() != "postgresql":
            parser.error("TORGI_PREVIEW_DATABASE_URL must identify PostgreSQL")
    engine = create_engine(url, poolclass=NullPool)
    try:
        with Session(engine) as session:
            if args.sqlite_copy is not None:
                session.execute(text("PRAGMA query_only = ON"))
            else:
                session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                session.execute(text("SET LOCAL statement_timeout = '5s'"))
            result = repair_reported_lots(session, evidence=evidence, first_report=args.first_report,
                                          last_report=args.last_report)
            session.rollback()
    except SQLAlchemyError as exc:
        # Database driver errors can include the DSN or credentials.
        parser.exit(1, f"Read-only preview failed ({type(exc).__name__}); verify the role and schema.\n")
    finally:
        engine.dispose()
    print(json.dumps(result, ensure_ascii=True, default=str))


if __name__ == "__main__":
    main()
