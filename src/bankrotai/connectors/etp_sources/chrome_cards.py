"""Read one saved Chrome GoodsView or an Electro lot with its parent procedure. No network or DB."""
from __future__ import annotations

import json
import sys
from email import message_from_bytes, policy
from email.message import Message
from pathlib import Path

from bankrotai.connectors.etp_sources import electro_torgi, sberbank_ast_contract
from bankrotai.services.electro_torgi_verification import is_verification_document


def read_snapshot(path: Path) -> tuple[str, str]:
    limit = 32 * 1024 * 1024
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Chrome archive exceeds 32 MiB")
    message = message_from_bytes(data, policy=policy.default)
    url = str(message.get("Snapshot-Content-Location", "")).strip()
    parts = message.get_payload()
    if not url or not isinstance(parts, list) or not parts:
        raise ValueError("Expected Chrome MHTML")
    root = parts[0]
    if not isinstance(root, Message):
        raise ValueError("Invalid MIME root")
    if root.get_content_type() != "text/html" or str(root.get("Content-Location", "")).strip() != url:
        raise ValueError("Chrome main document URL mismatch")
    body = root.get_payload(decode=True)
    if not isinstance(body, bytes) or is_verification_document(body):
        raise ValueError("Missing HTML or verification page")
    return url, body.decode("utf-8")


def replay(paths: list[Path]) -> list[dict]:
    pages = dict(read_snapshot(path) for path in paths)
    if len(pages) != len(paths):
        raise ValueError("Duplicate snapshot URL")
    return parse_pages(pages)


def parse_pages(pages: dict[str, str]) -> list[dict]:
    rows = []
    for url, html in pages.items():
        if url.startswith(f"https://{electro_torgi.HOST}/"):
            parent, separator, _ = url.partition("/lots/")
            if not separator:
                continue
            if parent not in pages:
                raise ValueError("Save the parent procedure too")
            procedure = electro_torgi.parse_procedure(pages[parent], url=parent)
            lot = electro_torgi.parse_individual_lot(html, url=url, procedure=procedure)
        else:
            key, _ = sberbank_ast_contract.verify_goodsview_url(url)
            lot = sberbank_ast_contract.parse_detail(html, detail_url=url, external_id=key)
        rows.append({field: getattr(lot, field) for field in (
            "external_id", "lot_url", "title", "start_price", "current_price", "auction_status",
            "application_deadline", "auction_at", "cadastral_number", "address",
        )})
    if not rows:
        raise ValueError("No individual Chrome lot snapshot")
    return rows


if __name__ == "__main__":
    if sys.argv[1:] == ["--stdin"]:
        pages = json.load(sys.stdin)
        if not isinstance(pages, dict) or len(pages) not in (1, 2):
            raise ValueError("Expected one lot and optional parent")
        rows = parse_pages(pages)
        if len(rows) != 1:
            raise ValueError("Expected one individual lot")
    else:
        rows = replay([Path(arg) for arg in sys.argv[1:]])
    print(json.dumps({"safe_for_archival": False, "lots": rows},
                     default=str, ensure_ascii=False, indent=2))
