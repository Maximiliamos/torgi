from __future__ import annotations

from datetime import datetime
from dataclasses import dataclass, field
from copy import deepcopy
from typing import Any, Callable
import concurrent.futures
import hashlib
import logging
import math
import os
import re
import time
import threading

import requests
from requests.exceptions import SSLError
from sqlalchemy.orm import Session

from bankrotai.services.geo_score import geocoding_result_quality_score as geocoding_result_quality_score
from bankrotai.db import LotGeoSnapshot, ProcessedLot, SourceLot, distance_km
from bankrotai.core import get_settings, utc_now
from bankrotai.region_sanity import coordinate_region_sanity_rejection_reason
from bankrotai.services.cadastral_identity import pick_nspd_feature, pick_pkk_feature
from bankrotai.services.geo_cadastral_properties import (
    CADASTRAL_RE as CADASTRAL_RE,
    normalize_nspd_props as normalize_nspd_props,
    normalize_pkk_attrs as normalize_pkk_attrs,
)
from bankrotai.services.geo_address_candidates import (
    build_geocoding_address_candidates,
    extract_best_numbered_address,
    extract_explicit_source_coordinates,
    is_incomplete_address,
    is_region_only_address,
)
from bankrotai.services.geo_transport import cadastral_get
from bankrotai.services.geo_resilience import (
    GeoProviderUnavailable, classify_transport_exception,
    record_provider_failure,
    record_provider_success,
    require_provider,
)
from bankrotai.services.geo_feature_precision import (
    address_fields, photon_result, nominatim_address_matches, address_precision_rejection, expected_locality_name, explicit_municipal_district, normalize_house, property_number, property_street, whole_locality_match,
)

logger = logging.getLogger(__name__)


REQUEST_TIMEOUT = (get_settings().external_connect_timeout, get_settings().external_read_timeout)
# Cadastre providers are optional read dependencies behind a 10-second edge
# deadline. Keep each provider attempt bounded so an unavailable PKK followed
# by an unavailable NSPD still returns a controlled result before that deadline.
CADASTRAL_REQUEST_TIMEOUT = (
    min(get_settings().external_connect_timeout, 2.0),
    min(get_settings().external_read_timeout, 3.0),
)
NSPD_REFERER = "https://nspd.gov.ru/map?thematic=PKK"
NOMINATIM_MIN_REQUEST_INTERVAL = 1.05
CADASTRAL_MIN_REQUEST_INTERVAL = 0.35
CADASTRAL_CIRCUIT_BREAK_SECONDS = 300.0
INTERACTIVE_CADASTRAL_CACHE_SECONDS = 21_600.0
INTERACTIVE_CADASTRAL_CACHE_MAX_ENTRIES = 2_048
INTERACTIVE_CADASTRAL_HARD_DEADLINE_SECONDS = 7.5
INTERACTIVE_NSPD_BUDGET_SECONDS = 3.2
INTERACTIVE_NSPD_HEDGE_DELAY_SECONDS = 1.1
INTERACTIVE_NSPD_CONNECT_TIMEOUT = 0.65
INTERACTIVE_NSPD_READ_TIMEOUT = 2.2
INTERACTIVE_NSPD_RETRY_READ_TIMEOUT = 0.9
INTERACTIVE_IK12_BUDGET_SECONDS = 4.8
INTERACTIVE_IK12_CONNECT_TIMEOUT = 0.7
INTERACTIVE_IK12_READ_TIMEOUT = 1.2
INTERACTIVE_IK12_POW_BUDGET_SECONDS = 2.2
NSPD_WMS_LAYERS = (("building", "36049"), ("land_plot", "36048"))


class NSPDTLSVerificationError(RuntimeError):
    pass


def nspd_tls_verify() -> bool | str:
    settings = get_settings()
    if settings.app_env == "production":
        return settings.nspd_ca_bundle or True
    if settings.nspd_allow_insecure_debug:
        logger.warning("NSPD TLS verification is disabled by explicit local debug configuration")
        return False
    return settings.nspd_ca_bundle or True


def _bounded_request_timeout(
    deadline_monotonic: float,
    *,
    connect_cap: float,
    read_cap: float,
) -> tuple[float, float]:
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0.2:
        raise TimeoutError("provider deadline exhausted")
    connect_timeout = min(connect_cap, max(0.1, min(remaining * 0.35, remaining - 0.1)))
    read_timeout = min(read_cap, max(0.1, remaining - connect_timeout - 0.05))
    return (connect_timeout, read_timeout)


@dataclass
class CadastralObjectResult:
    query: str
    cadastral_number: str | None = None
    object_type: str | None = None
    title: str | None = None
    address: str | None = None

    lat: float | None = None
    lon: float | None = None

    geometry_json: dict | None = None
    has_boundary: bool = False

    source: str = "unknown"
    confidence: str = "low"

    info: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    status: str = "GEOCODED"
    attempts: list[dict[str, Any]] = field(default_factory=list)
    cache_observed_at: datetime | None = None


IK12_API_BASE = "https://api.roscadastres.com/pkk_files"
IK12_MAX_NONCE = 5_000_000
CITY_SANITY_ANCHORS = {
    "ярославл": (57.6261, 39.8845, 45.0),
    "москв": (55.7558, 37.6176, 90.0),
    "санкт-петербург": (59.9343, 30.3351, 75.0),
}

class IK12Geocoder:
    """Minimal HTTP client for the public IK12 cadastral map challenge API."""

    def __init__(self) -> None:
        self.session = requests.Session()

    @staticmethod
    def _solve_pow(
        timestamp: int,
        query: str,
        threshold: int,
        *,
        deadline_monotonic: float | None = None,
    ) -> int:
        prefix = f"{timestamp}{query}".encode()
        for nonce in range(IK12_MAX_NONCE):
            if (
                deadline_monotonic is not None
                and nonce % 4096 == 0
                and time.monotonic() >= deadline_monotonic
            ):
                raise TimeoutError("IK12 proof-of-work deadline exhausted")
            digest = hashlib.sha256(prefix + str(nonce).encode()).digest()
            if int.from_bytes(digest[:4], "big") < threshold:
                return nonce
        raise RuntimeError("IK12 proof-of-work limit exceeded")

    def search_by_cadastral_number(
        self,
        cadastral_number: str,
        *,
        deadline_monotonic: float | None = None,
    ) -> CadastralObjectResult | None:
        require_provider("ik12", external=True)
        started = time.monotonic()
        hard_deadline = deadline_monotonic or (started + INTERACTIVE_IK12_BUDGET_SECONDS)
        hard_deadline = min(hard_deadline, started + INTERACTIVE_IK12_BUDGET_SECONDS)
        try:
            token_timeout = _bounded_request_timeout(
                hard_deadline,
                connect_cap=INTERACTIVE_IK12_CONNECT_TIMEOUT,
                read_cap=INTERACTIVE_IK12_READ_TIMEOUT,
            )
            token_response = self.session.get(
                f"{IK12_API_BASE}/token.php",
                params={"query": cadastral_number, "action": "search"},
                timeout=token_timeout,
            )
            token_response.raise_for_status()
            token = token_response.json()

            pow_deadline = min(
                hard_deadline,
                time.monotonic() + INTERACTIVE_IK12_POW_BUDGET_SECONDS,
            )
            nonce = self._solve_pow(
                int(token["timestamp"]),
                cadastral_number,
                int(token["threshold"]),
                deadline_monotonic=pow_deadline,
            )
            elapsed = max(1, round((time.monotonic() - started) * 1000))

            response_timeout = _bounded_request_timeout(
                hard_deadline,
                connect_cap=INTERACTIVE_IK12_CONNECT_TIMEOUT,
                read_cap=INTERACTIVE_IK12_READ_TIMEOUT,
            )
            response = self.session.get(
                f"{IK12_API_BASE}/search3.php",
                params={
                    "query": cadastral_number,
                    "action": "search",
                    "type": 1,
                    "timestamp": token["timestamp"],
                    "hash": token["hash"],
                    "threshold": token["threshold"],
                    "version": token["version"],
                    "nonce": nonce,
                    "elapsed": elapsed,
                },
                timeout=response_timeout,
            )
            response.raise_for_status()
            payload = response.json()
            record_provider_success("ik12", latency_ms=(time.monotonic() - started) * 1000)
        except TimeoutError as exc:
            record_provider_failure("ik12", "read_timeout", latency_ms=(time.monotonic() - started) * 1000)
            logger.warning("IK12 deadline exhausted for %s: %s", cadastral_number, exc)
            raise GeoProviderUnavailable("ik12", "read_timeout", str(exc)) from exc
        except requests.RequestException as exc:
            category = classify_transport_exception(exc)
            record_provider_failure("ik12", category, latency_ms=(time.monotonic() - started) * 1000)
            logger.warning("IK12 request failed for %s: %s", cadastral_number, exc)
            raise GeoProviderUnavailable("ik12", category, str(exc)) from exc
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            record_provider_failure("ik12", "provider_protocol", latency_ms=(time.monotonic() - started) * 1000)
            logger.warning("IK12 response failed for %s: %s", cadastral_number, exc)
            raise GeoProviderUnavailable("ik12", "provider_protocol", str(exc)) from exc

        features = (payload.get("object_data") or {}).get("features") or []
        expected = cadastral_number.replace(" ", "")
        feature = next(
            (item for item in features if str((item.get("attrs") or {}).get("cn") or "").replace(" ", "") == expected),
            None,
        )
        if feature is None:
            return None

        attrs = feature.get("attrs") or {}
        raw_type = str(
            payload.get("object_type")
            or attrs.get("type_name")
            or attrs.get("type")
            or attrs.get("obj_type")
            or ""
        ).casefold()
        kind = "building" if raw_type == "5" or "здан" in raw_type or "building" in raw_type else "land_plot"
        info = normalize_pkk_attrs(attrs, expected, kind)

        center = feature.get("center") or {}
        geometry = geometry_to_wgs84(feature.get("geometry"))
        lat, lon = centroid_from_geometry(geometry)
        if "x" in center and "y" in center:
            lon, lat = web_mercator_to_wgs84(float(center["x"]), float(center["y"]))
        if lat is None or lon is None:
            return CadastralObjectResult(
                query=cadastral_number,
                cadastral_number=expected,
                object_type=info.get("Вид объекта недвижимости"),
                title=info.get("Наименование") or info.get("Назначение"),
                address=info.get("Адрес"),
                source="ik12_cadastral",
                confidence="low",
                raw=feature,
                info=info,
                error="Объект найден в резервном кадастровом источнике, но координаты не получены",
            )

        geometry_json = geometry if geometry and geometry.get("type") != "Point" else None
        return CadastralObjectResult(
            query=cadastral_number,
            cadastral_number=expected,
            object_type=info.get("Вид объекта недвижимости"),
            title=info.get("Наименование") or info.get("Назначение") or info.get("Вид объекта недвижимости"),
            address=info.get("Адрес"),
            lat=lat,
            lon=lon,
            geometry_json=geometry_json,
            has_boundary=bool(geometry_json),
            source="ik12_cadastral",
            confidence="high",
            raw=feature,
            info=info,
        )


