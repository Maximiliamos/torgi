from unittest.mock import Mock, patch

import pytest
import requests

from bankrotai import geo
from bankrotai.services import geo_resilience as health, nspdmps


def test_timeout_does_not_repeat_every_photon_variant():
    with (patch.object(geo, "require_provider"),
          patch.object(geo, "record_provider_failure") as failure,
          patch.object(geo, "build_geocoding_address_candidates", return_value=["one", "two", "three"]),
          patch.object(geo.requests, "get", side_effect=requests.ReadTimeout) as get):
        with pytest.raises(health.GeoProviderUnavailable) as error:
            geo.PhotonGeocoder("http://photon").geocode("г. Ярославль, ул. Свердлова, д. 5")
        assert error.value.category == "read_timeout"
        assert get.call_count == failure.call_count == 1


@pytest.mark.parametrize("provider,category,seconds", [
    ("photon", "read_timeout", 15), ("photon", "rate_limited", 300), ("nspd", "read_timeout", 300),
])
def test_only_local_slow_queries_have_short_cooldown(provider, category, seconds):
    previous = health.ProviderHealth(provider=provider, consecutive_failures=2)
    with (patch.object(health, "provider_health", return_value=previous),
          patch.object(health, "_save_json"), patch.object(health, "_refresh_global_circuit")):
        result = health.record_provider_failure(provider, category)
        assert result.circuit_open_until == result.last_failure_at + seconds


def test_reserve_pacing_lock_released_before_http_and_real_429_honored(monkeypatch):
    monkeypatch.setattr(nspdmps, "_next", 0)
    response = Mock(status_code=429, headers={"Retry-After": "600"})
    response.raise_for_status.side_effect = requests.HTTPError(response=response)

    def get(*args, **kwargs):
        assert not nspdmps._LOCK.locked()
        return response

    with (patch.object(nspdmps, "require_provider"),
          patch.object(nspdmps, "record_provider_failure"),
          patch.object(nspdmps.requests, "get", side_effect=get) as request):
        with pytest.raises(health.GeoProviderUnavailable) as first:
            nspdmps._get("tooltips", {})
        assert first.value.category == "rate_limited"
        with pytest.raises(health.GeoProviderUnavailable) as second:
            nspdmps._get("tooltips", {})
        assert second.value.category == "circuit_open"
        assert request.call_count == 1


def test_interactive_timeout_does_not_independently_block_bulk_queries():
    client = geo.CadastralGeocoder()
    with (patch.object(geo, "require_provider"), patch.object(geo, "nspd_tls_verify", return_value=True),
          patch.object(geo, "record_provider_failure", return_value=health.ProviderHealth(provider="nspd")),
          patch.object(geo, "cadastral_get", side_effect=requests.ReadTimeout())):
        with pytest.raises(health.GeoProviderUnavailable):
            client._search_nspd_geoportal("76:23:011401:8268", interactive=True)
    assert client._circuit_available("nspd")


def test_suggestion_errors_are_separate_from_number_lookup_in_batch_report():
    from bankrotai.services.geo_backfill import _geocoding_failure_reason
    value = geo.CadastralObjectResult(query="example", source="nspdmps", attempts=[
        {"source": "nspdmps", "provider": "nspdmps_tooltips", "operational": True,
         "valid": False, "reason": "provider_protocol"}
    ])
    assert _geocoding_failure_reason(value) == "nspdmps_tooltips:provider_protocol"
