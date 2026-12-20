from __future__ import annotations

import re


# Free-text lot cards often put the legal notice immediately after the
# property location (including in the same sentence or HTML text node).
_LEGAL_TAIL = re.compile(
    r"(?:^|\s|[,.;:()])(?:"
    r"в\s+залоге\b|залог\s*(?=[:,;])|(?:ипотека|арест|обременени\w*)\s*:|"
    r"(?:является|предмет)\s+(?:предметом\s+)?залога\b|"
    r"заложен\w*\s+(?:в|у)\b|"
    r"зарегистрирован\w*\s*(?:лица\b|\d+|нет\b|:|граждан\w*\b)|"
    r"(?:в\s+(?:квартире|помещении|доме)\s+)?"
    r"(?:зарегистрирован\w*|прожива\w*|прописан\w*)\s+(?:\d+|лиц\w*|граждан\w*|семья)\b|"
    r"(?:собств(?:енник\w*)?|взыск(?:атель)?|залогодержатель|зарегистрированные лица)\s*[:.—–-]|"
    r"(?:сведения|информация)\s+(?:о\s+залоге|об\s+обременени\w*|о\s+собственник\w*|"
    r"о\s+зарегистрирован\w*)\b|"
    r"дата\s+(?:окончания|начала|проведения|подведения|завершения)\b|"
    r"(?:общая|уточн[её]нная)\s+площадь\b|вид\s+(?:права|разреш[её]нного использования)\b|"
    r"(?:в\s+составе|дополнительная\s+информация)\s*[:—–-]|"
    r"дополнительная\s+информация\s+об\s+объектах\b"
    r")", re.I,
)


def extract_catalogue_address(value: str) -> str | None:
    """Keep an explicit street/building address and drop apartment/unit tails."""
    match = re.search(r"(?:\bпо\s+адресу|\bадрес)\s*:\s*(.+)", value or "", re.IGNORECASE)
    if not match:
        return None
    address = _LEGAL_TAIL.split(match.group(1), maxsplit=1)[0]
    address = re.split(
        r",?\s*(?:кадастров(?:ый|ые)\s*(?:\([^)]{1,30}\)\s*)?"
        r"номер(?:а)?|к\s*[\\/]\s*н)\s*:?",
        address,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    address = re.split(
        r"(?=,\s*(?:кв(?:артира)?|пом(?:ещение)?|офис|комн(?:ата)?)\.?\s*\d+\b)",
        address,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    address = re.split(
        r"(?=\s+(?:собств|взыск|цена)\s*:)",
        address,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    cleaned = re.sub(r"\s+", " ", address).strip(" ,.;")
    return cleaned or None


_NON_ASSET = re.compile(
    r"ознаком|осмотр|организатор|при[её]м[а-яё]* заяв|почтовый|электронн|уведомлен|"
    r"проведения торгов|направля|регистрац|корреспонден|заявител|контакт|управляющ", re.I)


def property_location(text: str) -> str | None:
    """Parse a single labelled property location, including unpunctuated Russian addresses."""
    value = " ".join((text or "").split())
    labels = list(re.finditer(
        r"\b(?:по\s+адресу|адрес(?:\s+\(?местонахождени[ея]\)?)?|"
        r"местонахождение|местоположение\s+объекта)"
        r"\s*(?:[:–—]\s*|(?=(?:г\.|город\s|с\.|п\.|деревня\s|пос[её]лок\s|[А-ЯЁ][а-яё-]+ая обл)))",
        value, re.I))
    if not labels:
        # Some descriptions start with the asset, share and postal address
        # without an "адрес" label. Only accept a complete, bounded clause.
        rural = re.match(
            r"^(?:земельный участок|квартира|жилой дом),\s*"
            r"(?:(?:долевая собственность|доля)\s+\d+/\d+,\s*)?"
            r"((?:Россия|Российская Федерация),\s*[^,;]{3,64},\s*"
            r"(?:х\.|хутор|ст-ца|станица|с\.|село|г\.|город|д\.|деревня|п\.|пос[её]лок)\s*"
            r"[а-яё -]{2,45},\s*[а-яё .-]{2,56},\s*(?:дом|д\.)\s*\d{1,5}[а-яё]?(?:/\d+)?)"
            r"(?=$|[;.]|\s+границы\b|,\s*(?:кв\.|кадастров))", value, re.I)
        return rural[1] if rural and not _NON_ASSET.search(rural[1]) else None
    # Find exactly one property candidate, not exactly one occurrence of the
    # word "address". A separate contacts/inspection clause is not an asset.
    candidates = []
    for index, label in enumerate(labels):
        prefix = value[max(0, label.start() - 160):label.start()]
        prefix = re.split(r";|(?<!\b[гдпс])\.\s+(?=[А-ЯЁ])", prefix)[-1]
        if _NON_ASSET.search(prefix):
            continue
        end = labels[index + 1].start() if index + 1 < len(labels) else len(value)
        candidate = _candidate_address(value, label, end)
        if candidate:
            candidates.append(candidate)
    unique = list(dict.fromkeys(candidates))
    return unique[0] if len(unique) == 1 else None


def _candidate_address(value: str, label: re.Match[str], end: int) -> str | None:
    scoped_value = _LEGAL_TAIL.split(value[label.end():end], maxsplit=1)[0]
    tail = re.split(
        r";|\s+(?:общей площадью|площадью|в залоге|назначение|телефон|контакт|собственник|"
        r"начальная цена|обременени\w*|кадастров\w*|ознаком\w*|"
        r"адрес\s+(?:организатора|управляющего|осмотра)|организатор|управляющий|осмотр)\b",
        scoped_value, maxsplit=1, flags=re.I)[0].strip(" ,.;")
    # Cadastral descriptions can explicitly locate a parcel relative to a
    # survey landmark. Only the landmark inside its boundary is its address.
    landmark = re.fullmatch(
        r"местоположение установлено относительно ориентира,?\s+"
        r"расположенного в границах (?:земельного )?участка[.,]\s+"
        r"почтовый адрес ориентира\s*:\s*(.+)", tail, re.I)
    if landmark:
        tail = landmark[1]
    if not tail or len(tail) > 400 or _NON_ASSET.search(tail) or re.search(r"@|https?://", tail):
        return None
    if not re.search(r"[:–—]", label.group()):
        if not re.search(r"квартир|жилое|помещени|здани|дом\b|участок|гараж|недвижим", value[:label.start()], re.I):
            return None
    tail = re.sub(
        r"(?<![,;])\s+(?=(?:ул\.|улица\b|проспект\b|пер\.|д\.\s*№?\s*\d|дом\s+\d|кв\.\s*\d|корп\.\s*\d))",
        ", ", tail, flags=re.I)
    return extract_catalogue_address("адрес: " + tail)
