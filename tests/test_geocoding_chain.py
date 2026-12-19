from __future__ import annotations

# Keep fallback coverage deterministic across provider-chain changes.

from bankrotai.geo import (
    CadastralObjectResult,
    geocoding_result_quality_score,
    resolve_lot_geo,
    validate_geocoding_result,
)


CAD = "76:23:050309:1108"
ADDRESS = "г. Ярославль, ул. Свердлова, д. 5а/17"


def result(source: str, lat: float = 57.6291139, lon: float = 39.8828543, *, cad: str | None = CAD):
    return CadastralObjectResult(
        query=ADDRESS if source in {"photon", "nominatim"} else CAD,
        address=ADDRESS if source in {"photon", "nominatim"} else None,
        cadastral_number=cad,
        lat=lat,
        lon=lon,
        source=source,
        confidence="high",
    )


def install(monkeypatch, *, ik12=None, nspd=None, address=None):
    calls: list[str] = []

    def ik12_search(_query):
        calls.append("ik12")
        return ik12

    def nspd_search(_query):
        calls.append("nspd")
        return nspd

    def address_search(_query, **_kwargs):
        calls.append("address")
        return address

    monkeypatch.setattr("bankrotai.geo.IK12_GEOCODER.search_by_cadastral_number", ik12_search)
    monkeypatch.setattr("bankrotai.geo.CADASTRAL_GEOCODER._search_nspd_geoportal", nspd_search)
    monkeypatch.setattr("bankrotai.geo.CADASTRAL_GEOCODER.search_by_address", address_search)
    return calls


def test_nspd_success_stops_slow_fallback(monkeypatch) -> None:
    calls = install(monkeypatch, nspd=result("nspd"), ik12=result("ik12_cadastral"))
    resolved = resolve_lot_geo(CAD, ADDRESS, region_name="Ярославская область")
    assert resolved.source == "nspd"
    assert "5а/17" in resolved.address
    assert calls == ["nspd"]


def test_ik12_is_interactive_fallback_after_nspd(monkeypatch) -> None:
    calls = install(monkeypatch, ik12=result("ik12_cadastral"))
    assert resolve_lot_geo(CAD, ADDRESS, region_name="Ярославская область").source == "ik12_cadastral"
    assert calls == ["nspd", "ik12"]


def test_address_is_second_fallback(monkeypatch) -> None:
    calls = install(monkeypatch, address=result("nominatim", cad=None))
    assert resolve_lot_geo(CAD, ADDRESS, region_name="Ярославская область").source == "nominatim"
    assert calls == ["nspd", "ik12", "address"]


def test_suspicious_ik12_coordinate_is_rejected(monkeypatch) -> None:
    calls = install(
        monkeypatch,
        nspd=result("nspd", lat=55.7558, lon=37.6176),
        ik12=result("ik12_cadastral"),
    )
    resolved = resolve_lot_geo(CAD, ADDRESS, region_name="Ярославская область")
    assert resolved.source == "ik12_cadastral"
    assert resolved.attempts[0]["reason"] == "city_distance_mismatch"
    assert calls == ["nspd", "ik12"]


def test_all_providers_fail_with_explicit_status(monkeypatch) -> None:
    calls = install(monkeypatch)
    resolved = resolve_lot_geo(CAD, ADDRESS, region_name="Ярославская область")
    assert resolved.status == "GEOCODING_FAILED"
    assert resolved.confidence == "none"
    assert calls == ["nspd", "ik12", "address"]


def test_bulk_mode_skips_slow_fallbacks(monkeypatch) -> None:
    calls = install(monkeypatch)
    resolved = resolve_lot_geo(CAD, ADDRESS, region_name="Ярославская область", bulk=True)
    assert resolved.status == "GEOCODING_FAILED"
    assert calls[0] == "nspd"
    assert "ik12" not in calls
    assert 1 <= calls.count("address") <= 3


