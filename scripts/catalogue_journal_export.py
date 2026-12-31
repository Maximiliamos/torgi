"""Export minimal catalogue journal receipts. PostgreSQL read-only snapshot; no source calls."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any

from sqlalchemy import select, text

from bankrotai.connectors.registry import connector_registry
from bankrotai.db import LotSyncSourceRun, SalePage, SessionLocal
from bankrotai.services.sale_evidence import digest

EXCLUDED = {"fedresurs.ru", "tbankrot.ru"}
MAX_CHAIN_PARTS = 10
# A raw native identity may not be a normalized publication ID. Preserve its
# value only when it is a bounded public identifier; never export HTML or text.
SAFE_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,180}")
OUTCOMES = {"accepted", "duplicate", "user_excluded", "retry_detail", "quarantine",
            "excluded_share_or_heritage", "review"}


def safe_id(value: Any) -> str | None:
    if isinstance(value, (str, int)) and SAFE_ID.fullmatch(str(value)) and "://" not in str(value):
        return str(value)
    return None


def token(value: Any) -> str | None:
    """Opaque equality token, not the actual cursor/filter (may contain parameters)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest() if value is not None else None


def safe_outcome(value: Any) -> str:
    if isinstance(value, str) and (value in OUTCOMES or (value.startswith("explicit_") and SAFE_ID.fullmatch(value))
                                   or value in {"share_or_heritage", "rental"}):
        return value
    return "other_or_unknown"


def subpage_receipt(data: dict) -> dict:
    # Native page manifests are independent from a journal batch's ordinal.
    return {"scope": token((data.get("group"), data.get("category"))),
            "requested": data.get("requested") if isinstance(data.get("requested"), int) else None,
            "observed_zero": data.get("observed_zero") if isinstance(data.get("observed_zero"), int) else None,
            "signature": token(data.get("signature")), "repair": data.get("repair") is True,
            "pagination": data.get("pagination") if data.get("pagination") in {"more", "next", "terminal", "end", "unknown"} else "unknown",
            "raw_ids": [safe_id(v) for v in data.get("ids") or []],
            "count_proof_issue": bool(data.get("count_proof_issue")),
            "boundary_overlap": data.get("boundary_overlap") is True}


def page_receipt(page: SalePage) -> dict:
    data = page.evidence or {}
    rows = data.get("rows") or []
    return {"ordinal": page.ordinal, "observed_at": page.observed_at.isoformat() + "Z",
        "cursor": token(data.get("cursor")), "next": token(data.get("next")),
        "scope": token(data.get("scope")), "filter": token(data.get("filter")),
        "signature": token(data.get("signature")), "body_sha256": token(data.get("body_sha256")),
        "pagination": data.get("pagination") if data.get("pagination") in {"more", "next", "terminal", "end", "unknown"} else "unknown",
        "quarantine": bool(data.get("quarantine")), "checkpoint_sha256": data.get("checkpoint_sha256"),
        "subpages": [subpage_receipt(v) for v in data.get("subpages") or [] if isinstance(v, dict)],
        "raw_ids": [safe_id(v) for v in data.get("raw_ids") or []],
        "rows": [{"id": safe_id(r.get("id")), "outcome": safe_outcome(r.get("outcome"))}
                 for r in rows if isinstance(r, dict)],
        "reused": [safe_id(v) for v in data.get("reused") or []]}


def export(session):
    # A missing receipt is unknown, never zero catalogue items.
    for source in sorted(set(connector_registry.source_ids()) - EXCLUDED):
        run = session.scalar(select(LotSyncSourceRun).where(LotSyncSourceRun.source_system == source,
            LotSyncSourceRun.checkpoint_json["full_walk_requested"].as_boolean().is_(True))
            .order_by(LotSyncSourceRun.id.desc()).limit(1))
        parts = []
        seen = set()
        while run is not None and run.sync_run_id not in seen and len(parts) < MAX_CHAIN_PARTS:
            seen.add(run.sync_run_id)
            cp = run.checkpoint_json or {}
            parent_id = cp.get("resumed_from_run_id")
            pages = session.scalars(select(SalePage).where(SalePage.source == source, SalePage.run_id == run.sync_run_id)
                                    .order_by(SalePage.ordinal).execution_options(yield_per=20))
            parts.append({"run": run.sync_run_id, "status": run.status,
                "started_at": run.started_at.isoformat() + "Z" if run.started_at else None,
                "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None,
                "pages_scanned": run.pages_scanned, "items_failed": run.items_failed,
                "filter": token(cp.get("filter_signature")), "parent_run": parent_id,
                "resume_cursor": token(cp.get("resume_cursor")), "catalogue_end_reached": cp.get("catalogue_end_reached") is True,
                "review_pending": bool(cp.get("review_pending")), "quarantine": bool(cp.get("quarantined_records")),
                "checkpoint_sha256": digest(cp["connector_checkpoint"]) if isinstance(cp.get("connector_checkpoint"), dict) else None,
                "pages": [page_receipt(page) for page in pages]})
            if not parent_id:
                break
            run = session.scalar(select(LotSyncSourceRun).where(LotSyncSourceRun.source_system == source,
                                                                LotSyncSourceRun.sync_run_id == parent_id))
        yield {"source": source, "parts": list(reversed(parts))}


def main():
    with SessionLocal() as session:
        if session.get_bind().dialect.name != "postgresql":
            raise RuntimeError("Journal export requires PostgreSQL read-only snapshot")
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '45s'"))
        captured_at = session.scalar(text("SELECT transaction_timestamp()"))
        print(json.dumps({"kind": "journal_manifest", "captured_at": captured_at.astimezone(timezone.utc).isoformat()}))
        for record in export(session):
            print(json.dumps(record, ensure_ascii=True, separators=(",", ":")))
        print(json.dumps({"kind": "journal_end", "captured_at": captured_at.astimezone(timezone.utc).isoformat()}))


if __name__ == "__main__":
    main()
