"""Extract only property location clauses from an Electro individual lot title."""
import re

_LABEL = re.compile(
    r"(?:^|[.,;]\s*)(?:адрес(?:\s*(?:\(место(?:нахождение|положение)\)|местонахождения))?"
    r"|место\s*нахождения|местонахождение|местоположение)\s*:\s*"
    r"|\bпо\s+адресу(?:\s*\(местоположение\))?\s*:?\s+"
    r"|\bместоположение\s+(?=республика\b|российская федерация)"
    r"|\bнежилое здание,\s*(?=[А-ЯЁа-яё-]+\s+(?:край|область))", re.I,
)
_STOP = re.compile(
    r"(?:[,;.]\s*|\s+)(?:кадастров\w*|кад\.|площад\w*|общ\w*\s+площад\w*|вид\s+(?:права|собственности)"
    r"|расположенн\w*\s+на\s+земельном|земельный участок|жилой дом|количество:|назначение:|лот №)"
    r"|,\s*\d+(?:[.,]\d+)?\s*м[²2]\b|;|,\s*нежилое здание,", re.I,
)
_UNSAFE = re.compile(r"организатор|место осмотра|управляющ|заявок|телефон|победител|электронн|должник|@", re.I)


def address_key(value: str) -> str:
    value = value.casefold().replace("ё", "е")
    value = re.sub(r"\b(?:обл(?:асть)?|россия|российская федерация)\b", "", value)
    value = re.sub(r"\b(?:с/\s*т|снт)\b", "снт", value)
    value = re.sub(r"\b(?:уч-к|участок)\b", "уч", value)
    value = re.sub(r"\bулица\b", "ул", value)
    value = re.sub(r"\bдом\b", "д", value)
    return re.sub(r"[^\w/-]", "", value)


def electro_address(title: str) -> str | None:
    text = " ".join(title.split())
    matches = list(_LABEL.finditer(text))
    candidates: dict[str, str] = {}
    for i, match in enumerate(matches):
        if _UNSAFE.search(text[max(0, match.start()-48):match.start()]):
            continue
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        clause = text[match.end():end]
        if re.match(r"местоположение установлено", clause, re.I):
            continue
        value = _STOP.split(clause, 1)[0].strip(" ,;.")
        if re.search(r"\bс/\s*т$", value, re.I):
            continue
        if not (9 <= len(value) <= 300) or _UNSAFE.search(value):
            continue
        candidates.setdefault(address_key(value), value)
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    if candidates:
        return None
    # Retain direction and distance when the reference is outside the parcel.
    ref = re.search(r"почтовый адрес ориентира:\s*(.+)", text, re.I)
    if ref and not _UNSAFE.search(text):
        place = _STOP.split(ref[1], 1)[0].strip(" ,;.")
        offset = re.search(r"участок находится примерно в (\d+) м,\s*по направлению на ([а-яё-]+) от ориентира", text, re.I)
        if offset and "за пределами участка" in text.casefold():
            return f"{place} (участок в {offset[1]} м на {offset[2]} от ориентира)"
        if "в границах участка" in text.casefold():
            return place
    return None
