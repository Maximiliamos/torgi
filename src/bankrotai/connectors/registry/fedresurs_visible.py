"""Read-only comparison of visible Chrome accessibility text with known EFRSB lots.

No navigation, session access, ingestion, or assertion that all lots are visible.
"""
import re

from bankrotai.connectors.registry.fedresurs_browser_demo import _guid, _period, _price
from bankrotai.connectors.registry.fedresurs_browser_production import _NUMBER
from bankrotai.connectors.registry.fedresurs_public import FedresursPublicError


def visible_prices(url: str, title: str, document: str, *, guid: str, number: str) -> dict:
    base = f"https://fedresurs.ru/biddings/{_guid(guid)}"
    listing = url == base + "/lots"
    heading = number + (". Лоты" if listing else "")
    if (url not in {base, base + "/lots"}
            or not _NUMBER.fullmatch(number)
            or title not in {heading + " – Федресурс", heading + " — Федресурс"}):
        raise FedresursPublicError("Chrome identity mismatch")
    lines = [" ".join(x.split()) for x in document.replace("\ufffc", "").splitlines() if x.strip()]
    starts = [(i, m[1]) for i, line in enumerate(lines)
              if (m := re.fullmatch(r"Лот №\s*([1-9][0-9]*)", line))]
    if not starts:
        raise FedresursPublicError("Chrome has no individual lots")
    header = lines[:starts[0][0]]
    periods = [_period(header[i + 1]) for i, x in enumerate(header[:-1]) if x == "Прием заявок"]
    totals = [int(m[1]) for x in header if (m := re.fullmatch(r"Найдено записей ([0-9]+)", x))]
    if listing and totals != [len(starts)]:
        raise FedresursPublicError("Chrome list incomplete or ambiguous")
    if not listing and (len(periods) != 1 or not periods[0]):
        raise FedresursPublicError("Missing or ambiguous application period")
    prices = {}
    for idx, (start, lot) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else len(lines)
        block = lines[start + 1:end]
        for marker in ("Вся информация", "Сообщения"):
            if marker in block:
                block = block[:block.index(marker)]
        values = [_price(block[i + 1]) for i, x in enumerate(block[:-1]) if x == "Начальная цена"]
        key = f"{guid}:{lot}"
        if key in prices or len(values) != 1 or not values[0]:
            raise FedresursPublicError("Missing or ambiguous visible start price")
        prices[key] = values[0]
    return {"start_prices": prices, "application_period": None if listing else periods[0],
            "visible_count_verified": listing, "complete": False, "writes": False}
