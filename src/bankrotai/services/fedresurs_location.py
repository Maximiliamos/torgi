"""Asset location evidence shared by Fedresurs search and persistence."""
from __future__ import annotations

import re

from bankrotai.domain import NormalizedLot
from bankrotai.extractors import extract_address, extract_cadastral_numbers
from bankrotai.regions import region_code_from_cadastral_number, region_code_from_text
from bankrotai.services.geo_address_candidates import is_region_only_address

_LOCATION_START = re.compile(
    r"^(?:\d{6}\s*[, ]\s*)?(?:Россия\b|Российская\b|РФ\b|Республик|обл\.|"
    r"(?:[\w-]+\s+){0,4}(?:(?:область|район|край|р-н)\b|обл\.)|"
    r"г\.|город\b|с\.|село\b|д\.|деревня\b|п\.|пос\.|поселок\b|посёлок\b|"
    r"пгт\.?\s|х\.|хутор\b|а\.|аул\b|ул\.|улица\b|СНТ\b|ДНТ\b|территория\b)", re.I,
)


def extract_property_address(description: str) -> str | None:
    """Use asset location, never the trailing viewing/contact office address."""
    primary = re.split(
        r"\b(?:ознакомлени[еяю]|ознакомиться|порядок\s+ознакомления|"
        r"справки\s+по|по\s+предварительной\s+(?:записи|договоренности)|"
        r"организатор\s+торгов\s+предоставляет|можно\s+получить|"
        r"осмотр\s+(?:предмета|имущества)|по\s+вопросам|для\s+получения|"
        r"дополнительная\s+информация|местонахождение\s+документов|информация\s+об\s+участии|"
        r"для\s+ознакомления|с\s+имуществом\b|объект\s+расположен|на\s+имущество\s+наложено)",
        description, maxsplit=1, flags=re.I,
    )[0]
    if (len(extract_cadastral_numbers(primary)) > 1
            or re.search(r";\s*(?:здание|земельный\s+участок|квартира)\b", primary, re.I)):
        return None  # A single address cannot locate several independent assets.
    # Public cards frequently have «Адрес г. ...» or «по адресу ...».
    labelled = re.sub(r"\b(по\s+адресу|адрес|местоположение)\s+(?![:–—(-]|местонахождения\b)", r"\1: ", primary, flags=re.I)
    labelled = re.sub(r"\b(адрес|местоположение)\s*,\s*", r"\1: ", labelled, flags=re.I)
    address = extract_address(labelled)
    if address:
        address = re.sub(r"^ориентира\s*:\s*", "", address, flags=re.I)
        if not _LOCATION_START.search(address):
            address = None
    if not address:
        # Preserve only an explicit location fragment containing a settlement
        # and a street/house. A region name alone is not a geocodable address.
        match = re.search(
            r"(?:Россия\s*,\s*|Российская\s+Федерация\s*,\s*|"
            r"Республик[аи]\s+[А-ЯЁ][^,;\n]+,\s*|"
            r"[А-ЯЁ][а-яё-]+(?:ая|ой)\s+(?:область|обл\.|край),\s*|"
            r"[А-ЯЁ][а-яё-]+(?:ский|ской)\s+район,\s*|"
            r"\b(?:г\.|город|пос\.|пгт\.|п\.|с\.|аул|х\.)\s*[А-ЯЁ])",
            primary, re.I,
        )
        if match:
            candidate = primary[match.start():]
            if re.search(r"\b(?:ул\.|улица|проспект|пр-т|пер\.|переулок|шоссе|д\.|дом)\s*[^,;]+", candidate, re.I):
                address = candidate
    if not address:
        return None
    address = re.sub(r"\s+", " ", address)
    address = re.split(
        r"\s*[,;]?\s*(?:\bкадастров\w*\s*(?:\([^)]*\)\s*)?номер|\bкад\.\s*№|\bплощад[ьи]\w*|"
        r"\bобщая\s+площадь|\bимущество\s+находится|\bдолевая\s+собственность|"
        r"\bимущество\s+обременено|\b\d+\s*/\s*\d+\s*дол[ия]\w*|"
        r"\bоборудование\s+для|\bправо\s+аренды|\bздание\s+\w+\s+к\.н\.|"
        r"\bвиды?\s+разрешенного|\bобременен\w*|\bквартира\s+находится|"
        r"\bвсе\s+риски|\bмежевание|\bстеллаж\w*|\bвитрина\b|\bларь\b|"
        r"\bкатегория\s+земель|\bлот\s*№|\bобщей\b|\bпл\.\s*\d|"
        r"\b\d+[.,]\d+\s*(?:кв\.|м²|м2|м\?))",
        address, maxsplit=1, flags=re.I,
    )[0].strip(" ,.;:-–—")
    address = re.split(r"(?<=\d)\.\s+(?=[А-ЯЁ])", address, maxsplit=1)[0].strip(" ,.;")
    return address[:350] if len(address) >= 15 and _LOCATION_START.search(address) and not is_region_only_address(address) else None


def asset_region_codes(lot: NormalizedLot) -> set[str]:
    numbers = lot.raw_data.get("cadastral_numbers") or ([lot.cadastral_number] if lot.cadastral_number else [])
    codes = {code for number in numbers if (code := region_code_from_cadastral_number(number))}
    if codes:
        return codes
    # References to a court, organizer or viewing office are not asset location.
    primary = re.split(r"ознакомлени|организатор торгов|арбитражн\w* суд|контактн|по предварительной записи", lot.description, maxsplit=1, flags=re.I)[0]
    address = lot.address if lot.address and lot.address.casefold() in primary.casefold() else ""
    code = region_code_from_text(address or primary[:700])
    return {code} if code else set()

