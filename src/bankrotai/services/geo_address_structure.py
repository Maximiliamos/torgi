"""Offline structured evidence for existing Russian address candidates.

This module adds audit-only structure to geo_address_candidates, not another
production geocoder. It never requests, chooses a point, or writes records.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Mapping

from bankrotai.extractors import extract_cadastral_numbers
from bankrotai.regions import REGIONS_BY_CODE, normalize_region_code, region_code_from_cadastral_number
from bankrotai.services.geo_feature_precision import property_street

_NUM = r"\d{1,6}(?:\s*[а-яёa-z])?(?:\s*[/\-]\s*\d{1,6}[а-яёa-z]?)*"
_LOCATORS = {
    "house": r"дом|д", "holding": r"владение|вл",
    "corpus": r"корпус|корп|к", "building": r"строение|стр",
    "litera": r"литера|лит", "apartment": r"квартира|кв",
    "premise": r"(?:нежилое\s+|жилое\s+)?помещение|пом", "room": r"комната|комн", "office": r"офис",
    "plot": r"земельный\s+участок|участок|з/у|уч",
}
_LOCATOR_ALT = "|".join(f"(?P<{kind}>{label})" for kind, label in _LOCATORS.items())
_LOCATOR = re.compile(rf"(?<!\w)(?:{_LOCATOR_ALT})\.?\s*№?\s*(?P<number>{_NUM}|[а-яёa-z])(?=\s|[,;]|$)", re.I)
_QUARTER = re.compile(r"(?<![\d:])\d{1,2}:\d{1,2}:\d{4,9}(?![\d:])")
_DISTANCE = re.compile(r"(?:примерно\s+|около\s+)?\d+(?:[.,]\d+)?\s*(?:км|метр(?:ов|а)?|м)\.?\s*(?:(?:[^,;]{0,40}?\s+)?(?:от|до)\s+(?:ориентир\w*|[^,;]+)|(?:севернее|южнее|западнее|восточнее)\s+[^,;]+)", re.I)
_ORIENTATION = re.compile(r"\b(?:ориентир\w*|относительно|вблизи|напротив|рядом\s+с|около|в\s+границах|за\s+пределами)\b", re.I)
_DISTRICT = r"муниципальный\s+(?:район|округ)|городской\s+округ|район|р-н\.?|м\.\s*р-н\.?|м\.\s*о\.?|г\.\s*о\.?|с\.\s*п\.?"
_LOCALITIES = {
    "город": r"город|г", "деревня": r"деревня|д", "село": r"село|с",
    "поселок": r"пос[её]лок|пос|п", "пгт": r"пос[её]лок\s+городского\s+типа|пгт",
    "рабочий поселок": r"рабочий\s+пос[её]лок|р\.\s*п",
    "хутор": r"хутор|х", "станица": r"станица|ст-ца",
}
_LOCALITY_ALT = "|".join(f"(?P<l{i}>{label})" for i, label in enumerate(_LOCALITIES.values()))
_LOCALITY = re.compile(rf"^(?:{_LOCALITY_ALT})(?:\.\s*|\s+)(?P<name>[^\d,;][^,;]*)$", re.I)
_SNT = re.compile(r"^(?:(?:территория|тер\.)\s+)?(снт|днт|днп|тсн|садоводческое\s+некоммерческое\s+товарищество)\.?\s+[«\"]?(.+?)[»\"]?$", re.I)
_ROLE_FIELDS = {
    "адрес имущества": "object", "адрес объекта": "object",
    "местонахождение имущества": "object", "место нахождения имущества": "object",
    "адрес должника": "debtor", "место нахождения должника": "debtor",
    "адрес организатора": "organizer", "адрес организатора торгов": "organizer",
    "место ознакомления": "inspection", "адрес места ознакомления": "inspection",
    "адрес ознакомления с имуществом": "inspection",
    "object_address": "object", "debtor_address": "debtor",
    "organizer_address": "organizer", "inspection_address": "inspection",
}
_ROLE_LABEL = re.compile(
    r"(?<!\w)(" + "|".join(re.escape(k) for k in sorted(_ROLE_FIELDS, key=len, reverse=True)) + r")\s*:", re.I,
)
_LABELS = {
    "house": "дом", "holding": "владение", "corpus": "корпус", "building": "строение",
    "litera": "литера", "apartment": "квартира", "premise": "помещение",
    "room": "комната", "office": "офис", "plot": "участок",
}


def _normal(value: str) -> str:
    return " ".join(value.casefold().split())


@dataclass(frozen=True)
class Component:
    kind: str
    value: str
    evidence: str


@dataclass(frozen=True)
class SearchVariant:
    scope: str
    query: str


@dataclass(frozen=True)
class StructuredAddress:
    original: str
    role: str
    region_code: str | None
    region_hint: str | None
    components: tuple[Component, ...]
    cadastral_numbers: tuple[str, ...]
    cadastral_quarters: tuple[str, ...]
    orientation: str | None
    distances: tuple[str, ...]
    ambiguity: tuple[str, ...]
    variants: tuple[SearchVariant, ...]
    identity_key: tuple[str, ...] | None

    def to_dict(self) -> dict:
        return asdict(self)


def _region(part: str) -> str | None:
    part = re.sub(r"^(?:обл\.?|область)\s+(.+)$", r"\1 область", part, flags=re.I)
    # A bare number is not a region code without an explicit region field.
    return normalize_region_code(part) if not part.isdecimal() else None


def _location_parts(value: str) -> list[str]:
    # Keep original evidence segments; split only at explicit delimiters,
    # or between an explicitly labelled street and building locator.
    return [part.strip(" .") for part in re.split(r"[,;\n]+", value) if part.strip(" .")]


def structure_address(value: str | None, *, role: str = "unverified", region_hint: str | None = None) -> StructuredAddress:
    if role not in {"object", "debtor", "organizer", "inspection", "unverified"}:
        raise ValueError("unknown address role")
    original = value or ""
    text = " ".join(original.split())
    reasons: set[str] = set()
    components: list[Component] = []
    cadastral = tuple(extract_cadastral_numbers(text))
    quarters = tuple(dict.fromkeys(_QUARTER.findall(text)))
    distances = tuple(m.group() for m in _DISTANCE.finditer(text))
    orientation = text if _ORIENTATION.search(text) or distances else None
    if orientation:
        reasons.add("relative_location_not_exact")
    if quarters:
        reasons.add("cadastral_quarter_not_object")
    if len(cadastral) > 1:
        reasons.add("multiple_cadastral_numbers")
    if _ROLE_LABEL.search(text):
        reasons.add("mixed_role_labels")
    # The address of a landmark is not the house of the subject.
    locator_text = text
    if orientation:
        first = _ORIENTATION.search(text)
        distance = _DISTANCE.search(text)
        start = min(m.start() for m in (first, distance) if m)
        locator_text = text[:start].rstrip(",; ")
    # Remove only complete, recognisable non-location annotations. Keep
    # their exact original words separately, never confuse "кв.м" with a flat.
    for pattern in (
        r",\s*(?:общей площадью|площадью)\s+\d+(?:[.,]\d+)?\s*(?:кв\.\s*м\.?|м²)\s*$",
        r"\s*\(\d+ этаж \d+-этажного панельного дома\)\s*$",
    ):
        match = re.search(pattern, locator_text, re.I)
        if match:
            components.append(Component("annotation", match.group().strip(" ,"), match.group()))
            locator_text = locator_text[:match.start()]
    locator_text = _QUARTER.sub("", locator_text)
    for number in cadastral:
        locator_text = locator_text.replace(number, "")
    regions: set[str] = set()
    for part in _location_parts(locator_text):
        # Exact non-address suffix found in the saved source field. Preserve
        # the original in the audit; do not send legal notes as a search query.
        if re.fullmatch(r"вид собственности:\s*индивидуальная", part, re.I):
            components.append(Component("annotation", part, part))
            continue
        code = _region(part)
        if not code and _normal(part) == "рт" and normalize_region_code(region_hint) == "16":
            code = "16"
        if code:
            regions.add(code)
            components.append(Component("region", REGIONS_BY_CODE[code].name, part))
            # Federal cities are simultaneously subject and locality.
            if code in {"77", "78", "92"}:
                components.append(Component("locality", REGIONS_BY_CODE[code].name, part))
            continue
        if part.casefold() in {"россия", "рф", "российская федерация", "russia"} or re.fullmatch(r"\d{6}", part):
            continue
        district = re.fullmatch(rf"(.+?)\s+(?:{_DISTRICT})|(?:{_DISTRICT})\s+(.+)", part, re.I)
        if district:
            kind = "rural_settlement" if re.search(r"^с\.\s*п\.?",part,re.I) else "district"
            components.append(Component(kind, part, part))
            continue
        snt = _SNT.fullmatch(part)
        if snt:
            components.append(Component("snt", f"{snt[1].upper()} {snt[2]}", part))
            continue
        # A street segment can include an explicit numbered house before the
        # next comma. Do not truncate unrecognised segments.
        locators = list(_LOCATOR.finditer(part))
        prefix = part[:locators[0].start()].strip() if locators else part
        street = property_street(prefix) if prefix else None
        if street:
            if re.search(r"\b(?:район|р-н|шоссе|проспект|улица|переулок)\b", street[1],re.I):
                reasons.add("nested_street_or_district")
            components.append(Component("street", " ".join(street), prefix))
        elif prefix:
            locality = _LOCALITY.fullmatch(prefix)
            reverse_locality = re.fullmatch(r"([^,;]+?)\s+(город|деревня|село|пос[её]лок)", prefix, re.I)
            if locality:
                kind = next(k for i, k in enumerate(_LOCALITIES) if locality[f"l{i}"])
                components.append(Component("locality", f"{kind} {locality['name']}", prefix))
            elif reverse_locality:
                components.append(Component("locality", f"{reverse_locality[2].casefold()} {reverse_locality[1]}", prefix))
            elif re.fullmatch(_NUM, prefix, re.I) and components and components[-1].kind == "street":
                components.append(Component("unlabelled_locator", re.sub(r"\s+", "", prefix), prefix))
                reasons.add("unlabelled_house_token")
            else:
                reasons.add("unparsed_component")
        if locators:
            cursor = len(part[:locators[0].start()])
            for match in locators:
                if part[cursor:match.start()].strip(" ,;"):
                    reasons.add("unparsed_component")
                kind = next(k for k in _LOCATORS if match[k])
                number = re.sub(r"\s+", "", match["number"])
                if kind not in {"litera", "corpus", "building"} and not number[0].isdigit():
                    reasons.add("non_numeric_locator")
                components.append(Component(kind, number, match.group()))
                cursor = match.end()
            if part[cursor:].strip(" ,;."):
                reasons.add("unparsed_component")
    hint_code = normalize_region_code(region_hint)
    cad_codes = {region_code_from_cadastral_number(n) for n in cadastral} - {None}
    if len(regions) > 1 or (hint_code and regions and regions != {hint_code}) or (regions and cad_codes and regions != cad_codes):
        reasons.add("region_conflict")
    if not regions:
        reasons.add("region_not_explicit")
    region = next(iter(regions)) if len(regions) == 1 else None
    by_kind: dict[str, set[str]] = {}
    for comp in components:
        by_kind.setdefault(comp.kind, set()).add(_normal(comp.value))
    if any(len(values) > 1 for kind, values in by_kind.items() if kind != "annotation"):
        reasons.add("multiple_component_values")
    if {"house", "holding"} <= by_kind.keys() or (("house" in by_kind or "holding" in by_kind) and "plot" in by_kind):
        reasons.add("multiple_asset_locators")
    if any(k in by_kind for k in ("corpus", "building", "litera", "apartment", "premise", "room", "office")) and not any(k in by_kind for k in ("house", "holding")):
        reasons.add("unanchored_subbuilding_or_unit")
    if not any(k in by_kind for k in ("house", "holding", "plot")):
        reasons.add("property_locator_missing")
    if "locality" not in by_kind:
        reasons.add("locality_missing")
    if role != "object":
        reasons.add("role_not_object")
    variants: list[SearchVariant] = []
    key = None
    if not reasons and region and ("street" in by_kind or "snt" in by_kind or "plot" in by_kind):
        values = []
        for k in ("region", "district", "rural_settlement", "locality", "snt", "street", "house", "holding", "corpus", "building", "litera", "plot", "apartment", "premise", "room", "office"):
            if k in by_kind:
                val = next(c.value for c in components if c.kind == k)
                values.append((k, val))
        def query(fields):
            return ", ".join(f"{_LABELS[k]} {v}" if k in _LABELS else v for k, v in fields)
        variants.append(SearchVariant("exact_address_candidate", query(values)))
        units = {"apartment", "premise", "room", "office"}
        if units & by_kind.keys():
            variants.append(SearchVariant("building_only_not_unit", query([(k,v) for k,v in values if k not in units])))
        key = tuple(f"{k}={_normal(v)}" for k, v in values)
    elif not reasons:
        reasons.add("street_or_named_territory_missing")
    if quarter := (quarters[0] if len(quarters) == 1 else None):
        variants.append(SearchVariant("cadastral_quarter_area_only", quarter))
    return StructuredAddress(original, role, region, region_hint, tuple(components), cadastral, quarters,
                             orientation, distances, tuple(sorted(reasons)), tuple(variants), key)


def address_roles(fields: Mapping[str, str]) -> dict[str, tuple[StructuredAddress, ...]]:
    """Keep explicit field labels separate; generic addresses are unverified.

    The caller must supply scoped native labels, not remap a generic 'address'
    to property. Multiple contradictory assertions are retained separately.
    """
    result: dict[str, list[StructuredAddress]] = {}
    for label, value in fields.items():
        role = _ROLE_FIELDS.get(_normal(label), "unverified")
        # If a field contains mixed exact labels, keep it unverified rather
        # than interpreting another actor's address as the object's.
        parsed = structure_address(value, role=role)
        result.setdefault(role, []).append(parsed)
    return {key: tuple(values) for key, values in result.items()}


def labeled_address_roles(text: str) -> dict[str, tuple[StructuredAddress, ...]]:
    """Extract only explicit role-labelled clauses separated by lines/semicolon.

    Generic prose and embedded actor addresses remain unverified. Multiple
    assertions for one role are returned separately, never ranked or merged.
    """
    result: dict[str, list[StructuredAddress]] = {}
    for clause in re.split(r"[;\n]", text):
        match = _ROLE_LABEL.match(clause.lstrip())
        if not match:
            continue
        role = _ROLE_FIELDS[_normal(match[1])]
        value = clause.lstrip()[match.end():].strip()
        if value:
            result.setdefault(role, []).append(structure_address(value, role=role))
    return {key: tuple(values) for key, values in result.items()}


def object_address_consensus(claims: tuple[StructuredAddress, ...]) -> str:
    """Compare separately evidenced claims without picking either address.

    Equality is only of structured address components, not physical object
    identity. Unknown/relative/role-unverified claims never establish consensus.
    """
    if not claims or any(c.role != "object" or c.identity_key is None for c in claims):
        return "unverified_or_ambiguous"
    keys = {c.identity_key for c in claims}
    return "same_address_components" if len(keys) == 1 else "conflicting_address_components"
