"""Behavior-preserving source-agnostic real-estate eligibility rules.

Split from scrapers.py (BAT-308). Import through scrapers.py continues to work.
No provider/network/DB dependency belongs in this module.
"""

from __future__ import annotations

import re

from bankrotai.domain import NormalizedLot


REAL_ESTATE_CATEGORIES = {
    "land", "real_estate", "apartment", "house", "commercial",
    "commercial_room", "commercial_building", "commercial_building_with_land",
    "parking", "unfinished", "complex", "office", "retail", "living",
}
REAL_ESTATE_TERMS = tuple(term.lower() for term in (
    "\u043d\u0435\u0434\u0432\u0438\u0436", "\u0437\u0435\u043c\u0435\u043b", "\u0437\u0434\u0430\u043d",
    "\u043f\u043e\u043c\u0435\u0449\u0435\u043d", "\u043a\u0432\u0430\u0440\u0442\u0438\u0440", "\u0436\u0438\u043b\u043e\u0439 \u0434\u043e\u043c", "\u0434\u043e\u043c\u043e\u0432\u043b\u0430\u0434",
    "\u0433\u0430\u0440\u0430\u0436", "\u043c\u0430\u0448\u0438\u043d\u043e-\u043c\u0435\u0441\u0442", "\u043c\u0430\u0448\u0438\u043d\u043e\u043c\u0435\u0441\u0442", "\u0441\u043e\u043e\u0440\u0443\u0436\u0435\u043d",
    "\u0438\u043c\u0443\u0449\u0435\u0441\u0442\u0432\u0435\u043d\u043d\u044b\u0439 \u043a\u043e\u043c\u043f\u043b\u0435\u043a\u0441", "\u043a\u0430\u0434\u0430\u0441\u0442\u0440\u043e\u0432",
))
# Match stems at word boundaries: «издания» is not «здания».
_REAL_ESTATE_RE = re.compile(r"\b(?:" + "|".join(re.escape(term) for term in REAL_ESTATE_TERMS) + r")", re.IGNORECASE)

MOVABLE_TERMS = tuple(term.lower() for term in (
    "\u0430\u0432\u0442\u043e\u043c\u043e\u0431\u0438\u043b", "\u0442\u0440\u0430\u043d\u0441\u043f\u043e\u0440\u0442\u043d\u043e\u0435 \u0441\u0440\u0435\u0434\u0441\u0442\u0432\u043e", "\u0434\u0432\u0438\u0436\u0438\u043c\u043e\u0435 \u0438\u043c\u0443\u0449\u0435\u0441\u0442\u0432\u043e",
))
RENTAL_TERMS = tuple(term.lower() for term in (
    "аренда", "аренды", "аренду", "арендный", "арендатор", "субаренда",
    "право заключения договора аренды", "договор найма", "право пользования",
))

_DISALLOWED_SHARE_RE = re.compile(r"\b(?:дол(?:я|и|ю|ей|е|ями|ях)|долев\w*\s+собственност\w*|"
    r"\d+\s*/\s*\d+\s+(?:част[ьи]\s+)?(?:в\s+праве|квартир\w*|здания|дома|земельного участка))\b", re.IGNORECASE)
_DISALLOWED_HERITAGE_RE = re.compile(
    r"\b(?:объект(?:ом|а|ы)?\s+культурного\s+наследия|культурного\s+наследия|"
    r"культурное\s+наследие|выявленн(?:ый|ого|ому)\s+объект|ансамбл(?:ь|я|ем|и)|"
    r"памятник(?:ом|а|и)?\s+(?:архитектуры|истории)|ОКН)\b",
    re.IGNORECASE,
)


def has_disallowed_real_estate_terms(*values: object) -> bool:
    """Reject partial ownership and heritage assets from search and maps."""
    text = " ".join(str(value) for value in values if value).casefold()
    text = re.sub(r"\b(?:доли\s+отсутствуют|долей\s+нет|без\s+долей|нет\s+долей)\b", " ", text)
    # Ignore only an accessory land interest explicitly joined to a whole room.
    # All other share clauses, structured flags and heritage checks still apply.
    text = re.sub(
        r"(\b(?:нежилое|жилое)\s+помещение\b[^;]{0,450}?\s+(?:и|с)\s+)"
        r"(?:\d+\s*/\s*\d+\s+)?дол(?:я|и|ей)\s+"
        r"(?:в\s+праве\s+(?:общей\s+долевой\s+)?собственности\s+)?на\s+земельный\s+участок\b",
        r"\1земельный участок", text,
    )
    return bool(_DISALLOWED_SHARE_RE.search(text) or _DISALLOWED_HERITAGE_RE.search(text))


