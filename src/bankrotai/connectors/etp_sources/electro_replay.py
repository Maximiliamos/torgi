"""Read-only replay of a browser HAR with content. No HTTP, credentials or DB writes."""
import argparse
import base64
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from bankrotai.connectors.etp_sources.electro_torgi import (
    HOST, LISTING_URL, _filtered_page, parse_catalogue_page, parse_individual_lot, parse_procedure,
)
from bankrotai.connectors.etp_sources.electro_torgi_browser import _trusted_url
from bankrotai.services.electro_torgi_access import provider_response_failure


def replay(har: dict) -> dict:
    docs: dict[str, bytes] = {}
    for entry in har["log"]["entries"]:
        request = entry["request"]
        url = request["url"]
        # Browsers may reorder fields or explicitly include page=1.
        number = parse_qs(urlsplit(url).query).get("page", ["1"])[0]
        if re.fullmatch(r"[1-9][0-9]{0,8}", number) and _filtered_page(url, int(number)):
            url = LISTING_URL if number == "1" else f"{LISTING_URL}&page={number}"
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


def replay_sberbank(har: dict) -> dict:
    """Validate captured JSON POST pages. Never send or persist HAR headers."""
    from bankrotai.connectors.etp_sources.sberbank_ast_contract import (
        API_URL, build_catalogue_request, parse_catalogue_page as parse_page,
    )
    pages: dict[int, bytes] = {}
    for entry in har["log"]["entries"]:
        request = entry["request"]
        if request["method"] != "POST" or request["url"] != API_URL:
            continue
        payload = json.loads(request["postData"]["text"])
        if not isinstance(payload, dict) or payload.get("windowCode") != "/ESGoodsList":
            continue
        index = re.search(r"<pagenum>([0-9]{1,8})</pagenum>", str(payload.get("filterBody")))
        if not index:
            continue
        page = int(index[1]) + 1
        if payload != build_catalogue_request(page)[1]:
            continue
        response = entry["response"]
        if response["status"] != 200:
            raise ValueError("Sberbank catalogue unavailable")
        content = response["content"]
        raw = content["text"]
        body = base64.b64decode(raw, validate=True) if content.get("encoding") == "base64" else raw.encode()
        if pages.setdefault(page, body) != body:
            raise ValueError("Conflicting Sberbank snapshots")
    lots: dict[str, dict] = {}
    total = None
    for page, body in sorted(pages.items()):
        parsed = parse_page(json.loads(body), page=page)
        if total is not None and total != parsed.api_total_reported:
            raise ValueError("Sberbank catalogue changed during capture")
        total = parsed.api_total_reported
        for lot in parsed.lots:
            if lot.external_id in lots:
                raise ValueError("Repeated Sberbank lot")
            lots[lot.external_id] = dict(price=lot.start_price, cadastral=lot.cadastral_number,
                                         auction_at=lot.auction_at.isoformat() if lot.auction_at else None)
    if not pages:
        raise ValueError("No matching Sberbank bankruptcy catalogue POST")
    return dict(catalogue_lots=lots, captured_pages=sorted(pages), safe_for_archival=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("har", type=Path)
    parser.add_argument("--sberbank", action="store_true")
    args = parser.parse_args()
    reader = replay_sberbank if args.sberbank else replay
    print(json.dumps(reader(json.loads(args.har.read_text("utf-8-sig"))), indent=2))
