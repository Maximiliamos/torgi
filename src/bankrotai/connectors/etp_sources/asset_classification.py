"""Shared classification for scoped ETP lot descriptions."""

import re


_PARKING = re.compile(r"\bмашино[\s‐‑–-]*мест\w*\b", re.IGNORECASE)
_OTHER_PROPERTY = re.compile(r"\b(?:квартир\w*|комнат\w*|жилой\s+дом|здани\w*|земельн\w*)\b")


def classify_etp_category(value: str) -> str:
    from bankrotai.services.asset_category import explicit_nonproperty_category
    explicit = explicit_nonproperty_category(value)
    if explicit:
        return {"car": "vehicle", "receivable": "receivables"}.get(explicit, explicit)
    lowered = value.lower()
    parking = _PARKING.search(lowered)
    other_property = _OTHER_PROPERTY.search(lowered)
    if parking and (other_property is None or parking.start() < other_property.start()):
        return "parking"
    if any(word in lowered for word in ("квартир", "комнат", "жилой дом", "недвижим", "помещен", "здани", "гараж", "сооружен")):
        return "real_estate"
    if any(word in lowered for word in ("земельн", "участок")):
        return "land"
    if any(word in lowered for word in ("автомоб", "транспорт", "vin", "прицеп", "снегоход")):
        return "vehicle"
    if any(word in lowered for word in ("право требован", "дебитор")):
        return "receivables"
    return "other"
