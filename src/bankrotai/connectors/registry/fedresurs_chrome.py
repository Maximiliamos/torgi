"""Normalize browser evidence without asserting national coverage."""

from datetime import datetime
import re

from bankrotai.business_time import MOSCOW
from bankrotai.connectors.registry.fedresurs_browser_demo import _guid, _period, _price
from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
from bankrotai.services.real_estate_filter import is_sale_real_estate_lot

BASE = "https://fedresurs.ru/biddings/"
STATES = {
    "Объявлены торги": "BiddingDeclared",
    "Открыт прием заявок": "ApplicationSessionStarted",
    "Открыт приём заявок": "ApplicationSessionStarted",
    "Торги начались": "BiddingStarted",
}
FORMS = {
    "Открытый аукцион",
    "Закрытый аукцион",
    "Публичное предложение",
    "Закрытое публичное предложение",
    "Открытый конкурс",
    "Закрытый конкурс",
}


def trade_period(text):
    period = _period(text)
    if period:
        return period
    match = re.fullmatch(r"(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}) [—–-] нет данных", text)
    if match:
        return {"startDate": datetime.strptime(match[1], "%d.%m.%Y %H:%M").isoformat()}
    return {}


def rows_by_number(doc):
    values = {}
    for entry in doc["lots"]:
        match = re.fullmatch(r"Лот №\s*([1-9][0-9]*)", entry["label"])
        if not match or int(match[1]) in values:
            raise ValueError("ambiguous_lot_number")
        values[int(match[1])] = entry
    if not values:
        raise ValueError("empty_lots")
    return values


def repeated_asset_address(primary):
    """Two independent asset labels must end at the same complete house number."""
    if len(re.findall(r"\bадрес\w*", primary, re.I)) != 2 or re.search(
        r"организатор|офис|контакт|вблизи|примерно|квартира|документ|заявок|почтовый адрес(?! ориентира)", primary, re.I
    ):
        return None
    pattern = (
        r"\b(?:по адресу|адрес(?: ориентира| \(местонахождение\))?)\s*[:–-]?\s*"
        r"([^:;\n]{15,180}?[,.]\s*(?:д\.|дом)\s*\d+(?:/\d+)?[а-яё]?)"
        r"(?=\s*(?:$|[.,;]\s*(?:\d+(?:,\d+)?\s*кв\.|с кадастр|кадастр|площад|вид собств|кад\.|$)))"
    )
    matches = re.findall(pattern, primary, re.I)
    if len(matches) != 2 or not all(a.count(",") >= 2 for a in matches):
        return None

    def key(a):
        return re.sub(r"[\s.,]+", "", re.sub(r"\bобл\b", "область", a.casefold().replace("ё", "е")))

    if key(matches[0]) != key(matches[1]):
        return None
    if not re.search(r"\b(?:область|обл|край|республика)\b", matches[0], re.I):
        return None
    return matches[0]


def shared_home_address(description):
    """Only a house and its land explicitly located together, never a first parcel guess."""
    from bankrotai.extractors import extract_cadastral_numbers

    primary = re.split(
        r"\b(?:ознакомиться|осмотр имущества|осмотр предмета торгов|порядок ознакомления|для ознакомления)\b",
        description,
        1,
        flags=re.I,
    )[0]
    numbers = set(extract_cadastral_numbers(primary))
    if len(numbers) != 2 or len({n.split(":")[0] for n in numbers}) != 1:
        return None
    if not (
        re.search(r"\bземельный участок\b", primary, re.I)
        and re.search(r"(?:\bжил(?:ой дом|ое здание)\b|\bзданием жилым\b|^дом, расположенный)", primary, re.I)
    ):
        return None
    repeated = repeated_asset_address(primary)
    if repeated:
        return repeated
    if len(re.findall(r"\bадрес\w*", primary, re.I)) != 1 or re.search(
        r"организатор|офис|контакт|ориентир|вблизи|примерно|квартира", primary, re.I
    ):
        return None
    match = re.search(
        r"\b(?:расположенные|находящиеся) по адресу\s*[:–-]?\s*([^;:]{3,195}?\b(?:ул\.?|улица|пер\.?|переулок)\s+[^,;:]{2,60},\s*(?:д\.?|дом)\s*\d+(?:/\d+)?[а-яё]?)\s*(?=$|[.]\s*(?:$|кадастров)|,\s*кадастров)",
        primary,
        re.I,
    )
    if not match or len(re.findall(r"\b(?:улица|ул\.?)\s+", primary, re.I)) != 1:
        return None
    return match[1].strip()


