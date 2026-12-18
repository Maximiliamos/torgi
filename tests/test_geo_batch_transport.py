from unittest.mock import Mock, patch

import pytest
import requests

from bankrotai.services import geo_resilience as health, geo_transport as transport
from bankrotai.services.geo_feature_precision import normalize_house, property_number
from bankrotai.services.geo_locality import _districts


def test_pool_reuses_connection_and_retries_dns_only():
    client = Mock()
    client.get.side_effect = [requests.ConnectionError("getaddrinfo failed"), "ok", "other",
                              requests.ReadTimeout("too slow")]
    with (patch.object(transport.requests, "Session", return_value=client) as constructor,
          patch.object(transport.time, "sleep") as delay, transport.geo_workers(1) as pool):
        def run():
            return pool.submit(transport.cadastral_get, "https://example.invalid", retry_dns=True).result()
        assert run() == "ok"
        assert run() == "other"
        with pytest.raises(requests.ReadTimeout):
            run()
    constructor.assert_called_once()
    client.close.assert_called_once()
    delay.assert_called_once()
    assert client.get.call_count == 4
    assert client.cookies.clear.call_count == 3


def test_resolver_outage_cools_down_without_extending_on_read(monkeypatch):
    data = {}
    monkeypatch.setattr(health, "_load_json", lambda key: data.get(key, {}))
    monkeypatch.setattr(health, "_save_json", lambda key, value, **kw: data.update({key: value}))
    monkeypatch.setattr(health.time, "time", lambda: 1000.0)
    for _ in range(3):
        state = health.record_provider_failure("nspd", "dns_error")
    assert state.circuit_open_until == 1030
    assert health.record_provider_failure("nspd", "dns_error").circuit_open_until == 1060
    health.record_provider_failure("ik12", "dns_error")
    assert health._refresh_global_circuit(1080)["circuit_open_until"] == 1090
    assert not health.provider_allowed("nspd", external=True)
    monkeypatch.setattr(health.time, "time", lambda: 1091.0)
    assert health.provider_allowed("nspd", external=True)
    health.record_provider_success("nspd")
    for _ in range(3):
        state = health.record_provider_failure("nspd", "rate_limited")
    assert state.circuit_open_until == 1391


def test_separate_house_letter_and_municipal_district():
    assert _districts("м.р-н Семилукский") == _districts("Семилукский район") == {"семилукский"}
    assert _districts("м. р-н Семилукский") != _districts("Семёновский район")
    assert property_number("г. Вичуга, пер. Трудовой, дом 2 В") == normalize_house("2В")
    assert property_number("дом 2 в селе") == "2"


def test_partial_street_is_only_a_center_candidate_and_landmarks_are_excluded():
    from types import SimpleNamespace
    from bankrotai.services.geo_locality import locator
    from bankrotai.services.nspdmps import address_skip_reason

    address = "Рязанская область, м.р-н Сараевский, р.п. Сараи, ул. Советская"
    item = SimpleNamespace(address=address, cadastral_number=None, cadastral_numbers=[],
                           region_name="Рязанская область", region_code="62", title="Участок", description="")
    assert locator(item) == ("сараи", "62", "сараевский")
    assert address_skip_reason(address, item.title) == "missing_property_number"
    for extra in (", д. 2", ", участок 5", ", вблизи школы", ", ул. Другая"):
        item.address = address + extra
        assert locator(item) is None
    item.address = address
    item.description = "ул. Советская, дом 2"
    assert locator(item) is None


@pytest.mark.parametrize(("address", "place"), [
    ("Калужская область, д. Харское. Расположение: до г. Калуги – 17 км.", "харское"),
    ("Калужская область, д.Никольское. Сбербанк-АСТ", "никольское"),
    ("с. Покровское. Площадь 835 кв.м", "покровское"),
    ("д. Алтухово земельный участок 27е", "алтухово"),
    ("поселок городского типа Редкино", "редкино"),
    ("д. Куркино (", "куркино"),
    ("г. Вичуга, д. б/н", "вичуга"),
    ("с. им. Карла Либкнехта. Ограничения: санитарная зона", "им. карла либкнехта"),
    ("обл. Московская, г. Истра, д. Алтухово", "алтухово"),
])
def test_locality_excludes_object_and_marketplace_suffixes(address, place):
    from bankrotai.services.geo_feature_precision import expected_locality_name
    assert expected_locality_name(address) == place
