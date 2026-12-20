"""Interpret the exact NSPD cadastral feature separately from HTTP transport."""
from __future__ import annotations

from typing import TYPE_CHECKING

from bankrotai.services.cadastral_identity import is_nspd_address_point
from bankrotai.services.geo_cadastral_properties import CADASTRAL_RE, normalize_nspd_props
from bankrotai.services.geo_geometry import centroid_from_geometry, geometry_to_wgs84

if TYPE_CHECKING:
    from bankrotai.geo import CadastralObjectResult


def exact_nspd_result(feature: dict, query: str) -> CadastralObjectResult:
    from bankrotai.geo import CadastralObjectResult

    props = feature.get("properties") or {}
    expected_cadastral = query if CADASTRAL_RE.match(query.replace(" ", "")) else ""
    info = normalize_nspd_props(props, expected_cadastral)
    observed_text = str(info.get("Кадастровый номер") or "").replace(" ", "")
    observed_cadastral: str | None = (
        observed_text
        if CADASTRAL_RE.match(observed_text)
        else (expected_cadastral or None)
    )
    info["Кадастровый номер"] = observed_cadastral
    if is_nspd_address_point(feature):
        return CadastralObjectResult(
            query=query, cadastral_number=observed_cadastral,
            object_type=info.get("Вид объекта недвижимости"), address=info.get("Адрес"),
            source="nspd", confidence="none", info=info, raw=feature,
            error="approximate_provider_point", status="GEOCODING_FAILED",
        )
    geometry = geometry_to_wgs84(feature.get("geometry"))
    lat, lon = centroid_from_geometry(geometry)

    if lat is None or lon is None:
        return CadastralObjectResult(
            query=query,
            cadastral_number=observed_cadastral,
            object_type=info.get("Вид объекта недвижимости"),
            title=info.get("Наименование") or info.get("Назначение") or info.get("Вид объекта недвижимости"),
            address=info.get("Адрес"),
            source="nspd",
            confidence="low",
            info=info,
            raw=feature,
            error="Объект найден в НСПД, но координаты не получены",
        )

    geometry_json = geometry if geometry and geometry.get("type") != "Point" else None
    return CadastralObjectResult(
        query=query,
        cadastral_number=observed_cadastral,
        object_type=info.get("Вид объекта недвижимости"),
        title=info.get("Наименование") or info.get("Назначение") or info.get("Вид объекта недвижимости"),
        address=info.get("Адрес"),
        lat=lat,
        lon=lon,
        geometry_json=geometry_json,
        has_boundary=bool(geometry_json),
        source="nspd",
        confidence="high" if geometry_json else "medium",
        info=info,
        raw=feature,
    )
