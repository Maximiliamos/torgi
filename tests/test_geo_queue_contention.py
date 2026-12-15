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
