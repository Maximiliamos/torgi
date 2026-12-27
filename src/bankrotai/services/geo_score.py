from __future__ import annotations
import re
from typing import TYPE_CHECKING
from bankrotai.services.geo_feature_precision import expected_locality_name
if TYPE_CHECKING:
    from bankrotai.geo import CadastralObjectResult

def geocoding_result_quality_score(
    result: CadastralObjectResult | None,
    *,
    cadastral_number: str | None,
    address: str | None,
    region_name: str | None,
    region_code: str | None = None,
) -> int:
    """Score an accepted coordinate for audit/ranking without weakening validation."""
    if result is None or result.lat is None or result.lon is None:
        return 0

    confidence_scores = {
        "high": 45,
        "medium": 35,
        "low": 15,
        "none": 0,
        "unknown": 0,
    }
    score = confidence_scores.get(str(result.confidence or "").casefold(), 20)
    source = str(result.source or "").casefold()
    if source.startswith("nspd") or source.startswith("ik12"):
        score += 20
    elif source in {"photon", "nominatim", "address_geocoder", "yandex"}:
        score += 10

    expected_cad = re.sub(r"\s+", "", str(cadastral_number or ""))
    observed_cad = re.sub(r"\s+", "", str(result.cadastral_number or ""))
    if expected_cad and observed_cad:
        score += 15 if expected_cad == observed_cad else -30

    expected_locality = expected_locality_name(address)
    observed_address = str(result.address or "").casefold()
    if expected_locality and observed_address:
        score += 10 if expected_locality in observed_address else -15

    from bankrotai.regions import normalize_region_code, region_code_from_text

    expected_region = normalize_region_code(region_code)
    if expected_region is None and region_name:
        expected_region = normalize_region_code(region_name)
    if expected_region and observed_address:
        observed_region = region_code_from_text(result.address)
        if observed_region:
            score += 10 if observed_region == expected_region else -20

    from bankrotai.geo import validate_geocoding_result
    valid, _reason = validate_geocoding_result(
        result,
        cadastral_number=cadastral_number,
        address=address,
        region_name=region_name,
        region_code=region_code,
    )
    if valid:
        score += 15
    else:
        score = min(score, 49)
    return max(0, min(100, int(score)))
