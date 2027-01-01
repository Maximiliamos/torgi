"""Source-bound primary nonproperty evidence, not a catalogue keyword filter."""
from __future__ import annotations

import re

from bankrotai.extractors import extract_cadastral_numbers

_TORGI_ID = re.compile(r"torgi-russia:[1-9]\d*")
_AUSIB_ID = re.compile(r"ausib\.ru:([1-9]\d{5,12}):([1-9]\d{0,4})")

# The seller's name is immaterial. Require an independent explicit rights
# subject in the title and the same DDU claim in the exact native detail.
_DDU_TITLE = re.compile(
    r"реализация имущества [а-яе-]+\s+[а-яе]\.\s*[а-яе]\.\s*"
    r"\(право требования по дду\)\.?", re.I,
)
_DDU_CONTRACT = re.compile(
    r"право требования по договору\s+№\s*[\w()/.-]{1,40}\s*"
    r"участия в долевом строительстве\b", re.I,
)
_DDU_UNDERLYING = re.compile(r"\bна\s+недвижимое\s+имущество\s*:\s*квартира\b", re.I)
_DDU_OTHER = re.compile(
    r"\b(?:земельн\w*|здани\w*|помещени\w*|гараж\w*|участок\w*|кадастров\w*|"
    r"сооружени\w*|машино[- ]?мест\w*|автомобил\w*|оборудован\w*|склад\w*|офис\w*)\b"
    r"|\b(?:а также|в комплекте|и другое|в составе|включая|"
    r"(?:и|также|плюс)\s+(?:квартир\w*|прав\w*|земельн\w*|гараж\w*|дом\w*))\b"
    r"|(?:[;\n]|\.\s+)\s*(?:лот\s*\d+|[1-9]\d*\.|предмет\s+торгов|квартира\b|жилой\s+дом\b)",
    re.I,
)
_HOUSE = re.compile(r"\bдом\w*\b", re.I)

# AUSIB's saved description is the exact individually identified native table.
# The classifier and inspection address are outside the labelled subject.
# Only the complete standalone vehicle body can override a contradictory label.
_AUSIB_FIELDS = re.compile(
    r"сведения о предмете торгов\s+предмет торгов\s+транспортное средство\s+"
    r"[cс]ведения об имуществе \(предприятии\) должника, выставляемом на торги,"
    r" его составе, характеристиках, описание\s+(?P<body>.+?)\s+"
    r"порядок ознакомления с имуществом\b", re.I,
)
_AUSIB_CAR = re.compile(
    r"легковой автомобиль,\s*марка\s+[a-zа-яе0-9-]+"
    r"(?:\s+[a-zа-яе0-9-]+){1,3},\s*vin\s+[A-HJ-NPR-Z0-9]{17},"
    r"\s*(?:19|20)\d{2}\s+года выпуска,\s*гос\.\s*рег\.\s*знак"
    r"\s+[A-ZА-ЯЕ]\d{3}[A-ZА-ЯЕ]{2}\s?\d{2,3}\.?", re.I,
)
_AUSIB_PROPERTY_BODY = re.compile(
    r"\b(?:земельн\w*|недвижим\w*|здани\w*|помещени\w*|квартир\w*|"
    r"гараж\w*|участок\w*|кадастров\w*|сооружени\w*|дом\w*)\b", re.I,
)


def _norm(s: object) -> str:
    return " ".join(str(s or "").replace("ё", "е").replace("Ё", "Е").split())


def torgi_ddub_subject(title: object, description: object) -> bool:
    """Title identifies a DDU claim; exact detail independently agrees."""
    if not title or not description or "\n" in str(description) or ";" in str(description):
        return False
    t, d = _norm(title), _norm(description)
    if (len(d) > 1500 or not _DDU_TITLE.fullmatch(t) or not _DDU_CONTRACT.match(d)
            or extract_cadastral_numbers(t + " " + d) or _DDU_OTHER.search(d)):
        return False
    markers = list(_DDU_UNDERLYING.finditer(d))
    if (len(markers) != 1 or len(re.findall(r"\bквартира\b", d, re.I)) != 1
            or len(re.findall(r"\bнедвижим\w*\b", d, re.I)) != 1):
        return False
    marker = markers[0]
    for match in _HOUSE.finditer(d):
        preceding = d[max(0, match.start() - 120):match.start()]
        # Allow only contractual construction, ordinary address, or floor
        # descriptions of the one underlying apartment; never a new subject.
        if match.start() < marker.start() and re.search(r"строительстве\s+(?:[а-яе-]+\s+){0,3}$", preceding, re.I):
            continue
        if re.search(r"по адресу\s*:[^;]{0,90}$", preceding, re.I) and match.group().casefold() == "дом":
            continue
        if re.search(r"этаже\s+(?:\d{1,3}\s*-\s*этажного\s+)?жилого\s*$", preceding, re.I):
            continue
        return False
    return True


def ausib_standalone_vehicle_subject(title: object, description: object) -> bool:
    """Read only the labelled complete vehicle subject; ignore classifier/location."""
    t, d = _norm(title), _norm(description)
    if t.casefold() != "транспортное средство" or len(d) > 8000:
        return False
    if extract_cadastral_numbers(t + " " + d):
        return False
    fields = _AUSIB_FIELDS.match(d)
    if fields is None or len(re.findall(r"\bпредмет торгов\b", d, re.I)) != 1:
        return False
    body = fields["body"]
    return bool(_AUSIB_CAR.fullmatch(body) and not _AUSIB_PROPERTY_BODY.search(body))


def candidate_primary_nonproperty(lot: object) -> str | None:
    """Recognize narrow source-shaped subject; alone this is review, not proof."""
    source, eid = getattr(lot, "source_system", None), str(getattr(lot, "external_id", "") or "")
    raw = getattr(lot, "raw_data", None) or {}
    if (getattr(lot, "cadastral_number", None) or getattr(lot, "cadastral_numbers", None)
            or (isinstance(raw, dict) and raw.get("cadastral_numbers"))):
        return None
    title, description = getattr(lot, "title", None), getattr(lot, "description", None)
    if source == "torgi-russia.ru" and _TORGI_ID.fullmatch(eid) and torgi_ddub_subject(title, description):
        return "receivable"
    if source == "ausib.ru" and _AUSIB_ID.fullmatch(eid) and ausib_standalone_vehicle_subject(title, description):
        return "vehicle"
    return None


def verified_primary_nonproperty(lot: object) -> str | None:
    """Apply only with exact native detail identity, not a generic search/excerpt."""
    kind = candidate_primary_nonproperty(lot)
    raw = getattr(lot, "raw_data", None)
    eid = getattr(lot, "external_id", None)
    if (kind is None or getattr(lot, "detail_level", None) != "detail" or not isinstance(raw, dict)
            or raw.get("detail_identity_verified") is not True or raw.get("detail_external_id") != eid):
        return None
    if kind == "vehicle":
        match = _AUSIB_ID.fullmatch(str(eid))
        if (match is None or str(raw.get("trade_id")) != match[1] or str(raw.get("lot_number")) != match[2]
                or not re.fullmatch(r"[0-9a-f]{64}", str(raw.get("detail_evidence_sha256") or ""))):
            return None
    return kind
