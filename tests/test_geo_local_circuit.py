"""A skipped cadastral request cannot certify that a property was not found."""
import pytest

from bankrotai.geo import CadastralGeocoder
from bankrotai.services.geo_resilience import GeoProviderUnavailable


@pytest.mark.parametrize("opens_while_waiting", [False, True])
def test_background_local_circuit_preserves_operational_failure(monkeypatch, opens_while_waiting):
    geocoder = CadastralGeocoder()
    monkeypatch.setattr("bankrotai.geo.require_provider", lambda *a, **k: None)

    def forbidden(*args, **kwargs):
        pytest.fail("A circuit skip must neither request nor record a provider response")

    monkeypatch.setattr("bankrotai.geo.requests.get", forbidden)
    monkeypatch.setattr("bankrotai.geo.record_provider_failure", forbidden)
    monkeypatch.setattr("bankrotai.geo.record_provider_success", forbidden)

    class WaitingSlot:
        def __enter__(self):
            geocoder._open_circuit("nspd")

        def __exit__(self, *args):
            pass

    if opens_while_waiting:
        geocoder._nspd_request_lock = WaitingSlot()
    else:
        geocoder._open_circuit("nspd")
    with pytest.raises(GeoProviderUnavailable) as caught:
        geocoder._search_nspd_geoportal("76:23:011401:8268")
    assert (caught.value.provider, caught.value.category) == ("nspd", "circuit_open")


def test_address_failure_retains_actual_dependency_for_recovery(monkeypatch):
    from bankrotai import geo

    def unavailable(*args, **kwargs):
        raise GeoProviderUnavailable("photon", "read_timeout")

    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", unavailable)
    result = geo.resolve_lot_geo(None, "Ярославль, улица Свободы, дом 1", bulk=True)
    assert result.status == "GEOCODING_DEGRADED"
    operational = [a for a in result.attempts if a.get("operational")]
    assert operational
    assert all(a["provider"] == "photon" for a in operational)
    assert all(a["source"].startswith("address_geocoder") for a in operational)
