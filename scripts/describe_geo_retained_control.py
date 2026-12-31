"""Report descriptive agreement from exact retained control metadata and snapshots."""
import argparse
import json
from pathlib import Path

from bankrotai.services.geo_retained_control import describe_retained_control


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    parser.add_argument("snapshots", type=Path)
    args = parser.parse_args()
    if any(p.stat().st_size > 16 * 1024 * 1024 for p in (args.metadata,args.snapshots)):
        parser.error("control input exceeds 16 MiB")
    print(json.dumps(describe_retained_control(json.loads(args.metadata.read_text(encoding="utf-8")),
          json.loads(args.snapshots.read_text(encoding="utf-8"))),ensure_ascii=True))


if __name__ == "__main__":
    main()