class CadastralGeocoder:
    """
    Кадастровый поиск и геокодинг.
    Всё держим в geo.py, без отдельного cadastre.py.
    """

    FEATURE_TYPES = {
        "land_plot": 1,
        "building": 5,
    }

    def __init__(self):
        self.base_url = "https://pkk.rosreestr.ru/api/features"
        self.nspd_search_url = "https://nspd.gov.ru/api/geoportal/v2/search/geoportal"
        self.last_request_time = 0.0
        self._rate_lock = threading.Lock()
        self._pkk_request_lock = threading.Lock()
        self._nspd_request_lock = threading.BoundedSemaphore(get_settings().geo_nspd_concurrency)
        self._pkk_disabled_until = 0.0
        self._nspd_disabled_until = 0.0
        self._interactive_cache: dict[str, tuple[float, CadastralObjectResult]] = {}
        self._interactive_cache_lock = threading.Lock()

    def _circuit_available(self, service: str) -> bool:
        return time.monotonic() >= getattr(self, f"_{service}_disabled_until")

    def _open_circuit(self, service: str) -> None:
        setattr(
            self,
            f"_{service}_disabled_until",
            time.monotonic() + CADASTRAL_CIRCUIT_BREAK_SECONDS,
        )

    def _rate_limit(self):
        with self._rate_lock:
            elapsed = time.monotonic() - self.last_request_time
            if elapsed < CADASTRAL_MIN_REQUEST_INTERVAL:
                time.sleep(CADASTRAL_MIN_REQUEST_INTERVAL - elapsed)
            self.last_request_time = time.monotonic()

    @staticmethod
    def _cache_key(prefix: str, value: str) -> str:
        return f"{prefix}:{' '.join((value or '').casefold().split())}"

    def _cache_get(self, key: str) -> CadastralObjectResult | None:
        now = time.monotonic()
        with self._interactive_cache_lock:
            item = self._interactive_cache.get(key)
            if item is None:
                return None
            stored_at, value = item
            if now - stored_at > INTERACTIVE_CADASTRAL_CACHE_SECONDS:
                self._interactive_cache.pop(key, None)
                return None
            return deepcopy(value)

    def _cache_put(self, key: str, value: CadastralObjectResult) -> None:
        if not value.cadastral_number or value.lat is None or value.lon is None:
            return
        with self._interactive_cache_lock:
            self._interactive_cache[key] = (time.monotonic(), deepcopy(value))
            while len(self._interactive_cache) > INTERACTIVE_CADASTRAL_CACHE_MAX_ENTRIES:
                self._interactive_cache.pop(next(iter(self._interactive_cache)))

    def _fill_result_address(
        self,
        result: CadastralObjectResult,
        *,
        fallback_address: str | None = None,
    ) -> CadastralObjectResult:
        if result.address:
            return result
        address = (fallback_address or "").strip() or None
        if address is None and result.lat is not None and result.lon is not None:
            try:
                address = PHOTON_GEOCODER.reverse_address(result.lat, result.lon)
            except GeoProviderUnavailable:
                address = None
        if address:
            result.address = address
            if not result.info.get("Адрес"):
                result.info["Адрес"] = address
        return result

    def search(self, query: str) -> CadastralObjectResult:
        q = (query or "").strip()

        if not q:
            return CadastralObjectResult(
                query=q,
                error="Пустой запрос",
                confidence="none",
            )

        if CADASTRAL_RE.match(q):
            return self.search_by_cadastral_number(q)

        return self.search_by_address(q)

    def search_by_cadastral_number(self, cadastral_number: str) -> CadastralObjectResult:
        """Interactive exact lookup with an NSPD-first hedged IK12 fallback."""
        normalized = cadastral_number.replace(" ", "")
        cache_key = self._cache_key("cad", normalized)
        cached = self._cache_get(cache_key)
        if cached is not None:
            cached.attempts.append(
                {"provider": "memory_cache", "outcome": "hit", "elapsed_ms": 0}
            )
            return cached

        started = time.monotonic()
        hard_deadline = started + INTERACTIVE_CADASTRAL_HARD_DEADLINE_SECONDS
        attempts: list[dict[str, Any]] = []
        nspd_error: Exception | None = None
        ik12_error: Exception | None = None
        ik12_started = False

        def provider_call(
            provider: str,
            call: Callable[[], CadastralObjectResult | None],
        ) -> tuple[str, CadastralObjectResult | None, Exception | None, float]:
            call_started = time.monotonic()
            try:
                result = call()
                return (
                    provider,
                    result,
                    None,
                    (time.monotonic() - call_started) * 1000,
                )
            except Exception as exc:
                return (
                    provider,
                    None,
                    exc,
                    (time.monotonic() - call_started) * 1000,
                )

        def valid_exact(result: CadastralObjectResult | None) -> bool:
            return bool(
                result is not None
                and result.cadastral_number == normalized
                and result.confidence != "none"
            )

        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="cadastre-hedge",
        )
        pending: dict[
            concurrent.futures.Future[
                tuple[str, CadastralObjectResult | None, Exception | None, float]
            ],
            str,
        ] = {}

        def call_ik12() -> CadastralObjectResult | None:
            try:
                return IK12_GEOCODER.search_by_cadastral_number(
                    normalized,
                    deadline_monotonic=hard_deadline,
                )
            except TypeError as exc:
                # Preserve compatibility with injected/test adapters that still
                # implement the historical one-argument contract. The failed
                # keyword binding happens before provider work, so this cannot
                # duplicate a network request.
                if "deadline_monotonic" not in str(exc):
                    raise
                return IK12_GEOCODER.search_by_cadastral_number(normalized)

        def submit_ik12() -> None:
            nonlocal ik12_started
            if ik12_started or time.monotonic() >= hard_deadline - 0.25:
                return
            ik12_started = True
            future = executor.submit(
                provider_call,
                "ik12",
                call_ik12,
            )
            pending[future] = "ik12"

        def record_outcome(
            provider: str,
            result: CadastralObjectResult | None,
            error: Exception | None,
            elapsed_ms: float,
        ) -> None:
            if error is not None:
                outcome = f"error:{type(error).__name__}"
            elif valid_exact(result):
                outcome = "success"
            else:
                outcome = "not_found"
            attempts.append(
                {
                    "provider": provider,
                    "outcome": outcome,
                    "elapsed_ms": round(elapsed_ms, 1),
                }
            )

        try:
            nspd_future = executor.submit(
                provider_call,
                "nspd",
                lambda: self._search_nspd_geoportal(
                    normalized,
                    interactive=True,
                    deadline_monotonic=hard_deadline,
                ),
            )
            pending[nspd_future] = "nspd"

            first_wait = min(
                INTERACTIVE_NSPD_HEDGE_DELAY_SECONDS,
                max(0.0, hard_deadline - time.monotonic()),
            )
            try:
                provider, result, error, elapsed_ms = nspd_future.result(
                    timeout=first_wait
                )
                pending.pop(nspd_future, None)
                record_outcome(provider, result, error, elapsed_ms)
                if error is not None:
                    nspd_error = error
                if valid_exact(result):
                    assert result is not None
                    result.attempts.extend(attempts)
                    result = self._fill_result_address(result)
                    self._cache_put(cache_key, result)
                    return result
                # Fast NSPD failure/not-found: start fallback immediately.
                submit_ik12()
            except concurrent.futures.TimeoutError:
                # NSPD is still pending after the hedge delay. Start IK12 in
                # parallel rather than waiting for the full NSPD budget.
                submit_ik12()

            while pending and time.monotonic() < hard_deadline:
                remaining = hard_deadline - time.monotonic()
                done, _ = concurrent.futures.wait(
                    tuple(pending),
                    timeout=max(0.0, remaining),
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                if not done:
                    break

                for future in done:
                    provider = pending.pop(future)
                    try:
                        name, result, error, elapsed_ms = future.result()
                    except Exception as exc:
                        name, result, error, elapsed_ms = provider, None, exc, 0.0
                    record_outcome(name, result, error, elapsed_ms)
                    if name == "nspd" and error is not None:
                        nspd_error = error
                        submit_ik12()
                    elif name == "ik12" and error is not None:
                        ik12_error = error

                    if valid_exact(result):
                        assert result is not None
                        result.attempts.extend(attempts)
                        if time.monotonic() < hard_deadline - 0.25:
                            result = self._fill_result_address(result)
                        self._cache_put(cache_key, result)
                        for loser in pending:
                            loser.cancel()
                        return result

                    if name == "nspd":
                        # NSPD returned no exact object; ensure bounded fallback
                        # still gets a chance within the shared hard deadline.
                        submit_ik12()

            for future in pending:
                future.cancel()
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        attempts.append(
            {
                "provider": "exact_chain",
                "outcome": "deadline_or_exhausted",
                "elapsed_ms": elapsed_ms,
            }
        )

        if nspd_error is not None and ik12_error is not None:
            final_error = (
                "НСПД и резервный кадастровый источник временно недоступны. "
                "Проверка завершена в ограниченный срок."
            )
        elif nspd_error is not None:
            final_error = (
                "НСПД временно недоступна, а резервный кадастровый источник "
                "не вернул точный объект в отведённый срок."
            )
        else:
            final_error = "Объект не найден в доступных кадастровых источниках."

        return CadastralObjectResult(
            query=normalized,
            cadastral_number=normalized,
            source="nspd/ik12",
            confidence="none",
            error=final_error,
            attempts=attempts,
        )

    def search_by_address(self, address: str, *, allow_nominatim: bool = True) -> CadastralObjectResult:
        if is_region_only_address(address):
            return CadastralObjectResult(query=address, address=address, source="address",
                                         confidence="none", error="region_only_address")
        photon_error: GeoProviderUnavailable | None = None
        try:
            result = PHOTON_GEOCODER.geocode(address)
        except GeoProviderUnavailable as exc:
            photon_error = exc
            result = None
        source = "photon" if result else "nominatim"
        if not result and allow_nominatim:
            try:
                result = NOMINATIM_GEOCODER.geocode(address)
            except GeoProviderUnavailable:
                if photon_error is not None:
                    raise photon_error
                raise
        elif not result and photon_error is not None:
            raise photon_error

        if not result:
            return CadastralObjectResult(
                query=address,
                address=address,
                source=source,
                confidence="none",
                error="Адрес не найден",
            )

        return CadastralObjectResult(
            query=address,
            title="Адрес найден",
            address=result.get("matched_address"),
            lat=result.get("centroid_lat"),
            lon=result.get("centroid_lon"),
            source=source,
            confidence=result.get("geo_confidence", "medium"),
            info={
                "Адрес запроса": address,
                "Найденный адрес": result.get("matched_address") or "",
                "Источник": "Local Photon / OpenStreetMap" if source == "photon" else "Nominatim / OpenStreetMap",
                "Примечание": result.get("trace_reason", ""),
            },
        )

    def search_selected_address(self, address: str) -> CadastralObjectResult:
        """Compatibility wrapper for callers that still expect one selected-address result."""
        point = self.search_by_address(address, allow_nominatim=False)
        if point.lat is None or point.lon is None:
            return point
        try:
            objects = self.search_objects_by_point(
                point.lat,
                point.lon,
                fallback_address=point.address or address,
            )
        except (NSPDTLSVerificationError, GeoProviderUnavailable) as exc:
            logger.warning("NSPD point lookup failed for selected address '%s': %s", address, exc)
            return point
        return objects[0] if objects else point

    def search_objects_by_point(
        self,
        lat: float,
        lon: float,
        *,
        fallback_address: str | None = None,
    ) -> list[CadastralObjectResult]:
        """Return all cadastral buildings/land plots at a Photon-selected point via NSPD WMS."""
        require_provider("nspd", external=True)
        radius = 100.0
        mercator_radius = 6_378_137.0
        safe_lat = max(-85.05112878, min(85.05112878, float(lat)))
        x = mercator_radius * math.radians(float(lon))
        y = mercator_radius * math.log(
            math.tan(math.pi / 4.0 + math.radians(safe_lat) / 2.0)
        )
        bbox = f"{x-radius},{y-radius},{x+radius},{y+radius}"

        results: list[CadastralObjectResult] = []
        seen: set[str] = set()
        successful_layers = 0
        provider_errors: list[GeoProviderUnavailable] = []

        for kind, layer_id in NSPD_WMS_LAYERS:
            started = time.monotonic()
            headers = {
                "Referer": f"https://nspd.gov.ru/map?thematic=PKK&active_layers={layer_id}",
                "Origin": "https://nspd.gov.ru",
                "User-Agent": "Mozilla/5.0 BankrotAI/1.0",
                "Accept": "application/json,text/plain,*/*",
            }
            try:
                response = requests.get(
                    f"https://nspd.gov.ru/api/aeggis/v3/{layer_id}/wms",
                    params={
                        "REQUEST": "GetFeatureInfo",
                        "QUERY_LAYERS": layer_id,
                        "SERVICE": "WMS",
                        "VERSION": "1.3.0",
                        "FORMAT": "image/png",
                        "STYLES": "",
                        "LAYERS": layer_id,
                        "INFO_FORMAT": "application/json",
                        "FEATURE_COUNT": 25,
                        "I": 400,
                        "J": 400,
                        "WIDTH": 800,
                        "HEIGHT": 800,
                        "CRS": "EPSG:3857",
                        "BBOX": bbox,
                    },
                    headers=headers,
                    timeout=(1.5, 2.5),
                    verify=nspd_tls_verify(),
                )
                response.raise_for_status()
                payload = response.json()
                successful_layers += 1
                record_provider_success("nspd", latency_ms=(time.monotonic() - started) * 1000)
            except SSLError as exc:
                record_provider_failure("nspd", "tls_error", latency_ms=(time.monotonic() - started) * 1000)
                raise NSPDTLSVerificationError("NSPD WMS TLS certificate verification failed") from exc
            except requests.RequestException as exc:
                category = classify_transport_exception(exc)
                record_provider_failure("nspd", category, latency_ms=(time.monotonic() - started) * 1000)
                provider_errors.append(GeoProviderUnavailable("nspd", category, str(exc)))
                continue
            except (ValueError, AttributeError) as exc:
                record_provider_failure("nspd", "provider_protocol", latency_ms=(time.monotonic() - started) * 1000)
                provider_errors.append(GeoProviderUnavailable("nspd", "provider_protocol", str(exc)))
                continue

            for feature in payload.get("features") or []:
                props = feature.get("properties") or {}
                info = normalize_nspd_props(props, "")
                number = str(info.get("Кадастровый номер") or "").replace(" ", "")
                if not CADASTRAL_RE.match(number) or number in seen:
                    continue

                geometry = geometry_to_wgs84(feature.get("geometry"))
                geometry_json = geometry if geometry and geometry.get("type") != "Point" else None
                feature_lat, feature_lon = centroid_from_geometry(geometry)
                if kind == "building" and not info.get("Вид объекта недвижимости"):
                    info["Вид объекта недвижимости"] = "Здание"
                elif kind == "land_plot" and not info.get("Вид объекта недвижимости"):
                    info["Вид объекта недвижимости"] = "Земельный участок"
                if fallback_address and not info.get("Адрес"):
                    info["Адрес"] = fallback_address

                seen.add(number)
                results.append(
                    CadastralObjectResult(
                        query=fallback_address or number,
                        cadastral_number=number,
                        object_type=info.get("Вид объекта недвижимости"),
                        title=info.get("Наименование") or info.get("Назначение") or info.get("Вид объекта недвижимости"),
                        address=info.get("Адрес") or fallback_address,
                        lat=feature_lat if feature_lat is not None else float(lat),
                        lon=feature_lon if feature_lon is not None else float(lon),
                        geometry_json=geometry_json,
                        has_boundary=bool(geometry_json),
                        source="nspd_wms",
                        confidence="high",
                        info=info,
                        raw=feature,
                    )
                )

        if results:
            return results
        if successful_layers == 0 and provider_errors:
            raise provider_errors[0]
        return []

    def _search_nspd_by_point(
        self,
        lat: float,
        lon: float,
        *,
        fallback_address: str | None = None,
    ) -> CadastralObjectResult | None:
        """Backward-compatible single-result NSPD WMS lookup."""
        results = self.search_objects_by_point(
            lat,
            lon,
            fallback_address=fallback_address,
        )
        return results[0] if results else None

    def _search_pkk_by_point(
        self,
        lat: float,
        lon: float,
        *,
        fallback_address: str | None = None,
    ) -> CadastralObjectResult | None:
        """Bounded legacy PKK fallback for a user-selected address point."""
        if not self._circuit_available("pkk"):
            return None
        with self._pkk_request_lock:
            if not self._circuit_available("pkk"):
                return None
            for kind, feature_type in (("building", 5), ("land_plot", 1)):
                try:
                    response = requests.get(
                        f"{self.base_url}/{feature_type}",
                        params={
                            "text": f"{float(lat)} {float(lon)}",
                            "limit": 10,
                            "tolerance": 2,
                        },
                        timeout=(0.75, 1.25),
                    )
                    response.raise_for_status()
                    data = response.json()
                except requests.RequestException as exc:
                    self._open_circuit("pkk")
                    logger.warning(
                        "PKK point lookup failed for %.6f, %.6f: %s",
                        lat,
                        lon,
                        exc,
                    )
                    return None
                except (ValueError, AttributeError) as exc:
                    logger.warning(
                        "PKK point response failed for %.6f, %.6f: %s",
                        lat,
                        lon,
                        exc,
                    )
                    return None

                features = data.get("features") or []
                for feature in features:
                    attrs = feature.get("attrs") or {}
                    number = str(
                        attrs.get("cn")
                        or attrs.get("cad_num")
                        or attrs.get("cadastralNumber")
                        or ""
                    ).replace(" ", "")
                    if not CADASTRAL_RE.match(number):
                        continue
                    info = normalize_pkk_attrs(attrs, number, kind)
                    if fallback_address and not info.get("Адрес"):
                        info["Адрес"] = fallback_address
                    geometry = geometry_to_wgs84(feature.get("geometry"))
                    geometry_json = geometry if geometry and geometry.get("type") != "Point" else None
                    return CadastralObjectResult(
                        query=fallback_address or number,
                        cadastral_number=number,
                        object_type=info.get("Вид объекта недвижимости"),
                        title=info.get("Наименование") or info.get("Назначение") or info.get("Вид объекта недвижимости"),
                        address=info.get("Адрес") or fallback_address,
                        lat=float(lat),
                        lon=float(lon),
                        geometry_json=geometry_json,
                        has_boundary=bool(geometry_json),
                        source="pkk_point",
                        confidence="high",
                        info=info,
                        raw=feature,
                    )
        return None

    def _search_pkk_feature(
        self,
        cadastral_number: str,
        feature_type: int,
        kind: str,
    ) -> CadastralObjectResult | None:
        url = f"{self.base_url}/{feature_type}"
        params = {"cadastralNumber": cadastral_number}

        if not self._circuit_available("pkk"):
            return None
        with self._pkk_request_lock:
            if not self._circuit_available("pkk"):
                return None
            self._rate_limit()
            try:
                resp = requests.get(url, params=params, timeout=CADASTRAL_REQUEST_TIMEOUT)
                resp.raise_for_status()
                data = resp.json()
            except requests.RequestException as e:
                self._open_circuit("pkk")
                logger.warning("PKK request failed for %s; pausing PKK requests: %s", cadastral_number, e)
                return None
            except Exception as e:
                logger.warning("PKK response failed for %s: %s", cadastral_number, e)
                return None

        return self._parse_pkk_feature(data, cadastral_number, kind)

    def _parse_pkk_feature(
        self,
        data: dict,
        cadastral_number: str,
        kind: str,
    ) -> CadastralObjectResult | None:
        features = data.get("features") or []
        if not features:
            return None

        feature = pick_pkk_feature(features, cadastral_number)
        if feature is None: return None
        attrs = feature.get("attrs") or {}
        center = feature.get("center") or {}
        geometry = feature.get("geometry")

        lat = lon = None

        if "x" in center and "y" in center:
            lon = float(center["x"])
            lat = float(center["y"])
        elif geometry:
            lat, lon = centroid_from_geometry(geometry)

        info = normalize_pkk_attrs(attrs, cadastral_number, kind)

        if lat is None or lon is None:
            return CadastralObjectResult(
                query=cadastral_number,
                cadastral_number=cadastral_number,
                object_type=info.get("Вид объекта недвижимости"),
                source="pkk",
                confidence="low",
                info=info,
                raw=feature,
                error="Объект найден, но координаты не получены",
            )

        geometry_json = to_geojson_geometry(geometry)

        return CadastralObjectResult(
            query=cadastral_number,
            cadastral_number=cadastral_number,
            object_type=info.get("Вид объекта недвижимости") or kind,
            title=info.get("Наименование") or info.get("Назначение") or kind,
            address=info.get("Адрес"),
            lat=lat,
            lon=lon,
            geometry_json=geometry_json,
            has_boundary=bool(geometry_json),
            source="pkk",
            confidence="high",
            info=info,
            raw=feature,
        )

    def _search_nspd_geoportal(
        self,
        query: str,
        *,
        interactive: bool = False,
        deadline_monotonic: float | None = None,
    ) -> CadastralObjectResult | None:
        require_provider("nspd", external=True)
        request_started = time.monotonic()
        nspd_deadline = (
            min(
                deadline_monotonic or (request_started + INTERACTIVE_NSPD_BUDGET_SECONDS),
                request_started + INTERACTIVE_NSPD_BUDGET_SECONDS,
            )
            if interactive
            else None
        )
        headers = {
            "Referer": NSPD_REFERER,
            "User-Agent": "Mozilla/5.0 BankrotAI/1.0",
            "Accept": "application/json,text/plain,*/*",
        }
        params: dict[str, str | int] = {
            "thematicSearchId": 1,
            "query": query,
        }

        if not interactive and not self._circuit_available("nspd"):
            raise GeoProviderUnavailable("nspd", "circuit_open")
        with self._nspd_request_lock:
            if not interactive and not self._circuit_available("nspd"):
                raise GeoProviderUnavailable("nspd", "circuit_open")
            data = None
            max_attempts = 2 if interactive else 1
            for attempt in range(max_attempts):
                attempt_started = time.monotonic()
                try:
                    if interactive:
                        assert nspd_deadline is not None
                        read_cap = (
                            INTERACTIVE_NSPD_READ_TIMEOUT
                            if attempt == 0
                            else INTERACTIVE_NSPD_RETRY_READ_TIMEOUT
                        )
                        request_timeout = _bounded_request_timeout(
                            nspd_deadline,
                            connect_cap=INTERACTIVE_NSPD_CONNECT_TIMEOUT,
                            read_cap=read_cap,
                        )
                    else:
                        # Bulk workers have no interactive deadline. Allow slow
                        # cadastral reads without changing retry or rate limits.
                        request_timeout = (
                            CADASTRAL_REQUEST_TIMEOUT[0],
                            min(get_settings().external_read_timeout, 6.0),
                        )

                    resp = cadastral_get(
                        self.nspd_search_url, retry_dns=not interactive,
                        params=params,
                        headers=headers,
                        timeout=request_timeout,
                        verify=nspd_tls_verify(),
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    self._nspd_disabled_until = 0.0
                    record_provider_success(
                        "nspd",
                        latency_ms=(time.monotonic() - attempt_started) * 1000,
                    )
                    break
                except TimeoutError as exc:
                    record_provider_failure(
                        "nspd",
                        "read_timeout",
                        latency_ms=(time.monotonic() - attempt_started) * 1000,
                    )
                    raise GeoProviderUnavailable("nspd", "read_timeout", str(exc)) from exc
                except SSLError as exc:
                    record_provider_failure(
                        "nspd",
                        "tls_error",
                        latency_ms=(time.monotonic() - attempt_started) * 1000,
                    )
                    self._open_circuit("nspd")
                    logger.error("NSPD TLS verification failed for %s: %s", query, exc)
                    # TLS verification failure is not retryable inside the
                    # user-facing request. Hedge/fallback should start now.
                    raise NSPDTLSVerificationError(
                        "NSPD TLS certificate verification failed"
                    ) from exc
                except requests.RequestException as exc:
                    status = (
                        exc.response.status_code
                        if isinstance(exc, requests.HTTPError) and exc.response is not None
                        else None
                    )
                    if status == 404:
                        # NSPD uses HTTP 404 for a query-scoped cadastral miss.
                        # The provider answered. Break any streak of earlier
                        # timeouts, without treating this object as geocoded.
                        record_provider_success(
                            "nspd", latency_ms=(time.monotonic() - attempt_started) * 1000,
                        )
                        logger.info("NSPD returned no object for %s (HTTP 404)", query)
                        return None
                    category = classify_transport_exception(exc)
                    failure_state = record_provider_failure(
                        "nspd",
                        category,
                        latency_ms=(time.monotonic() - attempt_started) * 1000,
                    )
                    remaining = (
                        (nspd_deadline - time.monotonic())
                        if interactive and nspd_deadline is not None
                        else 0.0
                    )
                    retryable = category in {
                        "read_timeout",
                        "provider_5xx",
                        "rate_limited",
                    }
                    enough_budget = remaining >= 1.2
                    if (
                        interactive
                        and attempt + 1 < max_attempts
                        and retryable
                        and enough_budget
                    ):
                        time.sleep(min(0.08, max(0.0, remaining - 1.1)))
                        continue
                    # A single slow parcel should not suppress the next five minutes of bulk work.
                    if category != "dns_error" and (category != "read_timeout" or failure_state.circuit_open_until):
                        self._open_circuit("nspd")
                    logger.warning(
                        "NSPD request failed for %s; category=%s remaining=%.3fs: %s",
                        query,
                        category,
                        remaining,
                        exc,
                    )
                    raise GeoProviderUnavailable("nspd", category, str(exc)) from exc
                except Exception as exc:
                    record_provider_failure(
                        "nspd",
                        "provider_protocol",
                        latency_ms=(time.monotonic() - attempt_started) * 1000,
                    )
                    logger.warning("NSPD response failed for %s: %s", query, exc)
                    raise GeoProviderUnavailable(
                        "nspd",
                        "provider_protocol",
                        str(exc),
                    ) from exc
            if data is None:
                return None

        features = (data.get("data") or {}).get("features") or data.get("features") or []
        if not features:
            return None

        feature = self._pick_nspd_feature(features, query)
        if feature is None:
            return None
        from bankrotai.services.nspd_result import exact_nspd_result

        return exact_nspd_result(feature, query)

    def _pick_nspd_feature(self, features: list[dict], cadastral_number: str) -> dict | None:
        return pick_nspd_feature(features, cadastral_number)
    def geocode(self, cadastral_number: str) -> dict | None:
        result = self.search_by_cadastral_number(cadastral_number)
        if not result or not result.lat or not result.lon:
            return None

        return {
            "centroid_lat": result.lat,
            "centroid_lon": result.lon,
            "geo_confidence": result.confidence,
        }


class NominatimGeocoder:
    def __init__(self):
        self.base_url = "https://nominatim.openstreetmap.org/search"
        self.last_request_time = 0.0
        self._lock = threading.Lock()
        self._request_lock = threading.Lock()
        self._cache: dict[tuple[str, str], dict | None] = {}
        self._inflight: dict[tuple[str, str], threading.Event] = {}

    def geocode(self, address: str) -> dict | None:
        if not address or len(address.strip()) < 5:
            return None
        require_provider("nominatim", external=True)
        transport_successes = 0
        operational_failures = 0
        last_operational_category = "connection_error"

        normalized_address = " ".join(address.casefold().split())
        cache_key = (normalized_address, "nominatim")
        with self._lock:
            if cache_key in self._cache:
                cached = self._cache[cache_key]
                return dict(cached) if cached else None
            wait_event = self._inflight.get(cache_key)
            if wait_event is None:
                wait_event = threading.Event()
                self._inflight[cache_key] = wait_event
                owns_request = True
            else:
                owns_request = False

        if not owns_request:
            wait_event.wait(timeout=120)
            with self._lock:
                cached = self._cache.get(cache_key)
            return dict(cached) if cached else None

        ignored_tokens = {
            "россия",
            "область",
            "области",
            "муниципальный",
            "округ",
            "район",
            "город",
            "село",
            "поселок",
            "деревня",
            "улица",
            "проспект",
            "дом",
        }

        def match_tokens(text: str) -> set[str]:
            return {
                token[:7]
                for token in re.findall(r"[а-яёa-z-]{5,}", text.casefold())
                if token not in ignored_tokens and not token.startswith("ярославск")
            }

        expected_tokens = match_tokens(address)
        expected_house = property_number(address)
        expected_street = property_street(address)
        expected_locality = expected_locality_name(address)
        value = None
        for index, candidate in enumerate(build_geocoding_address_candidates(address)):
            started = time.monotonic()
            try:
                with self._request_lock:
                    elapsed = time.monotonic() - self.last_request_time
                    if elapsed < NOMINATIM_MIN_REQUEST_INTERVAL:
                        time.sleep(NOMINATIM_MIN_REQUEST_INTERVAL - elapsed)
                    self.last_request_time = time.monotonic()
                headers = {
                    "User-Agent": "BankrotAI/1.0 (contact: local-user)",
                    "Referer": "https://local.bankrotai/",
                }
                params: dict[str, str | int] = {
                    "q": candidate,
                    "format": "jsonv2",
                    "limit": 20,
                    "addressdetails": 1,
                    "countrycodes": "ru",
                }
                resp = requests.get(self.base_url, params=params, headers=headers, timeout=10)
                resp.raise_for_status()
                data = resp.json()
                transport_successes += 1
                record_provider_success("nominatim", latency_ms=(time.monotonic() - started) * 1000)
                if not data:
                    continue
                # Rank only provider-confirmed matches. Echoing the search text
                # as the observed address would let a nearby house pass validation.
                scored = []
                for item in data:
                    label = str(item.get("display_name") or "").strip()
                    if not label:
                        continue
                    if not nominatim_address_matches(
                        item, label, address, expected_locality, expected_house, expected_street
                    ):
                        continue
                    scored.append((len(expected_tokens & match_tokens(label)), item))
                if not scored:
                    if not any(item.get("display_name") for item in data):
                        break
                    continue
                scored.sort(key=lambda item: (item[0], float(item[1].get("importance", 0))), reverse=True)
                best_score, result = scored[0]
                if result.get("display_name") and expected_tokens and best_score < min(2, len(expected_tokens)):
                    continue
                lat = float(result["lat"])
                lon = float(result["lon"])
                importance = float(result.get("importance", 0))
                confidence = "high" if index == 0 and importance > 0.5 else "medium"
                value = {
                    "centroid_lat": lat,
                    "centroid_lon": lon,
                    "geo_confidence": confidence,
                    "trace_reason": f"OSM Nominatim: {candidate}",
                    "matched_address": str(result["display_name"]).strip(),
                }
                break
            except requests.RequestException as e:
                operational_failures += 1
                last_operational_category = classify_transport_exception(e)
                record_provider_failure("nominatim", last_operational_category, latency_ms=(time.monotonic() - started) * 1000)
                logger.warning("Nominatim geocoding failed for '%s': %s", candidate, e)
            except (ValueError, TypeError, KeyError) as e:
                operational_failures += 1
                last_operational_category = "provider_protocol"
                record_provider_failure("nominatim", last_operational_category, latency_ms=(time.monotonic() - started) * 1000)
                logger.warning("Nominatim response failed for '%s': %s", candidate, e)

        if value is None and operational_failures and transport_successes == 0:
            with self._lock:
                completed_event = self._inflight.pop(cache_key, None)
                if completed_event:
                    completed_event.set()
            raise GeoProviderUnavailable("nominatim", last_operational_category)

        with self._lock:
            self._cache[cache_key] = value
            if len(self._cache) > 10_000:
                self._cache.pop(next(iter(self._cache)))
            completed_event = self._inflight.pop(cache_key, None)
            if completed_event:
                completed_event.set()
        return dict(value) if value else None


NOMINATIM_GEOCODER = NominatimGeocoder()


_PHOTON_SLOTS = threading.BoundedSemaphore(2)


class PhotonGeocoder:
    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url if base_url is not None else os.getenv("PHOTON_BASE_URL", "")).rstrip("/")

    @staticmethod
    def _feature_address_label(feature: dict[str, Any]) -> str:
        props = feature.get("properties") or {}
        locality = (
            props.get("city")
            or props.get("town")
            or props.get("village")
            or props.get("hamlet")
            or props.get("locality")
            or props.get("district")
            or props.get("municipality")
        )
        street = props.get("street")
        house = props.get("housenumber")
        name = props.get("name")
        state = props.get("state")
        parts: list[str] = []
        if locality:
            parts.append(str(locality))
        if street:
            parts.append(str(street))
        elif name and str(name) != str(locality or ""):
            parts.append(str(name))
        if house:
            parts.append(f"д {house}")
        if state and str(state) not in parts:
            parts.append(str(state))
        return ", ".join(part for part in parts if part).strip()

    def suggest_addresses(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        """Return deterministic address candidates for the interactive cadastre search."""
        value = (query or "").strip()
        if not self.base_url or len(value) < 3:
            return []
        require_provider("photon", external=False)
        started = time.monotonic()
        try:
            response = requests.get(
                f"{self.base_url}/api",
                params={"q": value, "limit": max(1, min(int(limit), 20)), "lang": "ru", "countrycode": "RU"},
                timeout=(2, 5),
            )
            response.raise_for_status()
            features = response.json().get("features") or []
            record_provider_success("photon", latency_ms=(time.monotonic() - started) * 1000)
        except requests.RequestException as exc:
            category = classify_transport_exception(exc)
            record_provider_failure("photon", category, latency_ms=(time.monotonic() - started) * 1000)
            raise GeoProviderUnavailable("photon", category, str(exc)) from exc
        except (ValueError, AttributeError) as exc:
            record_provider_failure("photon", "provider_protocol", latency_ms=(time.monotonic() - started) * 1000)
            raise GeoProviderUnavailable("photon", "provider_protocol", str(exc)) from exc

        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for feature in features:
            label = self._feature_address_label(feature)
            coordinates = (feature.get("geometry") or {}).get("coordinates") or []
            if not label or len(coordinates) < 2:
                continue
            key = " ".join(label.casefold().split())
            if key in seen:
                continue
            seen.add(key)
            result.append(
                {
                    "label": label,
                    "lat": float(coordinates[1]),
                    "lon": float(coordinates[0]),
                }
            )
            if len(result) >= limit:
                break
        return result

    def reverse_address(self, lat: float, lon: float) -> str | None:
        """Return a local Photon address label for already known coordinates."""
        if not self.base_url:
            return None
        require_provider("photon", external=False)
        started = time.monotonic()
        try:
            response = requests.get(
                f"{self.base_url}/reverse",
                params={"lat": float(lat), "lon": float(lon), "lang": "ru"},
                timeout=(1, 3),
            )
            response.raise_for_status()
            features = response.json().get("features") or []
            record_provider_success("photon", latency_ms=(time.monotonic() - started) * 1000)
        except requests.RequestException as exc:
            category = classify_transport_exception(exc)
            record_provider_failure("photon", category, latency_ms=(time.monotonic() - started) * 1000)
            logger.warning("Local Photon reverse geocoding failed for %.6f, %.6f: %s", lat, lon, exc)
            return None
        except (ValueError, AttributeError) as exc:
            record_provider_failure("photon", "provider_protocol", latency_ms=(time.monotonic() - started) * 1000)
            logger.warning("Local Photon reverse response failed for %.6f, %.6f: %s", lat, lon, exc)
            return None

        for feature in features:
            label = self._feature_address_label(feature)
            if label:
                return label
        return None

    def geocode(self, address: str) -> dict[str, Any] | None:
        address = address_fields(address)
        if len(address.strip()) < 5 or is_region_only_address(address):
            return None
        if not self.base_url:
            # A missing provider is an operational failure, not evidence
            # that the property itself cannot be geocoded.
            raise GeoProviderUnavailable(
                "photon", "provider_protocol", "PHOTON_BASE_URL is empty",
            )
        require_provider("photon", external=False)
        operational_failures = 0
        transport_successes = 0
        last_operational_category = "connection_error"
        expected = {token[:7] for token in re.findall(r"[а-яёa-z-]{5,}", address.casefold())}
        expected_street = property_street(address)
        expected_house = property_number(address)
        from bankrotai.regions import normalize_region_code, region_code_from_text
        expected_region = region_code_from_text(address) or normalize_region_code(address)
        expected_locality = expected_locality_name(address)
        district = explicit_municipal_district(address) if expected_locality and expected_house and not expected_street else ""
        scored: list[tuple[int, int, dict[str, Any]]] = []
        variants = build_geocoding_address_candidates(address)
        from bankrotai.services.photon_search import queries
        searches = queries(address, variants, expected_locality, expected_street, expected_house, expected_region)
        for query_index, (endpoint, params) in enumerate(searches):
            exact_candidate_found = False
            started = time.monotonic()
            try:
                with _PHOTON_SLOTS:
                    require_provider("photon", external=False)
                    response = requests.get(
                        f"{self.base_url}/{endpoint}", params=params,
                        timeout=(2, 5),
                    )
                response.raise_for_status()
                features = response.json().get("features") or []
                transport_successes += 1
                record_provider_success("photon", latency_ms=(time.monotonic() - started) * 1000)
            except requests.RequestException as exc:
                operational_failures += 1
                last_operational_category = classify_transport_exception(exc)
                record_provider_failure("photon", last_operational_category, latency_ms=(time.monotonic() - started) * 1000)
                logger.warning("Local Photon %s request failed: %s", endpoint, last_operational_category)
                break
            except (ValueError, AttributeError) as exc:
                operational_failures += 1
                last_operational_category = "provider_protocol"
                record_provider_failure("photon", last_operational_category, latency_ms=(time.monotonic() - started) * 1000)
                logger.warning("Local Photon %s response failed: %s", endpoint, type(exc).__name__)
                break
            for feature in features:
                props = feature.get("properties") or {}
                place_name = props.get("name") if props.get("osm_key") == "place" else None
                locality_values = [
                    props.get("city"),
                    props.get("town"),
                    props.get("village"),
                    props.get("hamlet"),
                    props.get("locality"),
                    props.get("district"),
                    props.get("county"),
                    props.get("municipality"),
                    place_name,
                ]
                locality_text = " ".join(str(value) for value in locality_values if value).casefold()
                city = str(
                    props.get("city")
                    or props.get("town")
                    or props.get("village")
                    or props.get("hamlet")
                    or props.get("locality")
                    or props.get("district")
                    or place_name
                    or ""
                )
                state = str(props.get("state") or "")
                street = str(props.get("street") or "")
                house = normalize_house(str(props.get("housenumber") or ""))
                if expected_locality and not whole_locality_match(expected_locality, locality_text):
                    continue
                if district:
                    offered = {explicit_municipal_district(str(props.get(key) or ""))
                               for key in ("county", "municipality", "district")} - {""}
                    if offered and district not in offered:
                        continue
                # A street-level or settlement-level centroid must not be
                # published as a precise apartment/house coordinate. Photon
                # may return a plausible feature with no housenumber at all.
                street_matches = bool(expected_street and property_street(street) == expected_street)
                if expected_street and not street_matches:
                    continue
                if expected_region and state and normalize_region_code(state) != expected_region:
                    continue
                if expected_house and (not house or house != expected_house):
                    continue
                haystack = " ".join(str(value) for value in props.values()).casefold()
                score = sum(token in haystack for token in expected)
                score += 4 if expected_locality and expected_locality in locality_text else 0
                score += 3 if street_matches else 0
                score += 2 if expected_region and normalize_region_code(state) == expected_region else 0
                score += 2 if expected_house and house == expected_house else 0
                scored.append((score, -query_index, feature))
                exact_candidate_found = bool(
                    expected_locality
                    and expected_locality in locality_text
                    and (not expected_street or street_matches)
                    and (not expected_region or normalize_region_code(state) == expected_region)
                    and (not expected_house or house == expected_house)
                )
            if exact_candidate_found:
                break
        if not scored:
            if operational_failures and transport_successes == 0:
                raise GeoProviderUnavailable("photon", last_operational_category)
            return None
        score, _query_rank, feature = max(scored, key=lambda item: (item[0], item[1]))
        if expected and score < min(2, len(expected)):
            return None
        return photon_result(feature, score, expected_house)


PHOTON_GEOCODER = PhotonGeocoder()
CADASTRAL_GEOCODER = CadastralGeocoder()
IK12_GEOCODER = IK12Geocoder()


from bankrotai.services.geo_geometry import (
    centroid_from_geometry as centroid_from_geometry,
    to_geojson_geometry as to_geojson_geometry,
    json_like_text as json_like_text,
    web_mercator_to_wgs84 as web_mercator_to_wgs84,
    geometry_to_wgs84 as geometry_to_wgs84,
)


def single_cadastral_identity(primary: str | None, alternatives: list[str] | None) -> tuple[str | None, str | None]:
    """Legacy scalar fields are not independent proof of a multi-asset primary."""
    if alternatives is not None and not isinstance(alternatives, (tuple, list)):
        return None, "malformed_cadastral_identity"
    numbers: set[str] = set()
    for supplied in (primary, *(alternatives or [])):
        if supplied is None or supplied == "":
            continue
        if not isinstance(supplied, str):
            return None, "malformed_cadastral_identity"
        number = re.sub(r"\s+", "", supplied)
        if not number:
            continue
        if not CADASTRAL_RE.fullmatch(number):
            return None, "malformed_cadastral_identity"
        numbers.add(number)
    if len(numbers) > 1:
        return None, "ambiguous_cadastral_identity"
    return next(iter(numbers), None), None


def resolve_lot_geo(
    cadastral_number: str | None = None,
    address: str | None = None,
    *,
    cadastral_numbers: list[str] | None = None,
    title: str | None = None,
    description: str | None = None,
    region_name: str | None = None,
    region_code: str | None = None,
    bulk: bool = False,
    property_category: str | None = None,
) -> CadastralObjectResult | None:
    attempts: list[dict[str, Any]] = []
    primary = cadastral_number
    cadastral_number, identity_error = single_cadastral_identity(primary, cadastral_numbers)
    if identity_error == "ambiguous_cadastral_identity":
        from bankrotai.services.geo_multi_address import common_region, verified_point

        region = common_region(primary, cadastral_numbers, address, region_code, region_name)
        if region:
            point = resolve_lot_geo(address=address, region_name=region_name, region_code=region,
                                    bulk=bulk, property_category=property_category)
            if point is not None and verified_point(point, address, region, region_name):
                point.attempts = list(point.attempts or []) + [
                    {"source": "multi_asset_address", "valid": True, "reason": "verified_house"}]
                return point
            if point is not None and point.lat is None:
                return point
            identity_error = "multi_asset_address_unverified"
    if identity_error:
        return CadastralObjectResult(
            query="", source="geocoding_chain", confidence="none", status="GEOCODING_FAILED",
            error=f"validation:{identity_error}",
            attempts=[{"source": "cadastral_identity", "valid": False, "reason": identity_error}],
        )
    cadastral_candidates = [cadastral_number] if cadastral_number else []

    if cadastral_candidates:
        from bankrotai.regions import (
            REGIONS_BY_CODE,
            normalize_region_code,
            region_code_from_cadastral_number,
            region_code_from_text,
        )

        cadastral_regions = {
            code
            for candidate in cadastral_candidates
            if (code := region_code_from_cadastral_number(candidate)) is not None
        }
        if len(cadastral_regions) == 1:
            cadastral_region = next(iter(cadastral_regions))
            definition = REGIONS_BY_CODE.get(cadastral_region)
            if definition is not None:
                stored_name_region = region_code_from_text(region_name)
                stored_code_region = normalize_region_code(region_code)

                if not region_name and not region_code:
                    region_name = definition.name
                    region_code = cadastral_region
                elif (
                    (stored_name_region and stored_name_region != cadastral_region)
                    or (stored_code_region and stored_code_region != cadastral_region)
                ):
                    # Historical rows may carry the retrieval/listing region
                    # instead of the sold asset. Repair both code and name only
                    # when property-scoped address evidence independently
                    # agrees with the cadastral district.
                    from bankrotai.services.property_address_evidence import (
                        prefer_evidenced_property_address,
                    )

                    evidenced_address = prefer_evidenced_property_address(
                        address,
                        title=title,
                        description=description,
                        cadastral_number=cadastral_candidates[0],
                    )
                    evidence_region = region_code_from_text(evidenced_address)
                    if evidence_region == cadastral_region:
                        region_name = definition.name
                        region_code = cadastral_region
                else:
                    if stored_name_region == cadastral_region and stored_code_region is None:
                        region_code = cadastral_region
                    if stored_code_region == cadastral_region and stored_name_region is None:
                        region_name = definition.name

    address_candidates = build_geocoding_address_candidates(
        address,
        title=title,
        description=description,
        region_name=region_name,
        cadastral_number=cadastral_candidates[0] if cadastral_candidates else None,
    )
    provider_address_fallbacks: list[str] = []
    def remember_provider_address(
        result: CadastralObjectResult | None,
        expected_cadastral_number: str | None,
    ) -> None:
        # Only exact first-party identity with missing geometry can justify
        # an address hint. Never trust a different or contradictory object.
        if (result is None or result.source != "nspd" or not result.address
                or not expected_cadastral_number or result.query != expected_cadastral_number
                or result.cadastral_number != expected_cadastral_number
                or result.lat is not None or result.lon is not None
                or result.error != "Объект найден в НСПД, но координаты не получены"
                or not isinstance(result.raw, dict) or not isinstance(result.raw.get("properties"), dict)
                or pick_nspd_feature([result.raw], expected_cadastral_number) is None
                or normalize_nspd_props(result.raw["properties"], "").get("Адрес") != result.address
                or not property_number(result.address) or not property_street(result.address)
                or not expected_locality_name(result.address)):
            return
        from bankrotai.regions import normalize_region_code, region_code_from_cadastral_number, region_code_from_text
        cadastral_region = region_code_from_cadastral_number(expected_cadastral_number)
        if (not cadastral_region or region_code_from_text(result.address) != cadastral_region
                or any(claim and claim != cadastral_region for claim in (
                    normalize_region_code(region_code), region_code_from_text(region_name),
                    region_code_from_text(address),
                ))):
            return
        source_locality = expected_locality_name(address)
        if source_locality and not whole_locality_match(source_locality, result.address):
            return
        if property_number(address) and property_number(address) != property_number(result.address):
            return
        if property_street(address) and property_street(address) != property_street(result.address):
            return
        for candidate in build_geocoding_address_candidates(
            result.address,
            region_name=region_name,
        )[:2]:
            key = candidate.casefold()
            if key not in {item.casefold() for item in provider_address_fallbacks}:
                provider_address_fallbacks.append(candidate)

    def note_operational(
        exc: GeoProviderUnavailable,
        provider: str,
        *,
        candidate_index: int | None = None,
    ) -> None:
        attempt: dict[str, Any] = {
            "source": provider,
            "provider": exc.provider,
            "valid": False,
            "reason": exc.category,
            "operational": True,
        }
        if candidate_index is not None:
            attempt["candidate_index"] = candidate_index
        attempts.append(attempt)

    def accept(
        result: CadastralObjectResult | None,
        provider: str,
        *,
        expected_cadastral_number: str | None = None,
        candidate_index: int | None = None,
        validation_address: str | None = None,
    ) -> CadastralObjectResult | None:
        valid, reason = validate_geocoding_result(
            result,
            cadastral_number=expected_cadastral_number or cadastral_number,
            address=validation_address if validation_address is not None else address,
            region_name=region_name,
            region_code=region_code,
            source_address=(address or (address_candidates[0] if address_candidates else None))
            if validation_address is not None else None,
        )
        if not valid and result is not None and result.source == "nspd" and result.error == "approximate_provider_point":
            reason = "approximate_provider_point"
        attempt: dict[str, Any] = {"source": provider, "valid": valid, "reason": reason}
        if candidate_index is not None:
            attempt["candidate_index"] = candidate_index
        attempts.append(attempt)
        if result is not None:
            result.attempts = list(attempts)
            if valid and not result.address and address_candidates:
                result.address = address_candidates[0]
        return result if valid else None

    explicit_coordinates = extract_explicit_source_coordinates(address)
    if explicit_coordinates is not None and not cadastral_candidates:
        lat, lon = explicit_coordinates
        direct_result = CadastralObjectResult(
            query=address or "",
            address=address,
            lat=lat,
            lon=lon,
            source="source_coordinates",
            confidence="high",
        )
        accepted_direct = accept(
            direct_result,
            "source_coordinates",
            validation_address=address,
        )
        if accepted_direct:
            return accepted_direct
    elif explicit_coordinates is not None and cadastral_candidates:
        # A source-published point can be inside the correct region while still
        # belonging to a different parcel/building. When cadastral identity is
        # available, do not let a bare coordinate bypass exact-object evidence.
        attempts.append({
            "source": "source_coordinates",
            "valid": False,
            "reason": "cadastral_confirmation_required",
        })

    for candidate_index, candidate in enumerate(cadastral_candidates):
        nspd_source = "nspd_cadastral" if candidate_index == 0 else "nspd_cadastral_alt"
        try:
            nspd_candidate = CADASTRAL_GEOCODER._search_nspd_geoportal(candidate)
        except GeoProviderUnavailable as exc:
            note_operational(exc, nspd_source, candidate_index=candidate_index)
            nspd_candidate = None
            nspd_result = None
        except NSPDTLSVerificationError as exc:
            note_operational(
                GeoProviderUnavailable("nspd", "tls_error", str(exc)),
                nspd_source,
                candidate_index=candidate_index,
            )
            nspd_candidate = None
            nspd_result = None
        else:
            nspd_result = accept(
                nspd_candidate,
                nspd_source,
                expected_cadastral_number=candidate,
                candidate_index=candidate_index,
            )
            if not nspd_result:
                remember_provider_address(nspd_candidate, candidate)
        if nspd_result:
            return nspd_result
        if not bulk or get_settings().geo_bulk_ik12_fallback:
            ik12_source = "ik12_cadastral" if candidate_index == 0 else "ik12_cadastral_alt"
            try:
                ik12_candidate = IK12_GEOCODER.search_by_cadastral_number(candidate)
            except GeoProviderUnavailable as exc:
                note_operational(exc, ik12_source, candidate_index=candidate_index)
                ik12_result = None
            else:
                ik12_result = accept(
                    ik12_candidate,
                    ik12_source,
                    expected_cadastral_number=candidate,
                    candidate_index=candidate_index,
                )
                if not ik12_result:
                    remember_provider_address(ik12_candidate, candidate)
            if ik12_result:
                return ik12_result
        from bankrotai.services.reestr54_geocoder import try_reestr54
        if reestr54 := try_reestr54(candidate, bulk=bulk, address=address, accept=accept, attempts=attempts):
            return reestr54

    # Local Photon is the cheap bulk address provider. The candidate builder
    # already produces progressively simpler/structured variants, but the bulk
    # resolver historically discarded all except the first one. Try a small,
    # bounded set so malformed auction-card prose does not strand an otherwise
    # geocodable lot. Nominatim remains disabled in bulk unless explicitly
    # configured, so this adds no public-provider fan-out.
    address_attempt_limit = 3 if bulk else 1
    address_attempts: list[str] = []
    strong_address_candidates = [candidate for candidate in address_candidates if property_number(candidate)]
    for candidate in [*strong_address_candidates, *provider_address_fallbacks, *address_candidates]:
        if candidate.casefold() in {item.casefold() for item in address_attempts}:
            continue
        address_attempts.append(candidate)
        if len(address_attempts) >= address_attempt_limit:
            break
    provider_address_keys = {item.casefold() for item in provider_address_fallbacks}
    source_text = " ".join(part for part in (title, description) if part)
    supplemental = extract_best_numbered_address(source_text) if source_text else None
    if supplemental and not cadastral_number:
        supplemental = supplemental.strip(" ,.;")
        if region_name and region_name.casefold() not in supplemental.casefold():
            supplemental = f"{supplemental}, {region_name}"
        if supplemental.casefold() not in {item.casefold() for item in address_attempts}:
            if len(address_attempts) < address_attempt_limit:
                address_attempts.append(supplemental)
            elif bulk and address_attempts:
                # In bulk mode a numbered address extracted from the card is
                # more specific than the least-preferred generic candidate.
                address_attempts[-1] = supplemental

    for candidate_index, candidate in enumerate(address_attempts):
        if candidate.casefold() in provider_address_keys:
            address_source = "address_geocoder_cadastral_hint"
        else:
            address_source = "address_geocoder" if candidate_index == 0 else "address_geocoder_alt"
        try:
            addr_result = CADASTRAL_GEOCODER.search_by_address(
                candidate,
                allow_nominatim=not bulk or get_settings().geo_bulk_nominatim_fallback,
            )
        except GeoProviderUnavailable as exc:
            note_operational(exc, address_source, candidate_index=candidate_index)
            if exc.provider == "photon" and bulk:
                break
            accepted = None
        else:
            accepted = accept(
                addr_result,
                address_source,
                expected_cadastral_number=cadastral_candidates[0] if cadastral_candidates else cadastral_number,
                candidate_index=candidate_index,
                validation_address=candidate,
            )
        if accepted:
            return accepted

    # Only send an object identifier or a structured property address to the reserve.
    if bulk and os.getenv("GEO_BULK_NSPDMPS_FALLBACK", "").lower() in {"1", "true", "yes"}:
        from bankrotai.services.nspdmps import address_skip_reason, lookup
        number = cadastral_candidates[0] if cadastral_candidates else None
        query = address_candidates[0] if address_candidates else address
        try:
            reserve = lookup(number, query, title)
        except GeoProviderUnavailable as exc:
            note_operational(exc, "nspdmps")
        else:
            accepted = accept(reserve, "nspdmps",
                              expected_cadastral_number=number or (reserve.cadastral_number if reserve else None),
                              validation_address=address if number else query)
            if reserve is None and not number:
                attempts[-1]["reason"] = address_skip_reason(query, title) or "no_coordinates"
            if accepted:
                return accepted

    # Optional licensed reserve for verified building addresses only, after
    # every existing cadastral/address resolver. No cadastral substitution.
    if bulk and not cadastral_candidates and not re.search(r"(?<!\d)\d{1,2}:\d{1,2}:\d{3,9}:\d+(?!\d)", source_text):
        from bankrotai.services.yandex_geocoder import try_yandex
        if fallback := try_yandex(address=address, region_name=region_name, region_code=region_code,
                                    cadastral_number=cadastral_number, category=property_category,
                                    accept=accept, attempts=attempts):
            return fallback

    operational = any(bool(attempt.get("operational")) for attempt in attempts)
    return CadastralObjectResult(
        query=(cadastral_candidates[0] if cadastral_candidates else cadastral_number)
        or (address_candidates[0] if address_candidates else ""),
        cadastral_number=cadastral_candidates[0] if cadastral_candidates else cadastral_number,
        source="geocoding_chain",
        confidence="none",
        status="GEOCODING_DEGRADED" if operational else "GEOCODING_FAILED",
        attempts=attempts,
        error="Operational geocoding dependency degraded" if operational else "No validated geocoding result",
    )


def validate_geocoding_result(
    result: CadastralObjectResult | None,
    *,
    cadastral_number: str | None,
    address: str | None,
    region_name: str | None,
    region_code: str | None = None,
    source_address: str | None = None,
) -> tuple[bool, str]:
    if result is not None and result.source == "nspdmps" and result.error == "approximate_provider_point":
        return False, "approximate_provider_point"
    if result is None or result.lat is None or result.lon is None:
        return False, "no_coordinates"
    if result.source == "yandex":
        from bankrotai.services.yandex_geocoder import proof_rejection
        reason = proof_rejection(result, address=source_address or address, region_name=region_name,
                                 region_code=region_code, cadastral_number=cadastral_number)
        if reason:
            return False, reason
    if result.source in {"photon", "nominatim"} and is_region_only_address(result.query or address):
        return False, "region_only_address"
    if not (-90 <= result.lat <= 90 and -180 <= result.lon <= 180):
        return False, "coordinates_out_of_range"
    if result.confidence in {"none", "low", "unknown"}:
        return False, "low_confidence"
    expected_cad = (cadastral_number or "").replace(" ", "")
    observed_cad = (result.cadastral_number or "").replace(" ", "")
    if result.source == "reestr54" and (not expected_cad or expected_cad != observed_cad
            or not result.has_boundary or not result.geometry_json
            or result.geometry_json.get("type") not in {"Polygon", "MultiPolygon"}):
        return False, "reestr54_requires_exact_verified_boundary"
    if expected_cad and observed_cad and expected_cad != observed_cad:
        return False, "cadastral_number_mismatch"

    from bankrotai.regions import region_code_from_cadastral_number

    expected_region = region_code_from_cadastral_number(expected_cad)
    if result.source == "reestr54" and not expected_region:
        return False, "unsupported_region_code"
    if expected_region and address:
        from bankrotai.regions import region_code_from_text

        address_region = region_code_from_text(address)
        if address_region and expected_region != address_region:
            return False, "address_cadastral_region_mismatch"
    if expected_region and result.address:
        from bankrotai.regions import region_code_from_text

        observed_region = region_code_from_text(result.address)
        if observed_region and expected_region != observed_region:
            return False, "result_cadastral_region_mismatch"
    from bankrotai.regions import normalize_region_code

    if region_code and normalize_region_code(region_code) is None:
        return False, "unsupported_region_code"
    canonical_region = normalize_region_code(region_code)
    named_region = None
    if region_name:
        from bankrotai.regions import region_code_from_text

        named_region = normalize_region_code(region_name)
        if expected_region and named_region and expected_region != named_region:
            return False, "region_cadastral_mismatch"
        if named_region and result.address:
            result_region = region_code_from_text(result.address)
            if result_region and result_region != named_region:
                return False, "result_region_mismatch"
    if expected_region and canonical_region and expected_region != canonical_region:
        return False, "region_cadastral_mismatch"
    if named_region and canonical_region and named_region != canonical_region:
        return False, "region_code_name_mismatch"

    observed_text = (result.address or "").casefold()
    expected_locality = expected_locality_name(address)
    if expected_locality and observed_text and not whole_locality_match(expected_locality, observed_text):
        return False, "locality_name_mismatch"
    # City-distance anchors are valid only for an explicitly parsed locality.
    # A city token elsewhere in free-form prose may be an owner/organizer name
    # (for example "Газпромнефть-Ярославль"), not the property's location.
    city_context = expected_locality
    if (canonical_region or named_region) in {"77", "78"}:
        city_context += f" {region_name or ''}".casefold()
    for city_key, (city_lat, city_lon, max_distance) in CITY_SANITY_ANCHORS.items():
        if city_key in city_context:
            if distance_between(result.lat, result.lon, city_lat, city_lon) > max_distance:
                return False, "city_distance_mismatch"
            if observed_text and city_key not in observed_text:
                return False, "city_name_mismatch"
            break

    # Keep the explicit raw code as a final fallback. Unsupported numeric/source
    # codes must fail closed instead of becoming indistinguishable from a lot
    # that genuinely has no regional claim.
    sanity_region = expected_region or canonical_region or named_region
    spatial_rejection = coordinate_region_sanity_rejection_reason(
        result.lat,
        result.lon,
        sanity_region,
    )
    if spatial_rejection:
        return False, spatial_rejection
    if result.source in {"photon", "nominatim"}:
        # A numbered rural address can repeat within one region. A reduced
        # retry query and an address point without district proof cannot
        # stand in for the precise cadastral object (including cached results).
        original = source_address or address
        district = explicit_municipal_district(original)
        if (expected_cad and district and expected_locality_name(original) and property_number(original)
                and not property_street(original) and explicit_municipal_district(result.address) != district):
            return False, "municipal_district_unverified"
        precision_reason = address_precision_rejection(result.query or address, result.address)
        if precision_reason:
            return False, precision_reason
    return True, "validated"




def apply_lot_geo_result(session: Session, lot: ProcessedLot, final_result: CadastralObjectResult | None) -> bool:
    from bankrotai.services.geo_save_guard import final_geo_result_allowed
    if not final_geo_result_allowed(lot, final_result):
        return False
    from bankrotai.services.geographic_source_identity import geographic_source_identity_available
    if not geographic_source_identity_available(session, lot, final_result):
        lot.needs_geo_check = True
        if final_result is not None:
            final_result.attempts = list(final_result.attempts or []) + [{"source": "source_input_identity", "valid": False, "reason": "source_identity_unverified"}]
        return False
    if final_result is None or final_result.lat is None or final_result.lon is None:
        lot.needs_geo_check = True
        return False

    from sqlalchemy import select
    from bankrotai.services.source_verification_metadata import (
        geo_input_sha256,
        source_field_value_sha256,
    )

    observed_at = getattr(final_result, 'cache_observed_at', None) or utc_now()
    source_row = session.scalar(
        select(SourceLot).where(
            SourceLot.processed_lot_id == lot.id,
            SourceLot.source_system == lot.source_system,
            SourceLot.external_id == lot.external_id,
        ).limit(1)
    )
    source_field_hashes: dict[str, str] = {}
    source_field_proofs: dict[str, dict[str, Any]] = {}
    if source_row is not None:
        source_raw = source_row.raw_data if isinstance(source_row.raw_data, dict) else {}
        verified_fields = source_raw.get("verified_source_fields")
        verified_fields = verified_fields if isinstance(verified_fields, dict) else {}
        for field_name in ("address", "cadastral_number", "title", "description", "region_code", "region_name"):
            field_value = getattr(source_row, field_name, None)
            if field_value not in (None, ""):
                source_field_hashes[field_name] = source_field_value_sha256(field_value)
            field_proof = verified_fields.get(field_name)
            if isinstance(field_proof, dict):
                source_field_proofs[field_name] = {
                    "proof_version": field_proof.get("proof_version"),
                    "value_sha256": field_proof.get("value_sha256"),
                    "evidence_sha256": field_proof.get("evidence_sha256") or field_proof.get("sha256"),
                    "field_evidence_sha256": field_proof.get("field_evidence_sha256"),
                    "checked_at_utc": field_proof.get("checked_at_utc"),
                }

    geo_input = {
        "address": lot.address,
        "cadastral_number": lot.cadastral_number,
        "title": lot.title,
        "description": lot.description,
        "region_code": lot.region_code,
        "region_name": lot.region_name,
    }
    geo_input_hash = geo_input_sha256(
        source_system=lot.source_system,
        external_id=lot.external_id,
        **geo_input,
    )
    geo_input_field_hashes = {
        name: source_field_value_sha256(value)
        for name, value in geo_input.items()
        if value not in (None, "")
    }
    snapshot = LotGeoSnapshot(
        lot_id=lot.id,
        geo_source=final_result.source,
        geo_method=(
            "source_coordinates" if final_result.source == "source_coordinates"
            else "cadastral" if final_result.cadastral_number else "address"
        ),
        geo_confidence=final_result.confidence,
        centroid_lat=final_result.lat,
        centroid_lon=final_result.lon,
        observed_at=observed_at,
        geometry_json=final_result.geometry_json,
        metadata_json={
            "query": final_result.query,
            **({"cache_origin": "nspd_exact", "cache_key": getattr(final_result, "cache_origin_key", None)}
               if getattr(final_result, "cache_origin_key", None) else {}),
            "source_identity": {
                "source_system": lot.source_system,
                "external_id": lot.external_id,
            },
            "source_lot_id": source_row.id if source_row is not None else None,
            "source_input": geo_input,
            "source_input_sha256": geo_input_hash,
            "source_input_field_sha256": geo_input_field_hashes,
            "source_field_sha256": source_field_hashes,
            "source_field_proofs": source_field_proofs,
            "cadastral_number": final_result.cadastral_number,
            "object_type": final_result.object_type,
            "title": final_result.title,
            "address": final_result.address,
            "has_boundary": final_result.has_boundary,
            "info": final_result.info,
            "source": final_result.source,
            "error": final_result.error,
            "status": final_result.status,
            "attempts": final_result.attempts,
            "quality_score": geocoding_result_quality_score(
                final_result,
                cadastral_number=lot.cadastral_number,
                address=lot.address,
                region_name=lot.region_name,
                region_code=lot.region_code,
            ),
        },
        trace_reason=(f"{final_result.source}: {'границы получены' if final_result.has_boundary else 'без границ'}"),
    )

    session.add(snapshot)
    lot.current_geo_lat = final_result.lat
    lot.current_geo_lon = final_result.lon
    lot.current_geo_source = final_result.source
    lot.current_geo_confidence = final_result.confidence
    lot.current_geo_observed_at = observed_at

    lot.needs_geo_check = final_result.confidence not in {"high", "medium"}

    return True

def enrich_lot_geo(session: Session, lot: ProcessedLot) -> bool:
    from bankrotai.services.geographic_source_identity import geographic_source_identity_available
    if not geographic_source_identity_available(session, lot):
        lot.needs_geo_check = True
        return False
    final_result = resolve_lot_geo(
        lot.cadastral_number,
        lot.address,
        cadastral_numbers=lot.cadastral_numbers,
        title=lot.title,
        description=lot.description,
        region_name=lot.region_name,
        region_code=lot.region_code,
    )
    return apply_lot_geo_result(session, lot, final_result)

def distance_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return distance_km(lat1, lon1, lat2, lon2)
