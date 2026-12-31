"""Bound local Photon work and keep legal prose out of house queries."""
from __future__ import annotations

import re

from bankrotai.region_sanity import REGION_SANITY_ENVELOPES

_UNSAFE = re.compile(
    r"@|https?://|предварительн\w* запис|телефон|организатор|"
    r"ознакомиться|при[её]м заявок|управляющ\w*|(?:\d[ ()-]*){10,}", re.I)


def region_bbox(code):
    box = REGION_SANITY_ENVELOPES.get(code)
    if not box or len(box.longitude_ranges) != 1:
        return {}
    west, east = box.longitude_ranges[0]
    return {"bbox": f"{west},{box.south},{east},{box.north}"}


def queries(address, variants, city, street, house, region):
    """Prefer a structured locator, followed by one compact spelling."""
    base = dict(limit=10, lang="ru", countrycode="RU", **region_bbox(region))
    if _UNSAFE.search(address):
        return
    if (city and street and house and re.fullmatch(r"[а-яё -]{2,60}", city)
            and re.fullmatch(r"[а-яё0-9 .-]{1,70}", street[1])
            and re.fullmatch(r"[0-9а-яёa-z/-]{1,22}", house)):
        kind, name = street
        number = house.translate(str.maketrans("abcexkmhopt", "авсехкмнорт"))
        # Photon structured search rejects fractional numbers and digit-hyphen-digit
        # house syntax (observed HTTP 400, while equivalent /api queries succeed).
        # Keep the complete number for free text and exact result validation.
        if "/" not in number and not re.search(r"\d-\d", number):
            yield "structured", dict(base, city=city, street=f"{name} {kind}", housenumber=number)
        else:
            yield "api", dict(base, q=f"{city}, {kind} {name}, дом {number}", layer="house")
        yield "api", dict(base, q=f"{city}, {name} {kind}, {number}", layer="house")
        return

    # Keep the unstructured fallback for localities without a named street.
    seen = set()
    for value in variants:
        if not value or len(value) > 180 or _UNSAFE.search(value) or value.casefold() in seen:
            continue
        seen.add(value.casefold())
        yield "api", dict(base, q=value)
        if len(seen) == 3:
            break
