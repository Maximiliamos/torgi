"""Run approved, rate-limited Chrome collection against public Fedresurs auctions."""

import argparse
import hmac
import json
import re
import sqlite3
import subprocess
import time
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.robotparser import RobotFileParser

import requests
from bankrotai.connectors.registry.fedresurs_browser_demo import _guid

BASE = "https://fedresurs.ru/biddings"
CAT = BASE + "?onlyAvailableToParticipate=true"


class Walk:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        create table if not exists queue(guid text primary key,number text,done integer default 0);
        create table if not exists pages(guid text,kind text,stamp text,data text,primary key(guid,kind));
        create table if not exists events(stamp text,event text);
        """)
        self.pending = deque()
        self.seen = set()
        self.more = True
        self.position = 0
        self.previous = 0
        self.current = None
        self.done = False
        self.started = False
        self.kind = "catalog"
        self.url = CAT

    def log(self, data):
        now = datetime.now(timezone.utc).isoformat()
        msg = json.dumps(data, ensure_ascii=False)
        self.db.execute("insert into events values (?,?)", (now, msg))
        self.db.commit()
        print(now, msg[:550], flush=True)

    def advance(self, doc):
        if not self.started:
            if doc != {"start": True}:
                raise ValueError("start required")
            self.started = True
            return
        if doc.get("url") != self.url:
            raise ValueError("unexpected URL")
        self.previous = 0
        if self.kind == "catalog":
            links = doc["links"]
            if not links or self.position + len(links) != doc["observed"]:
                raise ValueError("catalog did not advance")
            self.log(
                {k: doc.get(k) for k in ("observed", "total", "more", "checks", "title", "controls", "labels", "chain")}
            )
            for href, number in links:
                if not href.startswith("/biddings/") or not number or len(number) > 120:
                    raise ValueError("unexpected catalog identity")
                guid = _guid(href.removeprefix("/biddings/"))
                old = self.db.execute("select number,done from queue where guid=?", (guid,)).fetchone()
                if old and old[0] != number:
                    raise ValueError("identity changed")
                if guid not in self.seen and (not old or not old[1]):
                    self.pending.append((guid, number))
                self.seen.add(guid)
                self.db.execute("insert or ignore into queue(guid,number) values(?,?)", (guid, number))
            self.db.commit()
            self.more = doc["more"]
            self.position = doc["observed"]
        else:
            guid, number = self.current
            if not doc["title"].startswith(number) or not doc["lots"]:
                raise ValueError("unconfirmed procedure title")
            if self.kind == "lots" and doc["more"]:
                self.previous = doc["observed"]
                return
            self.db.execute(
                "insert or replace into pages values(?,?,?,?)",
                (guid, self.kind, datetime.now(timezone.utc).isoformat(), json.dumps(doc, ensure_ascii=False)),
            )
            self.log(
                {
                    "guid": guid,
                    "kind": self.kind,
                    "count": len(doc["lots"]),
                    "total": doc.get("total"),
                    "fields": list(doc["fields"]),
                    "descriptions": sum(bool(x["description"]) for x in doc["lots"]),
                }
            )
            if self.kind == "card" and doc.get("full"):
                if doc["full"] != "/biddings/" + guid + "/lots":
                    raise ValueError("lot link mismatch")
                self.kind = "lots"
                self.url += "/lots"
                return
            self.db.execute("update queue set done=1 where guid=?", (guid,))
            self.db.commit()
        if self.pending:
            self.current = self.pending.popleft()
            self.url = BASE + "/" + self.current[0]
            self.kind = "card"
        elif self.more:
            self.previous = self.position
            self.url = CAT
            self.kind = "catalog"
        else:
            self.done = True

    def report(self):
        num = self.db.execute("select count(*) from queue where done=1").fetchone()[0]
        return f"Найдено процедур {len(self.seen)}, обработано {num}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--approved-at", required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--extension", type=Path, required=True)
    args = parser.parse_args()
    args.dir.mkdir(exist_ok=True, parents=True)
    walk = Walk(args.dir / "walk.sqlite")
    config = (args.extension / "local.js").read_text()
    key = re.fullmatch(r'const localKey="([\w-]{40,60})";', config).group(1)
    policy = RobotFileParser()
    r = requests.get("https://fedresurs.ru/robots.txt", timeout=12, allow_redirects=False)
    if r.status_code != 200 or "user-agent:" not in r.text.lower():
        raise ValueError("Cannot verify robots")
    policy.parse(r.text.splitlines())
    gate_code = Path(__file__).with_name("fedresurs_chrome_gate.py").read_text(encoding="utf-8-sig")
    proc = subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            "-e",
            "FEDRESURS_AUTOMATIC_ACCESS_APPROVED_AT=" + args.approved_at,
            "bankrotai-home-ingestion-worker",
            "python",
            "-u",
            "-c",
            gate_code,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    def gate(op):
        proc.stdin.write(op + "\n")
        proc.stdin.flush()
        if proc.stdout.readline().strip() != ("OK" if op == "next" else "STOP"):
            raise RuntimeError("Access gate unavailable or closed")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.connection.settimeout(10)
            if (
                self.path != "/step"
                or self.headers.get("Host") != "127.0.0.1:18461"
                or not re.fullmatch("chrome-extension://[a-p]{32}", self.headers.get("Origin", ""))
                or not hmac.compare_digest(self.headers.get("X-BankrotAI", ""), key)
            ):
                self.send_error(403)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 8_000_000:
                    raise ValueError("invalid length")
                doc = json.loads(self.rfile.read(size))
                if doc.get("start") and walk.started:
                    self.send_error(409)
                    return
                if doc.get("error"):
                    walk.log(doc)
                    if doc.get("code") in (401, 403, 429, 451) or doc["error"] == "challenge":
                        gate(str(doc.get("code", "challenge")))
                    raise RuntimeError(doc["error"])
                walk.advance(doc)
                if not walk.done:
                    if not policy.can_fetch("*", walk.url):
                        raise RuntimeError("robots denied")
                    gate("next")
                report = walk.report()
            except Exception as exc:
                walk.done = True
                report = "Остановлено. " + str(exc)[:150]
                walk.log({"stop": report})
            payload = json.dumps(
                dict(done=walk.done, url=walk.url, kind=walk.kind, previous=walk.previous, report=report)
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    try:
        with HTTPServer(("127.0.0.1", 18461), Handler) as server:
            server.timeout = 2
            walk.log({"start": args.approved_at})
            while not walk.done and proc.poll() is None:
                server.handle_request()
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
        walk.db.close()


if __name__ == "__main__":
    main()
