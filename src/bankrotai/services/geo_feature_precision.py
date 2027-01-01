"""Property-level address checks; locality matches alone do not locate a lot."""
import re


def whole_locality_match(expected: str, observed: str) -> bool:
    expected = ' '.join(expected.casefold().replace('ё', 'е').split())
    observed = ' '.join(observed.casefold().replace('ё', 'е').split())
    return bool(expected and re.search(r'(?<!\w)' + re.escape(expected) + r'(?!\w)', observed))


_CORPUS_LABEL = r"корпус|корп\.?|[кk]\.?"
_BUILDING_LABEL = r"строение|стр\.?|[сc]\.?"
_NUMBER_SIGN = r"(?:№\s*)?"
_HOUSE_BASE = r"[0-9]{1,5}(?:(?:\s*[-–‑]\s*)?[а-яёa-z])?(?:\s*[/\-]\s*[0-9]{1,5}[а-яa-z]?)?"
_HOUSE_SUBUNIT = rf"(?:\s*,?\s*(?:{_CORPUS_LABEL}|{_BUILDING_LABEL})\s*{_NUMBER_SIGN}[0-9]{{1,4}}[а-яa-z]?)*"
_HOUSE_TOKEN = _HOUSE_BASE + _HOUSE_SUBUNIT


def normalize_house(value: str) -> str:
    table = str.maketrans('авсехкмнорт', 'abcexkmhopt')
    value = re.sub(rf'(?:{_CORPUS_LABEL})\s*{_NUMBER_SIGN}(?=\d)', 'к', value.casefold())
    value = re.sub(rf'(?:{_BUILDING_LABEL})\s*{_NUMBER_SIGN}(?=\d)', 'с', value)
    value = re.sub(r'(?<=\d)\s*[-–‑]\s*(?=[а-яёa-z]$)', '', value)
    return re.sub(r'[\s,;]+', '', value).translate(table)


def _property_locator(address: str | None) -> tuple[str, str] | None:
    value = address or ''
    # A separated uppercase suffix at a field boundary belongs to the house.
    value = re.sub(r'(?<=\d)\s+([А-ЯЁA-Z])(?=\s*(?:[,;]|$))', r'\1', value)
    # A number following д. is a house, while д. followed by a name is a village.
    explicit = re.search(r'(?<!\w)(д\.?|дом|вл\.?|владение|уч\.?|участок|з/у)\s*(?:№\s*)?('
                         + _HOUSE_TOKEN + r')(?![\w:])', value, re.IGNORECASE)
    if explicit:
        return explicit.group(1).casefold().strip('.'), explicit.group(2)
    # Standalone comma fields cover "улица ..., 12" and garage/plot numbers.
    bare = re.search(r'(?:^|[,;])\s*(' + _HOUSE_TOKEN + r')\s*(?=[,;]|$)', value, re.IGNORECASE)
    return ('', bare.group(1)) if bare else None


def property_number(address: str | None) -> str:
    locator = _property_locator(address)
    return normalize_house(locator[1]) if locator else ''


def expanded_house_locator(address: str, identity: str) -> str | None:
    """Render explicit compound house identifiers for textual provider lookup.

    Preserve the strict normalized building identity. Never reinterpret a plot,
    holding, unlabeled quantity, unknown suffix, or apartment as a house.
    """
    locator = _property_locator(address)
    if not locator or locator[0] not in {'д', 'дом'} or normalize_house(locator[1]) != identity:
        return None
    value = locator[1].casefold()
    result, corpora = re.subn(rf"\s*,?\s*(?<![а-яёa-z])(?:{_CORPUS_LABEL})\s*{_NUMBER_SIGN}(?=\d)", " корпус ", value)
    result, buildings = re.subn(rf"\s*,?\s*(?<![а-яёa-z])(?:{_BUILDING_LABEL})\s*{_NUMBER_SIGN}(?=\d)", " строение ", result)
    if not corpora and not buildings:
        return None
    result = " ".join(result.split())
    return result if normalize_house(result) == identity else None