def is_real_estate_lot(lot: NormalizedLot) -> bool:
    from bankrotai.services.asset_category import explicit_nonproperty_category

    from bankrotai.services.individual_lot_identity import unscoped_procedure_identity

    if unscoped_procedure_identity(getattr(lot, "source_system", None), getattr(lot, "external_id", None)):
        return False
    from bankrotai.services.exact_asset_subject import torgi_russia_medical_equipment
    from bankrotai.services.exact_primary_nonproperty import verified_primary_nonproperty

    if (torgi_russia_medical_equipment(lot) or verified_primary_nonproperty(lot)
            or explicit_nonproperty_category(lot.title or "")):
        return False
    category = (lot.category or "").lower()
    if category in {"receivable", "receivables", "debt", "claim", "equipment", "commodity"}:
        return False
    if category in REAL_ESTATE_CATEGORIES:
        return True
    if category in {"car", "vehicle", "transport", "movable"}:
        return False
    raw = lot.raw_data if isinstance(lot.raw_data, dict) else {}
    category_values = raw.get("category_titles") or raw.get("categories") or raw.get("category_display") or ""
    if isinstance(category_values, (list, tuple)):
        category_text = " ".join(str(item) for item in category_values)
    else:
        category_text = str(category_values)
    text = " ".join((lot.title or "", lot.description or "", lot.address or "", category_text)).lower()
    if re.match(r"\s*(?:лот\s*№?\s*\d+\s*[:.-]?\s*)?участ(?:ок|ки|ка)\b", lot.title or "", re.I):
        return True
    if any(term in text for term in MOVABLE_TERMS) and not _REAL_ESTATE_RE.search(text):
        return False
    return bool(_REAL_ESTATE_RE.search(text))


def is_sale_real_estate_lot(lot: NormalizedLot) -> bool:
    """Keep real-estate sales and reject rentals even if a source mislabels them."""
    if not is_real_estate_lot(lot):
        return False
    raw = lot.raw_data if isinstance(lot.raw_data, dict) else {}
    text = " ".join(
        str(value)
        for value in (
            lot.title,
            lot.description,
            lot.address,
            lot.auction_type,
            raw.get("trade_type"),
            raw.get("typeTransaction"),
            raw.get("bidding_form"),
        )
        if value
    ).casefold()
    transaction = " ".join(str(value) for value in (
        lot.auction_type, raw.get("trade_type"), raw.get("typeTransaction"), raw.get("bidding_form"),
    ) if value).casefold()
    original_value = raw.get("raw")
    original = original_value if isinstance(original_value, dict) else {}
    for value in (raw.get("typeTransaction"), original.get("typeTransaction"), lot.auction_type):
        code = value.get("code") or value.get("name") or value.get("title") if isinstance(value, dict) else value
        if str(code or "").strip().upper() in {"RENT", "RENTAL", "LEASE"}:
            return False
        if any(term in str(value or "").casefold() for term in RENTAL_TERMS):
            return False
    if any(term in transaction for term in RENTAL_TERMS):
        return False
    # A sale may disclose tenants or retained occupancy rights. Reject the lease
    # transaction itself rather than those encumbrances of a property being sold.
    lease_transaction = re.search(
        r"(?:право\s+(?:на\s+)?заключени[ея]\s+договора\s+аренды|"
        r"(?:предоставлен\w*|передач\w*)\s+в\s+аренду|"
        r"(?:вид\s+торгов|предмет\s+аукциона)\s*[:–—-]\s*аренд|"
        r"к\s+аренде\s+предлага)",
        text, re.IGNORECASE,
    )
    from bankrotai.services.asset_category import primary_object_title

    # An amount in a registered lease is often an encumbrance, not the
    # transaction being sold. For unlabelled notices, keep the conservative
    # rental-price inference unless ownership sale or existing lease evidence
    # is explicit. Structured and explicit lease transactions still win.
    rent_price = re.search(r"размер[^.]{0,100}\s+арендн\w*\s+плат", text, re.I)
    primary_title = primary_object_title(lot.title or "")
    sale_title = re.search(
        r"\b(?:прода[еёю]тся|продажа|купл[ия][ -]продаж[аи])\b", primary_title, re.I,
    )
    lease_encumbrance = re.search(
        r"\bобременени\w*\s*[:–—-]?\s*(?:договор\s+)?аренд",
        lot.description or "", re.I,
    )
    explicit_sale = any(
        str((value.get("code") if isinstance(value, dict) else value) or "").strip().upper() == "SALE"
        for value in (raw.get("typeTransaction"), original.get("typeTransaction"))
    )
    title_is_lease = re.match(
        r"\s*(?:аренда|арендный|субаренда|(?:продажа\s+)?прав[оа]\s+аренды)\b",
        primary_title, re.IGNORECASE,
    )
    share_is_lease = re.match(
        r"\s*(?:продажа\s+)?(?:\d+\s*/\s*\d+\s*)?дол(?:я|и|ю|ей|е)\s+"
        r"(?:\d+\s*/\s*\d+\s*)?(?:в\s+)?прав[оеа]\s+аренды\b",
        primary_title, re.IGNORECASE,
    )
    ownership_allowed = not has_disallowed_real_estate_terms(text) and not any(
        value is True for data in (raw, original)
        for value in (data.get("is_cultural_heritage"), data.get("isCulturalHeritage"), data.get("is_share"))
    )
    return (
        not lease_transaction and not title_is_lease and not share_is_lease
        and not (rent_price and not (explicit_sale or sale_title or lease_encumbrance)) and ownership_allowed
    )
