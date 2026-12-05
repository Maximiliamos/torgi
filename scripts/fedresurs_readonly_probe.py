"""Bounded first-party Fedresurs probe: public GET only; no DB, no secrets."""
import json
import time
from collections import Counter
from uuid import UUID

import requests

BASE = "https://fedresurs.ru/backend"
s = requests.Session()
s.headers.update({"User-Agent": "BankrotAI-catalogue-diagnostic/1.0", "Accept": "application/json", "Referer": "https://fedresurs.ru/biddings"})
calls = 0
started = time.monotonic()


def get(path, params=None):
    global calls
    if calls >= 32 or time.monotonic() - started > 240:
        raise RuntimeError("probe request or time budget exhausted")
    time.sleep(1)
    calls += 1
    response = s.get(BASE + "/" + path, params=params, timeout=(5, 15), allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError("HTTP " + str(response.status_code))
    return response.json()


def page(path, params):
    body = get(path, params)
    assert isinstance(body, dict) and isinstance(body.get("pageData"), list)
    assert type(body.get("found")) is int and body["found"] >= 0
    return body["pageData"], body["found"]


def main():
    active = {"onlyAvailableToParticipate": "true"}
    rows, total = page("biddings", {**active, "limit": 15, "offset": 0})
    rows2, total2 = page("biddings", {**active, "limit": 15, "offset": 15})
    ids1 = {str(UUID(row["guid"])) for row in rows}
    ids2 = {str(UUID(row["guid"])) for row in rows2}
    print(json.dumps({"stage":"catalogue", "found":total, "found_second":total2,
                      "page1":len(rows), "page2":len(rows2), "overlap":len(ids1 & ids2),
                      "within_page_duplicates":len(rows)+len(rows2)-len(ids1)-len(ids2)}), flush=True)
    regions = get("reference-book/regions")
    print(json.dumps({"stage":"regions","count":len(regions),"unique_codes":len({str(row["code"]) for row in regions})}), flush=True)
    pledged, pledged_count = page("pledged-subjects", {**active, "limit":15,"offset":0})
    print(json.dumps({"stage":"pledged","found":pledged_count,"rows":len(pledged),
                      "fields":sorted({key for row in pledged for key in row}),
                      "pledge_fields":sorted({key for row in pledged for key in (row.get("pledge") or {})})}), flush=True)
    types = Counter()
    statuses = Counter()
    categories = Counter()
    prices = Counter()
    fields = Counter()
    examples = []
    for row in (rows+rows2)[:8]:
        guid = str(UUID(row["guid"]))
        card = get("biddings/"+guid)
        lots, count = page("biddings/"+guid+"/lots", {"limit":15,"offset":0})
        code = (card.get("type") or {}).get("code","unknown")
        types[code] += 1
        for lot in lots:
            statuses[(lot.get("status") or {}).get("code","unknown")] += 1
            fields.update(lot.keys())
            categories.update(str(x) for x in lot.get("classifiers",[]) if isinstance(x,str))
            if code == "PublicOffer":
                reduction = lot.get("priceReduction")
                prices[type(reduction).__name__] += 1
                prices["nonempty_reduction"] += bool(reduction)
                prices["currentPrice_present"] += lot.get("currentPrice") is not None
        examples.append({"procedure_guid":guid,"type":code,"found_lots":count,"first_page_lots":len(lots),
                         "card_fields":sorted(card.keys())})
    print(json.dumps({"stage":"details","types":types,"statuses":statuses,"lot_fields":fields,
                      "classifiers":categories,"public_offer_price_evidence":prices,
                      "samples":examples},ensure_ascii=True),flush=True)
    print(json.dumps({"stage":"summary","requests":calls,"elapsed_seconds":round(time.monotonic()-started,2),
                      "db_writes":0,"map_writes":0,"full_coverage":False}),flush=True)


try:
    main()
finally:
    s.close()
