"""Read-only partition counts and public offer format evidence. No DB/PII."""
import json
import re
import time
from collections import Counter
from uuid import UUID

import requests
from bs4 import BeautifulSoup

BASE = "https://fedresurs.ru/backend"
s = requests.Session()
s.headers.update({"User-Agent": "BankrotAI-catalogue-diagnostic/1.0", "Accept": "application/json", "Referer": "https://fedresurs.ru/biddings"})
calls = 0
started = time.monotonic()


def get(path, params=None):
    global calls
    if calls >= 135 or time.monotonic() - started > 390:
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
    first, total = page("biddings", {**active,"limit":15,"offset":0})
    regions = get("reference-book/regions")
    types = get("reference-book/bidding-types")
    results = []
    for entry in types:
        code = str(entry["code"])
        rows, found = page("biddings", {**active,"limit":15,"offset":0,"tradeType":code})
        results.append({"code":code,"name":entry.get("name"),"found":found,"types":dict(Counter(str(x.get("type")) for x in rows)),
                        "first_page":len(rows),"distinct_first":len({x["guid"] for x in rows})})
    print(json.dumps({"stage":"trade_type_partition","total":total,"types":results},ensure_ascii=True),flush=True)
    region_counts = []
    for entry in regions:
        code = str(entry["code"])
        rows, found = page("biddings", {**active,"limit":1,"offset":0,"regionCode":code})
        region_counts.append({"code":code,"found":found,"returned":len(rows)})
    print(json.dumps({"stage":"regions","count":len(region_counts),"sum":sum(x["found"] for x in region_counts),
                      "max":max(x["found"] for x in region_counts),"capped":[x["code"] for x in region_counts if x["found"]>=10000],
                      "counts":region_counts},ensure_ascii=True),flush=True)
    # Only output numeric tokens attached to time/price units and a structural
    # vocabulary, not arbitrary publication text or private identifiers.
    pattern = re.compile(r"\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}:\d{2}|\d+(?:[.,]\d+)?\s*(?:%|руб\.?|дн(?:ей|я)?|день|дня|час(?:ов|а)?|мин(?:ут)?)|(?:цен\w*|период\w*|сниж\w*|начальн\w*|минимальн\w*|отсеч\w*|кажд\w*|календар\w*|рабоч\w*|процент\w*|составля\w*|продолж\w*|начал\w*|оконча\w*|последующ\w*|предыдущ\w*)", re.I)
    for row in first[:4]:
        guid = str(UUID(row["guid"]))
        lots, _ = page("biddings/"+guid+"/lots", {"limit":15,"offset":0})
        for lot in lots:
            value = lot.get("priceReduction")
            if not isinstance(value,str): continue
            soup=BeautifulSoup(value,"html.parser")
            text=soup.get_text(" ",strip=True)
            print(json.dumps({"stage":"reduction_shape","procedure_guid":guid,"lot":lot["number"],
                              "status":(lot.get("status") or {}).get("code"),"length":len(text),
                              "tables":len(soup.find_all("table")),"tokens":pattern.findall(text)[:120]},ensure_ascii=True),flush=True)
    print(json.dumps({"stage":"summary","requests":calls,"elapsed_seconds":round(time.monotonic()-started,2),
                      "db_writes":0,"map_writes":0,"full_coverage":False}),flush=True)


try:
    main()
finally:
    s.close()