def test_bulk_mode_does_not_locate_unproven_alternate_cadastre(monkeypatch) -> None:
    alternate = "76:23:050309:2209"
    calls: list[str] = []

    def nspd_search(query: str):
        calls.append(query)
        if query != alternate:
            return None
        return CadastralObjectResult(
            query=query,
            cadastral_number=alternate,
            lat=57.6291139,
            lon=39.8828543,
            source="nspd",
            confidence="high",
        )

    monkeypatch.setattr("bankrotai.geo.CADASTRAL_GEOCODER._search_nspd_geoportal", nspd_search)
    monkeypatch.setattr(
        "bankrotai.geo.CADASTRAL_GEOCODER.search_by_address",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("address fallback should not run")),
    )

    resolved = resolve_lot_geo(
        CAD,
        ADDRESS,
        cadastral_numbers=[CAD, alternate],
        region_name="Ярославская область",
        bulk=True,
    )

    assert resolved is not None and resolved.lat is None
    assert calls == []
    assert resolved.attempts[0]["reason"] == "ambiguous_cadastral_identity"


def test_yaroslavl_regression_rejects_other_region() -> None:
    valid, reason = validate_geocoding_result(
        result("legacy", lat=56.3269, lon=44.0059),
        cadastral_number=CAD,
        address=ADDRESS,
        region_name="Ярославская область",
    )
    assert valid is False
    assert reason == "city_distance_mismatch"


def test_cadastral_region_rejects_conflicting_address_without_region_field() -> None:
    valid, reason = validate_geocoding_result(
        CadastralObjectResult(
            query="г Ярославль, ул 2-я Тверицкая, д 13",
            lat=57.6385053, lon=39.9134741, source="photon", confidence="medium",
            address="\u042f\u0440\u043e\u0441\u043b\u0430\u0432\u043b\u044c, \u042f\u0440\u043e\u0441\u043b\u0430\u0432\u0441\u043a\u0430\u044f \u043e\u0431\u043b\u0430\u0441\u0442\u044c",
        ),
        cadastral_number="50:16:0102015:1318",
        address="г Ярославль, ул 2-я Тверицкая, д 13",
        region_name=None,
    )

    assert valid is False
    assert reason == "result_cadastral_region_mismatch"


def test_village_lot_rejects_a_different_locality_in_same_region() -> None:
    valid, reason = validate_geocoding_result(
        CadastralObjectResult(
            query="x", lat=57.6396394, lon=39.9670375, source="photon", confidence="high",
            address="\u041a\u0440\u0430\u0441\u043d\u044b\u0439 \u0411\u043e\u0440, \u042f\u0440\u043e\u0441\u043b\u0430\u0432\u0441\u043a\u0430\u044f \u043e\u0431\u043b\u0430\u0441\u0442\u044c",
        ),
        cadastral_number="76:17:204401:372",
        address="\u042f\u0440\u043e\u0441\u043b\u0430\u0432\u0441\u043a\u0430\u044f \u043e\u0431\u043b\u0430\u0441\u0442\u044c, \u042f\u0440\u043e\u0441\u043b\u0430\u0432\u0441\u043a\u0438\u0439 \u0440\u0430\u0439\u043e\u043d, \u0434. \u0413\u0443\u0431\u0446\u0435\u0432\u043e",
        region_name="\u042f\u0440\u043e\u0441\u043b\u0430\u0432\u0441\u043a\u0430\u044f \u043e\u0431\u043b\u0430\u0441\u0442\u044c",
    )

    assert valid is False
    assert reason == "locality_name_mismatch"



def test_canonical_region_code_rejects_outlier_without_cadastre_or_region_name() -> None:
    valid, reason = validate_geocoding_result(
        CadastralObjectResult(
            query="address-only",
            lat=55.0,
            lon=133.0,
            source="photon",
            confidence="high",
            address=None,
        ),
        cadastral_number=None,
        address="г. Казань, ул. Кремлевская, 1",
        region_name=None,
        region_code="16",
    )

    assert valid is False
    assert reason == "region_bounds_mismatch"


def test_explicit_unsupported_region_code_rejects_new_geo_result() -> None:
    valid, reason = validate_geocoding_result(
        CadastralObjectResult(
            query="address-only",
            lat=55.75,
            lon=37.62,
            source="photon",
            confidence="high",
            address=None,
        ),
        cadastral_number="77:01:0000000:1",
        address=None,
        region_name=None,
        region_code="90",
    )

    assert valid is False
    assert reason == "unsupported_region_code"


