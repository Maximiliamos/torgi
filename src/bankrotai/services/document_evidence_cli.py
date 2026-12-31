"""Read one explicitly authorized retained file. Report statuses, never raw values."""
import argparse
import json
from pathlib import Path

from sqlalchemy import text

from bankrotai.db import SessionLocal
from bankrotai.services.document_evidence import inspect_version
from bankrotai.services.lot_location_documents import MAX_BYTES


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version-id", type=int, required=True)
    parser.add_argument("--source-id", type=int, required=True)
    parser.add_argument("--source-system", required=True)
    parser.add_argument("--external-id", required=True)
    parser.add_argument("--local-file", type=Path, required=True)
    args = parser.parse_args()
    if not args.local_file.is_file() or args.local_file.stat().st_size > MAX_BYTES:
        raise SystemExit("Missing or oversized retained file")
    with args.local_file.open("rb") as handle:
        content = handle.read(MAX_BYTES + 1)
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        result = inspect_version(session, version_id=args.version_id,
                                 source_id=args.source_id, source_system=args.source_system,
                                 external_id=args.external_id, content=content)
        for finding in result.get("fields", {}).values():
            finding.pop("value", None)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