def property_street(address: str | None) -> tuple[str,str] | None:
    kinds={'улица':'улица','ул':'улица','проспект':'проспект','пр-т':'проспект','пр-кт':'проспект',
           'переулок':'переулок','пер':'переулок','шоссе':'шоссе','проезд':'проезд','пр-д':'проезд',
           'площадь':'площадь','пл':'площадь','набережная':'набережная','наб':'набережная',
           'бульвар':'бульвар','бул':'бульвар','тупик':'тупик','аллея':'аллея','тракт':'тракт'}
    kind='(?:'+'|'.join(re.escape(k) for k in sorted(kinds,key=len,reverse=True))+')'
    for part in re.split(r'[,;]',(address or '').casefold().replace('ё','е')):
        part=part.strip()
        match=re.fullmatch(r'('+kind+r')(?:\.\s*|\s+)(.+)',part)
        if match:
            label,name=match.groups()
            name=re.split(r'\s+(?:дом|д\.)\s*\d',name,maxsplit=1)[0]
        else:
            match=re.fullmatch(r'(.+?)\s+('+kind+r')\.?',part)
            if not match:continue
            name,label=match.groups()
        return kinds[label], ' '.join(name.split())
    return None


def explicit_municipal_district(address: str | None) -> str:
    """Extract the district from a canonical address component, not sale prose."""
    kind = r"(?:муниципальный\s+(?:район|округ)|район|р-н)"
    for part in re.split(r"[,;]|(?<=область)\.\s+", locality_context(address or ""), flags=re.I):
        part = part.casefold().replace("ё", "е").strip()
        match = re.fullmatch(r"([а-я-]+(?:\s+[а-я-]+){0,2})\s+" + kind, part)
        if not match:
            match = re.fullmatch(kind + r"\.?\s+([а-я-]+(?:\s+[а-я-]+){0,2})", part)
        if match:
            return " ".join(match[1].split())
    return ""


def address_precision_rejection(query: str | None, matched: str | None) -> str | None:
    expected = property_number(query)
    observed = property_number(matched)
    if not expected:
        return 'property_locator_missing'
    if not observed:
        return 'matched_property_number_missing'
    if expected != observed:
        return 'property_number_mismatch'
    street=property_street(query)
    if street and street!=property_street(matched):
        return 'property_street_mismatch'
    return None


def address_fields(address: str) -> str:
    """Keep owner names in legal clauses out of locality and house searches."""
    head = re.split(
        r"[,;]\s*(?:с\s+кадастровым\s+номером|наименование\s+собственника|"
        r"правообладатель|собственник)\b", address, maxsplit=1, flags=re.I,
    )[0]
    if head == address or property_street(address[len(head):]) or property_number(address[len(head):]):
        return address
    return head if property_number(head) and property_street(head) else address


def locality_context(address: str) -> str:
    """Stop before marketplace metadata, travel directions and object attributes."""
    head = re.split(
        r"(?:\.\s*|,\s*|\s+)(?:принудительно изъятый\b|обращаю внимание\b|арест\s*:|взыскатель\s*:|залог в пользу\b|"
        r"совместная собственность\b|категория земельного участка\b|для согласования даты\b|"
        r"описание\s*:|должник\s*\(собственник\)|находится в залоге\b|сбербанк[- ]аст\b|росэлторг\b|расположение\s*:|"
        r"особые отметки\s*:|ограничения\s*:|площадь\s*:?\s*\d|"
        r"земельный участок\s+(?:полностью\b|№?\s*\d)|ознакомление с имуществом\b|"
        r"по предварительной записи\b|в соответствии с федеральным законом\b)",
        address, maxsplit=1, flags=re.I,
    )[0]
    head = re.sub(r"\bпос[её]лок\s+городского\s+типа\s+", "поселок ", head, flags=re.I)
    head = re.sub(r"(?:^|,\s*)д\.\s*(?:б/?н|з/у)\b", ", ", head, flags=re.I)
    return head.rstrip(" (")


