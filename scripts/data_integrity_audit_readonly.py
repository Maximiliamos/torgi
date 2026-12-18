"""Run the data-integrity audit with database-level read-only protection.

Examples:
  python scripts/data_integrity_audit_readonly.py
  python scripts/data_integrity_audit_readonly.py --batch-size 250 --sample-limit 50
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from sqlalchemy import text

from bankrotai.db import SessionLocal
from bankrotai.services.data_integrity_audit import audit_data_integrity
from bankrotai.services.data_quality_kpi import current_data_quality_kpi


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=250)
    parser.add_argument("--sample-limit", type=int, default=100)
    parser.add_argument("--include-quality", action="store_true")
    parser.add_argument("--include-report-signals", action="store_true")
    return parser.parse_args()


def run(*, batch_size: int = 250, sample_limit: int = 100, include_quality: bool = False,
        include_report_signals: bool = False) -> dict[str, Any]:
    with SessionLocal() as session:
        dialect = session.get_bind().dialect.name
        sqlite_guard = False
        if dialect == "postgresql":
            # Must be the first statement in the transaction.
            session.execute(text("SET TRANSACTION READ ONLY"))
        elif dialect == "sqlite":
            session.execute(text("PRAGMA query_only = ON"))
            sqlite_guard = True
        else:
            raise RuntimeError(f"Unsupported database dialect for read-only audit: {dialect}")
        try:
            report = audit_data_integrity(
                session,
                batch_size=batch_size,
                sample_limit=sample_limit,
                report_signals=include_report_signals,
            )
            if include_quality:
                report["data_quality"] = current_data_quality_kpi(session)
            session.rollback()
            return report
        finally:
            if sqlite_guard:
                session.rollback()
                session.execute(text("PRAGMA query_only = OFF"))
                session.rollback()


if __name__ == "__main__":
    try:
        args = parse_args()
        print(json.dumps(
            run(batch_size=args.batch_size, sample_limit=args.sample_limit, include_quality=args.include_quality,
                include_report_signals=args.include_report_signals),
            ensure_ascii=False,
            separators=(",", ":"),
        ))
    except Exception as exc:
        print(json.dumps({
            "report": "data_integrity_audit",
            "error_type": type(exc).__name__,
            "database_writes": 0,
        }), file=sys.stderr)
        raise SystemExit(1) from None
