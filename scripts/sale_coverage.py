"""Report, compare and operate the separate object work queue."""
import argparse
import asyncio
from contextlib import ExitStack
import json
from pathlib import Path

from sqlalchemy import text
from bankrotai.connectors.registry import connector_registry
from bankrotai.db import SessionLocal
from bankrotai.services.sale_audit import historical_candidates, seed_history, snapshot_pairs, survey
from bankrotai.services.sale_resolution import run_shadow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["report", "preview", "seed", "resolve", "snapshots"])
    parser.add_argument("--source", choices=connector_registry.source_ids())
    parser.add_argument("--limit", default=10, type=int)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--directory", type=Path)
    args = parser.parse_args()
    if args.mode != "report" and not args.source:
        parser.error("choose --source")
    if args.mode == "resolve":
        result = asyncio.run(run_shadow(SessionLocal, args.source, args.limit))
    else:
        with SessionLocal() as session:
            if args.mode != "seed":
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                else:
                    session.execute(text("BEGIN"))
            if args.mode == "report":
                reference = json.loads(args.reference.read_text(encoding="utf-8")) if args.reference else {}
                result = survey(session, reference)
            elif args.mode == "preview":
                for row in historical_candidates(session, args.source):
                    print(json.dumps(row, default=str, ensure_ascii=False))
                return
            elif args.mode == "seed":
                result = {"seeded": seed_history(session, args.source, args.limit)}
                session.commit()
            else:
                if not args.directory:
                    parser.error("choose a new --directory")
                args.directory.mkdir()
                with ExitStack() as stack:
                    files = [stack.enter_context((args.directory / name).open("x", encoding="utf-8"))
                             for name in ("old.jsonl", "new.jsonl")]
                    count = 0
                    for pair in snapshot_pairs(session, args.source):
                        for f, row in zip(files, pair, strict=True):
                            print(json.dumps(row), file=f)
                        count += 1
                    result = {"objects": count}
    print(json.dumps(result, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