def normalize(data):
    guid = _guid(data["guid"])
    number = data["number"]
    card = data["card"]
    full = data.get("lots")
    url = BASE + guid
    if not number or card["url"] != url or card["title"] not in (number + " – Федресурс", number + " — Федресурс"):
        raise ValueError("card_identity")
    preview = rows_by_number(card)
    if card.get("full"):
        if (
            not full
            or card["full"] != "/biddings/" + guid + "/lots"
            or full["url"] != url + "/lots"
            or full["title"] not in (number + ". Лоты – Федресурс", number + ". Лоты — Федресурс")
        ):
            raise ValueError("lots_identity")
        rows = rows_by_number(full)
        if str(len(rows)) != str(full.get("total")) or full.get("more"):
            raise ValueError("lots_count")
        for idx, row in preview.items():
            if (
                idx not in rows
                or row["status"] != rows[idx]["status"]
                or _price(row["fields"].get("Начальная цена", ""))
                != _price(rows[idx]["fields"].get("Начальная цена", ""))
            ):
                raise ValueError("preview_disagreement")
    else:
        if full or len(preview) > 1:
            raise ValueError("unverified_lots_tab")
        rows = preview
    fields = card["fields"]
    form = fields.get("Вид торгов", "")
    procedure = {
        "applicationPeriod": _period(fields.get("Прием заявок", fields.get("Приём заявок", ""))),
        "biddingPeriod": trade_period(fields.get("Период торгов", "")),
    }
    for idx, row in rows.items():
        desc = re.sub(r"\s+Показать ещ[её]$", "", row["description"])
        values = row["fields"]
        if not desc or len(row["description"]) >= 32000 or "conflict" in values:
            yield idx, "incomplete_description_or_fields", None
            continue
        lot = {
            "number": idx,
            "tradeObject": desc,
            "status": {"code": STATES.get(row["status"], "")},
            "classifiers": row["classifiers"],
            "startPrice": _price(values.get("Начальная цена", "")),
        }
        if "Текущая цена" in values:
            lot["currentPrice"] = _price(values["Текущая цена"]) or 0
        item = FedresursBiddingsConnector._normalize(guid, {"number": number, "type": form}, procedure, lot)
        if not item.address:
            item.address = shared_home_address(desc)
        item.detail_level = "public_chrome_lot"
        item.raw_data["chrome_observation"] = {
            "guid": guid,
            "number": idx,
            "observed_at": data["stamp"],
            "lot_count": len(rows),
            "status": row["status"],
        }
        now = datetime.now(MOSCOW).replace(tzinfo=None)
        reason = "candidate"
        if not is_sale_real_estate_lot(item):
            reason = "filtered"
        elif not item.address and not item.raw_data.get("cadastral_numbers"):
            reason = "location_review"
        elif not item.start_price or item.start_price <= 0:
            reason = "missing_price"
        elif form not in FORMS or item.auction_status not in ("active", "scheduled"):
            reason = "status_or_form"
        elif not item.application_deadline or not item.application_start_at:
            reason = "missing_period"
        elif item.application_deadline <= now:
            reason = "elapsed"
        elif "предложение" not in form and not item.auction_at:
            reason = "missing_auction"
        elif item.auction_at and item.auction_at < item.application_deadline:
            reason = "date_conflict"
        yield idx, reason, item