def expected_locality_name(address: str | None) -> str:
    if not address:
        return ""
    address = locality_context(address_fields(address))
    full = list(re.finditer(
        r"(?:^|[,;]\s*)(?:город|деревня|село|пос[её]лок|хутор|станица|ст-ца)\s+([^,;]+)",
        address, re.IGNORECASE,
    ))
    dotted = list(re.finditer(
        r"(?:^|[,;]\s*)(?:г|д|дер|с|п|пос|пгт|х)\.\s*(?![а-яё]\.)([А-ЯЁA-Z][^,;]*)",
        address, re.IGNORECASE,
    ))
    # Without a dot, 'с' is also an ordinary preposition in sale conditions.
    # Require a capitalized place and exclude explicit legal phrases. A nested
    # village after a city is common in the official administrative prefix.
    short = list(re.finditer(
        r"(?=(?:^|[,;]\s*|\s+)(?:г|д|дер|с|п|пос|пгт)(?:\.\s*|\s+)"
        r"(?![а-яё]\.)(?!одновременным\b|учетом\b|последующим\b|кадастровым\b|обременением\b)"
        r"((?-i:[А-ЯЁA-Z])[^,;]*))",
        address, re.IGNORECASE,
    ))
    candidates = [*full, *dotted, *short]
    if not candidates:
        # "Псков, Советская улица, 29Д" has no explicit город prefix.
        parts = [part.strip() for part in address.split(",")]
        if (len(parts) >= 2 and property_street(parts[1]) and property_number(address)
                and re.fullmatch(r"[А-ЯЁа-яё-]{3,}(?: [А-ЯЁа-яё-]+){0,2}", parts[0])
                and not re.search(r"область|район|округ|край|республика|россия", parts[0], re.I)):
            return parts[0].casefold()
        return ""
    value = max(candidates, key=lambda item: item.start()).group(1)
    # Joined fields in sale cards can omit the comma before a street or parcel.
    value = re.split(
        r"\s+(?:ул\.\s*[а-яё]|улица\s+|з/у\s*№?\s*\d|по направлению на\b|"
        r"\d{2}:\d{2}:\d{6,7}:\d+|\(мкр\.|мкр\.\s*\d|этп\b|от \d{2}\.\d{2}\.\d{4}\b)",
        value, maxsplit=1, flags=re.I,
    )[0]
    value = re.split(r"\bРоссийская\s+Федерация\b", value, maxsplit=1, flags=re.I)[0]
    value = re.split(r"\s+[А-ЯЁа-яё-]+\s+(?:область|обл\.?|край|район|республика)(?=\s|$)", value, maxsplit=1, flags=re.I)[0]
    value = re.split(r"\s+(?:в\s+районе|по\s+проезду|\d+\s*км\b|км\.)(?:\s|$)", value, maxsplit=1, flags=re.I)[0]
    return " ".join(value.strip(" .").split()).casefold()


def nominatim_address_matches(
    item: dict, label: str, address: str, expected_locality: str | None,
    expected_house: str | None, expected_street: tuple[str, str] | None,
) -> bool:
    """Check provider evidence before ranking a geocoding candidate."""
    if expected_locality and not whole_locality_match(expected_locality, label):
        return False
    if expected_house:
        details = item.get("address") or {}
        if not isinstance(details, dict):
            return False
        if normalize_house(str(details.get("house_number") or "")) != expected_house:
            return False
        if expected_street and details.get("road") and (
            property_street(str(details["road"])) != expected_street
        ):
            return False
        if address_precision_rejection(address, label):
            return False
    return True


def photon_result(feature, score, expected_house, *, native_building_unique=False):
    coordinates = (feature.get("geometry") or {}).get("coordinates") or []
    if len(coordinates) < 2:
        return None
    props = feature.get("properties") or {}
    matched_address = ", ".join(
        str(value)
        for value in (
            props.get("city")
            or props.get("town")
            or props.get("village")
            or props.get("hamlet")
            or props.get("locality")
            or props.get("district")
            or props.get("name"),
            props.get("street"),
            props.get("housenumber"),
            *dict.fromkeys(props.get(key) for key in ("county", "municipality", "district")
                           if isinstance(props.get(key), str) and explicit_municipal_district(props[key])),
            props.get("state"),
        )
        if value
    )
    from bankrotai.services.geo_building_precision import photon_native_feature

    return {
        **({"photon_native_feature": photon_native_feature(feature), "photon_building_unique": True} if native_building_unique and expected_house and props.get("osm_key") == "building" else {}),
        "centroid_lat": float(coordinates[1]),
        "centroid_lon": float(coordinates[0]),
        "geo_confidence": ("high" if score >= 3 else "medium") if expected_house else "low",
        "trace_reason": "Local Photon / OpenStreetMap",
        "matched_address": matched_address or None,
    }