def test_canonical_region_code_keeps_valid_address_only_coordinate() -> None:
    valid, reason = validate_geocoding_result(
        CadastralObjectResult(
            query="г. Казань, ул. Кремлевская, дом 1",
            lat=55.7963,
            lon=49.1088,
            source="photon",
            confidence="high",
            address="Казань, Кремлевская улица, дом 1",
        ),
        cadastral_number=None,
        address=None,
        region_name=None,
        region_code="16",
    )

    assert valid is True
    assert reason == "validated"

def test_quality_score_rewards_valid_cadastral_coordinate() -> None:
    value = result("nspd")
    value.address = "Ярославль, улица Свердлова, 5а, Ярославская область"

    score = geocoding_result_quality_score(
        value,
        cadastral_number=CAD,
        address=ADDRESS,
        region_name="Ярославская область",
        region_code="76",
    )

    assert 85 <= score <= 100


def test_quality_score_caps_invalid_region_coordinate_below_acceptance_band() -> None:
    value = CadastralObjectResult(
        query="bad",
        cadastral_number=CAD,
        lat=55.7558,
        lon=37.6176,
        source="photon",
        confidence="high",
        address="Москва",
    )

    score = geocoding_result_quality_score(
        value,
        cadastral_number=CAD,
        address=ADDRESS,
        region_name="Ярославская область",
        region_code="76",
    )

    assert score < 50



def test_city_sanity_ignores_city_token_in_owner_name() -> None:
    cad = "76:10:086801:9904"
    stored_address = (
        "Ярославская область, р-н Первомайский, в 100 м по направлению на юго-запад "
        "от ориентира р.п. Пречистое. Собственник имущества: "
        "АО «Газпромнефть-Ярославль»."
    )
    nspd = CadastralObjectResult(
        query=cad,
        cadastral_number=cad,
        lat=58.408487557344046,
        lon=40.32198319708827,
        source="nspd",
        confidence="high",
        address=(
            "Местоположение установлено относительно ориентира, расположенного за "
            "пределами участка. Ориентир р.п.Пречистое. Почтовый адрес ориентира: "
            "Ярославская область, р-н. Первомайский, с/о Пречистенский."
        ),
    )
    valid, reason = validate_geocoding_result(
        nspd,
        cadastral_number=cad,
        address=stored_address,
        region_name="Ярославская область",
        region_code=None,
    )
    assert valid is True
    assert reason == "validated"


def test_crimea_cadastral_district_90_matches_crimea_region_text() -> None:
    cad = "90:14:060401:400"
    nspd = CadastralObjectResult(
        query=cad,
        cadastral_number=cad,
        lat=45.38601459305159,
        lon=32.978697687938094,
        source="nspd",
        confidence="high",
        address=(
            "Республика Крым, Черноморский р-н, Медведевский сельский совет, "
            "комплекс строений и сооружений № 1"
        ),
    )
    valid, reason = validate_geocoding_result(
        nspd,
        cadastral_number=cad,
        address=(
            "Республика Крым, Черноморский район, Медведевский с/с, "
            "комплекс строений и сооружений № 1"
        ),
        region_name=None,
        region_code=None,
    )
    assert valid is True
    assert reason == "validated"


def test_numbered_rural_address_needs_district_evidence_when_cadastre_is_known(monkeypatch):
    address = "Ярославская область. Берёзовский район, д. Новоозёрное, д. 3"
    cad = "76:02:101999:555"
    for label in ("Новоозёрное, 3, Ярославская область",
                  "Новоозёрное, 3, Сосновский район, Ярославская область"):
        wrong = CadastralObjectResult(query="д. Новоозёрное, д. 3", address=label,
                                     lat=57.186, lon=39.414,
                                     source="photon", confidence="high")
        install(monkeypatch, address=wrong)
        resolved = resolve_lot_geo(cad, address, region_name="Ярославская область")
        assert resolved.lat is None
        assert any(item["reason"] == "municipal_district_unverified" for item in resolved.attempts)
    matched = CadastralObjectResult(query=address,
                                   address="Новоозёрное, 3, Берёзовский муниципальный округ, Ярославская область",
                                   lat=57.268, lon=39.046, source="photon", confidence="high")
    install(monkeypatch, address=matched)
    assert resolve_lot_geo(cad, address, region_name="Ярославская область").source == "photon"
