"""Read-only replay of a browser HAR with content. No HTTP, credentials or DB writes."""
import argparse
import base64
import json
from pathlib import Path

from bankrotai.connectors.etp_sources.electro_torgi import (
    HOST, LISTING_URL, parse_catalogue_page, parse_individual_lot, parse_procedure,
)
from bankrotai.connectors.etp_sources.electro_torgi_browser import _trusted_url
from bankrotai.services.electro_torgi_access import provider_response_failure


def replay(har: dict) -> dict:
    docs: dict[str, bytes] = {}
    for entry in har["log"]["entries"]:
        request = entry["request"]
        url = request["url"]
        if request["method"] != "GET" or not _trusted_url(url):
            continue
        response = entry["response"]
        status = response["status"]
        if status != 200:
            raise ValueError(f"HTTP {status} {url}")
        content = response["content"]
        raw = content.get("text", "")
        body = base64.b64decode(raw, validate=True) if content.get("encoding") == "base64" else raw.encode()
        refusal = provider_response_failure(status, body)
        if refusal or not body:
            raise ValueError(refusal or f"Missing browser content for {url}")
        if docs.setdefault(url, body) != body:
            raise ValueError(f"Conflicting browser snapshots for {url}")
    missing: list[str] = []
    lots: dict[str, dict] = {}
    seen: set[str] = set()
    page = 1
    while True:
        url = LISTING_URL if page == 1 else f"{LISTING_URL}&page={page}"
        if url not in docs:
            missing.append(url)
            break
        catalogue = parse_catalogue_page(docs[url], url=url, page=page)
        for observation in catalogue.procedures:
            detail = f"https://{HOST}{observation.identity}"
            if detail in seen:
                raise ValueError("Repeated procedure across catalogue pages")
            seen.add(detail)
            if detail not in docs:
                missing.append(detail)
                continue
            procedure = parse_procedure(docs[detail], url=detail, expected=observation)
            for item in procedure.lots:
                if item.url not in docs:
                    missing.append(item.url)
                    continue
                lot = parse_individual_lot(docs[item.url], url=item.url, procedure=procedure)
                if lot.external_id in lots:
                    raise ValueError("Repeated individual lot")
                lots[lot.external_id] = dict(url=item.url, price=lot.start_price, address=lot.address,
                                             cadastral=lot.cadastral_number,
                                             auction_at=lot.auction_at.isoformat() if lot.auction_at else None)
        if catalogue.terminal_proven:
            break
        if catalogue.next_page != page + 1:
            raise ValueError("Unverified pagination")
        page += 1
    return dict(verified_lots=lots, missing_documents=missing, safe_for_archival=False,
                complete_capture=bool(lots) and not missing)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("har", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(json.loads(args.har.read_text("utf-8-sig"))), indent=2))
