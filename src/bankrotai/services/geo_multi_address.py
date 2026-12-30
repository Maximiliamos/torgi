"""Address-only points for lots with more than one cadastral object."""

import re

from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number, region_code_from_text
from bankrotai.services.geo_feature_precision import (
    address_precision_rejection,
    expected_locality_name,
    property_number,
    property_street,
    whole_locality_match,
)


def building_query(address):
    if not address:
        return address
    address = re.sub(r"^\d{6},\s*", "", address)
    # Strip only a terminal list explicitly labelled as rooms, never house ranges.
    address = re.sub(
        r",\s*помещения\s+\d+(?:\s*[-–—,]\s*\d+)*(?:\.\s*Количество:\s*\d+)?\.?\s*\Z",
        "", address, flags=re.I,
    )
    # Photon indexes the short street name in Tomsk.
    if expected_locality_name(address) == "томск":
        address = re.sub(r"(,\s*(?:ул\.?|улица)\s+)Александра\s+(?=Угрюмова,)", r"\1", address, flags=re.I)
    return address


def common_region(primary, alternatives, address, region_code, region_name):
    address = building_query(address)
    if (
        not address
        or len(address) > 320
        or re.search(
            r"[;\n|]|\d+\s*:\s*\d+|\b(?:либо|или|и|дома|участок|участки|офис организатора)\b|\d\s*[-–—]\s*\d",
            address,
            re.I,
        )
    ):
        return None
    numbers = {re.sub(r"\s+", "", n) for n in [primary, *(alternatives or [])] if n and n.strip()}
    regions = {region_code_from_cadastral_number(n) for n in numbers}
    if len(numbers) < 2 or len(regions) != 1 or None in regions:
        return None
    region = regions.pop()
    if any(
        code and code != region
        for code in (
            normalize_region_code(region_code),
            region_code_from_text(region_name or ""),
            region_code_from_text(address),
        )
    ):
        return None
    return region if common_region_address(address) else None


def common_region_address(address):
    if re.search(r"[;\n|]|\b(?:либо|или|и|дома)\b|\d\s*[-–—]\s*\d", address, re.I):
        return False
    if not (expected_locality_name(address) and property_street(address) and property_number(address)):
        return False
    if sum(bool(property_street(part)) for part in address.split(",")) != 1:
        return False
    if (
        len(
            re.findall(
                r"(?<!\w)(?:д(?:ом)?|вл(?:адение)?|зд(?:ание)?)\.?\s*№?\s*\d|(?:^|,)\s*\d+(?:/\d+)?(?=\s*[,а-я]|$)",
                address,
                re.I,
            )
        )
        != 1
    ):
        return False
    return True


def verified_point(result, address, region, region_name):
    from bankrotai.geo import validate_geocoding_result

    address = building_query(address)

    if (
        not region
        or not result
        or result.source not in {"photon", "nominatim", "nspdmps"}
        or result.cadastral_number
        or result.has_boundary
        or result.geometry_json
        or not result.address
        or not common_region_address(result.address)
        or address_precision_rejection(address, result.address)
        or not whole_locality_match(expected_locality_name(address), result.address)
    ):
        return False
    return validate_geocoding_result(
        result, cadastral_number=None, address=address, region_code=region, region_name=region_name
    )[0]


def resolve_identity_error(
    identity_error, primary, cadastral_numbers, address, region_code, region_name, bulk
):
    """Only attempt a shared address. Never choose a component or infer it from prose."""
    from bankrotai.geo import CadastralObjectResult, resolve_lot_geo

    if identity_error == "ambiguous_cadastral_identity":
        region = common_region(primary, cadastral_numbers, address, region_code, region_name)
        if region:
            point = resolve_lot_geo(
                address=building_query(address),
                region_name=region_name,
                region_code=region,
                bulk=bulk,
                # Do not opt compound lots into the licensed building-only Yandex fallback.
            )
            if point is not None and verified_point(point, address, region, region_name):
                point.attempts = list(point.attempts or []) + [
                    {"source": "multi_asset_address", "valid": True, "reason": "verified_house"}
                ]
                return point
            if point is not None and point.lat is None:
                return point
            identity_error = "multi_asset_address_unverified"
    return CadastralObjectResult(
        query="",
        source="geocoding_chain",
        confidence="none",
        status="GEOCODING_FAILED",
        error=f"validation:{identity_error}",
        attempts=[{"source": "cadastral_identity", "valid": False, "reason": identity_error}],
    )
