"""Preview/apply normalization of saved EFRSB responses, with no network I/O."""
import argparse
import json
from pathlib import Path

from bankrotai.db import SessionLocal
from bankrotai.services.fedresurs_saved_repair import repair_saved_fedresurs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-plan-sha256")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.apply and not args.expected_plan_sha256:
        parser.error("--apply requires the reviewed --expected-plan-sha256")
    if args.output.exists():
        parser.error("output file already exists; preserve the previous report")
    with SessionLocal() as session:
        report = repair_saved_fedresurs(session, apply=args.apply,
            expected_plan_sha256=args.expected_plan_sha256)
        # Preserve evidence before committing. A failed write rolls back edits.
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
        session.commit()
    print(json.dumps({key:value for key,value in report.items() if key != "items"},ensure_ascii=False))


if __name__ == "__main__":
    main()
