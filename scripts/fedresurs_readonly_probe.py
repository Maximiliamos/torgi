"""Read-only price reduction structure probe; no publication text or PII."""
import json
import re
import time

import requests
from bs4 import BeautifulSoup

BASE = "https://fedresurs.ru/backend"
GUIDS = (
    "9e34a4b1-fd18-4e98-b857-68a69f3307c5",
    "2a05a473-f706-42b1-867b-954cd4037854",
    "85547d5e-9925-464c-9c01-3955ec603ce8",
    "19725056-524e-4c56-b50e-949cf582e5f8",
)
pattern = re.compile(r"\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}:\d{2}|\d+(?:[.,]\d+)?\s*(?:%|руб\.?|дней|день|дня|час(?:ов|а)?|мин(?:ут)?)|(?:цен\w*|период\w*|сниж\w*|начальн\w*|минимальн\w*|отсеч\w*|кажд\w*|календар\w*|рабоч\w*|процент\w*|составля\w*|продолж\w*|начал\w*|оконча\w*|последующ\w*|предыдущ\w*)", re.I)
with requests.Session() as session:
    for guid in GUIDS:
        time.sleep(1)
        response = session.get(BASE + "/biddings/" + guid + "/lots",
                               params={"limit":15,"offset":0},
                               headers={"Accept":"application/json","Referer":"https://fedresurs.ru/biddings"},
                               timeout=(5,15),allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError("HTTP "+str(response.status_code))
        for lot in response.json()["pageData"]:
            value = lot.get("priceReduction")
            if not isinstance(value,str):
                continue
            soup = BeautifulSoup(value,"html.parser")
            content = soup.get_text(" ",strip=True)
            print(json.dumps({"stage":"reduction_shape","procedure_guid":guid,"lot":lot["number"],
                              "status":(lot.get("status") or {}).get("code"),"length":len(content),
                              "tables":len(soup.find_all("table")),"tokens":pattern.findall(content)[:120]},
                             ensure_ascii=True),flush=True)
print(json.dumps({"stage":"summary","db_writes":0,"map_writes":0}),flush=True)
