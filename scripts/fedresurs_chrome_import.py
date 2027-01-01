"""Transfer completed procedure snapshots to the standard worker. Dry run by default."""

import argparse
import json
from pathlib import Path
import sqlite3, time
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument("database", type=Path)
parser.add_argument("--approved-at", required=True)
parser.add_argument("--apply", action="store_true")
parser.add_argument("--watch", action="store_true")
parser.add_argument("--geo-only", action="store_true")
parser.add_argument("--after-row", type=int, default=0)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
code = "\n".join(
    p.read_text(encoding="utf-8-sig")
    for p in (
        root / "src/bankrotai/connectors/registry/fedresurs_chrome.py",
        root / "scripts/fedresurs_chrome_ingest.py",
    )
)


def start_geo(root):
    worker_code = "\n".join(
        p.read_text(encoding="utf-8-sig")
        for p in (
            root / "src/bankrotai/connectors/registry/fedresurs_chrome.py",
            root / "scripts/fedresurs_chrome_geo.py",
        )
    )
    with args.database.with_name("geo.log").open("ab") as log:
        return subprocess.Popen(
            ["docker", "exec", "bankrotai-home-geocoding-worker", "python", "-u", "-c", worker_code],
            stdout=log,
            stderr=subprocess.STDOUT,
        )


geo = None
if args.geo_only:
    raise SystemExit(start_geo(root).wait())

cursor = args.after_row
last_change = time.monotonic()
while True:
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        records = db.execute(
            """
            select q.rowid,q.guid,number,c.stamp,c.data,l.data from queue q
            join pages c on q.guid=c.guid and c.kind='card'
            left join pages l on q.guid=l.guid and l.kind='lots'
            where done and q.rowid>? order by q.rowid limit 150""",
            (cursor,),
        ).fetchall()
        event = json.loads(db.execute("select event from events order by rowid desc limit 1").fetchone()[0])
        if "stop" in event or "error" in event:
            raise SystemExit("Collection stopped, review before import")
    age = time.monotonic() - last_change
    if not records or (args.watch and cursor != args.after_row and len(records) < 120 and age < 600):
        if not args.watch or age > 1800:
            break
        time.sleep(30)
        continue
    pages = [
        dict(guid=g, number=n, stamp=s, card=json.loads(c), lots=json.loads(l) if l else None)
        for _, g, n, s, c, l in records
    ]
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "through", records[-1][0], flush=True)
    result = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "-e",
            "FEDRESURS_AUTOMATIC_ACCESS_APPROVED_AT=" + args.approved_at,
            "bankrotai-home-ingestion-worker",
            "python",
            "-c",
            code,
        ],
        input=json.dumps(dict(pages=pages, apply=args.apply)).encode(),
        timeout=300,
    )
    if result.returncode == 75 and args.watch:
        time.sleep(30 if age < 1200 else 90)
        continue
    if result.returncode:
        raise SystemExit(f"Worker exited with status {result.returncode} after row {cursor}")
    if args.apply and (geo is None or geo.poll() is not None):
        geo = start_geo(root)
    cursor = records[-1][0]
    last_change = time.monotonic()
