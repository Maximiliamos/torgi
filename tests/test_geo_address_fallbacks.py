from __future__ import annotations

# Structured Photon candidates stay bounded and deterministic across provider-chain updates.

from bankrotai.geo import (
    CadastralObjectResult,
    build_geocoding_address_candidates,
    resolve_lot_geo,
)
import bankrotai.geo as geo


def test_address_candidates_include_exact_numbered_address_from_description() -> None:
    candidates = build_geocoding_address_candidates(
        "Московская область, городской округ Химки",
        title="Нежилое помещение",
        description=(
            "Объект расположен по адресу: г. Химки, ул. Молодежная, д. 12. "
            "Площадь 120 кв.м."
        ),
        region_name="Московская область",
    )

    assert candidates
    # An explicit house address in the asset description is more reliable
    # than the coarse region-only field and is now queried first.
    assert "Молодежная" in candidates[0] and "12" in candidates[0]
    assert "Московская область" in candidates[0]
    assert "Площадь" not in candidates[0]


def test_bulk_resolver_prefers_explicit_numbered_asset_address_before_coarse_region(monkeypatch) -> None:
    calls: list[str] = []

    def fake_search(address: str, *, allow_nominatim: bool = True):
        calls.append(address)
        if "Молодежная" not in address:
            return CadastralObjectResult(
                query=address,
                address=address,
                source="photon",
                confidence="none",
                status="GEOCODING_FAILED",
            )
        return CadastralObjectResult(
            query=address,
            address="Химки, улица Молодежная, 12, Московская область",
            lat=55.8880,
            lon=37.4300,
            source="photon",
            confidence="high",
        )

    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", fake_search)

    result = resolve_lot_geo(
        address="Московская область, городской округ Химки",
        title="Нежилое помещение",
        description="Адрес: г. Химки, ул. Молодежная, д. 12.",
        region_name="Московская область",
        bulk=True,
    )

    assert result is not None
    assert result.lat == 55.8880
    assert result.lon == 37.4300
    assert len(calls) == 1
    assert "Молодежная" in calls[0]
    assert result.attempts[-1]["source"] == "address_geocoder"
    assert result.attempts[-1]["valid"] is True


def test_bulk_resolver_uses_structured_photon_candidate_without_public_fallback(monkeypatch) -> None:
    calls: list[tuple[str, bool]] = []

    def fake_search(address: str, *, allow_nominatim: bool = True):
        calls.append((address, allow_nominatim))
        # The full auction-card address misses, while the structured
        # street/locality candidate produced by the builder resolves locally.
        if not address.startswith("5, Центральная улица"):
            return None
        return CadastralObjectResult(
            query=address,
            address="Губцево, Центральная улица, 5, Ярославская область",
            lat=57.7133,
            lon=39.7156,
            source="photon",
            confidence="high",
        )

    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", fake_search)

    resolved = resolve_lot_geo(
        address=(
            "Ярославская область, Ярославский район, деревня Губцево, "
            "Центральная улица, дом 5"
        ),
        region_name="Ярославская область",
        bulk=True,
    )

    assert resolved is not None
    assert resolved.source == "photon"
    assert resolved.lat == 57.7133
    assert len(calls) == 2
    assert calls[0][1] is False
    assert calls[1][1] is False
    assert calls[1][0].startswith("5, Центральная улица")
    assert resolved.attempts[-1]["candidate_index"] == 1
    assert resolved.attempts[-1]["valid"] is True


def test_bulk_resolver_caps_local_photon_candidates(monkeypatch) -> None:
    calls: list[str] = []

    monkeypatch.setattr(
        geo.CADASTRAL_GEOCODER,
        "search_by_address",
        lambda address, **_kwargs: (calls.append(address), None)[1],
    )

    resolved = resolve_lot_geo(
        address=(
            "Ярославская область, Ярославский район, деревня Губцево, "
            "Центральная улица, дом 5"
        ),
        region_name="Ярославская область",
        bulk=True,
    )

    assert resolved is not None
    assert resolved.status == "GEOCODING_FAILED"
    assert len(calls) <= 3


def test_alternate_address_candidate_still_rejects_wrong_region(monkeypatch) -> None:
    def fake_search(address: str, *, allow_nominatim: bool = True):
        if "Молодежная" not in address:
            return None
        return CadastralObjectResult(
            query=address,
            address="Химки, улица Молодежная, 12, Ленинградская область",
            lat=59.90,
            lon=30.30,
            source="photon",
            confidence="high",
        )

    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", fake_search)

    result = resolve_lot_geo(
        address="Московская область, городской округ Химки",
        title="Нежилое помещение",
        description="Адрес: г. Химки, ул. Молодежная, д. 12.",
        region_name="Московская область",
        bulk=True,
    )

    assert result is not None
    assert result.status == "GEOCODING_FAILED"
    assert any(
        attempt["reason"] in {
            "result_cadastral_region_mismatch",
            "result_region_mismatch",
            "locality_name_mismatch",
            "city_distance_mismatch",
        }
        or attempt["valid"] is False
        for attempt in result.attempts
    )

def test_address_candidates_expand_building_parts_and_strip_unit_tail() -> None:
    candidates = build_geocoding_address_candidates(
        "г. Ярославль, ул. Свободы, д. 10, корп. 2, стр. 1, пом. 15",
        region_name="Ярославская область",
    )

    assert candidates
    assert "корпус 2" in candidates[0]
    assert "строение 1" in candidates[0]
    assert any("пом" not in candidate.casefold() and "дом 10" in candidate.casefold() for candidate in candidates)


def test_bulk_resolver_uses_cadastral_provider_address_when_geometry_is_missing(monkeypatch) -> None:
    cad = "76:23:010101:77"
    calls: list[tuple[str, bool]] = []

    monkeypatch.setattr(
        geo.CADASTRAL_GEOCODER,
        "_search_nspd_geoportal",
        lambda query: CadastralObjectResult(
            query=query,
            cadastral_number=cad,
            address="Ярославская область, город Ярославль, улица Свободы, дом 10",
            source="nspd",
            confidence="low",
            error="Объект найден в НСПД, но координаты не получены",
            raw={"properties": {"cad_num": cad, "address":
                 "Ярославская область, город Ярославль, улица Свободы, дом 10"}},
        ),
    )

    def address_search(address: str, *, allow_nominatim: bool = True):
        calls.append((address, allow_nominatim))
        if "Свободы" not in address:
            return None
        return CadastralObjectResult(
            query=address,
            address="Ярославль, улица Свободы, 10, Ярославская область",
            lat=57.6261,
            lon=39.8845,
            source="photon",
            confidence="high",
        )

    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", address_search)

    resolved = resolve_lot_geo(
        cad,
        "Ярославская область, город Ярославль",
        region_name="Ярославская область",
        region_code="76",
        bulk=True,
    )

    assert resolved is not None
    assert resolved.lat == 57.6261
    assert resolved.lon == 39.8845
    assert calls[0][1] is False
    assert "Свободы" in calls[0][0]
    assert resolved.attempts[-1]["source"] == "address_geocoder_cadastral_hint"
    assert resolved.attempts[-1]["valid"] is True


def test_cadastral_provider_address_hint_is_ignored_for_wrong_cadastral_number(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        geo.CADASTRAL_GEOCODER,
        "_search_nspd_geoportal",
        lambda query: CadastralObjectResult(
            query=query,
            cadastral_number="50:01:000000:1",
            address="Московская область, город Химки, улица Молодежная, дом 12",
            source="nspd",
            confidence="high",
        ),
    )
    monkeypatch.setattr(
        geo.CADASTRAL_GEOCODER,
        "search_by_address",
        lambda address, **_kwargs: (calls.append(address), None)[1],
    )

    result = resolve_lot_geo(
        "76:23:010101:77",
        "Ярославская область, город Ярославль",
        region_name="Ярославская область",
        region_code="76",
        bulk=True,
    )

    assert result is not None
    assert result.status == "GEOCODING_FAILED"
    assert all("Молодежная" not in call for call in calls)



def test_multi_asset_resolver_will_not_locate_first_component(monkeypatch):
    a, b = "76:23:010101:77", "76:23:010102:78"
    def fail(*args, **kwargs):
        raise AssertionError("an ambiguous lot must not invoke a provider")
    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "_search_nspd_geoportal", fail)
    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", fail)
    for components in ([a, b], [b, a]):
        result = resolve_lot_geo(a, "Ярославль, улица Свободы, дом 10, дом 11", cadastral_numbers=components)
        assert result.lat is result.lon is None
        assert result.attempts[0]["reason"] == "ambiguous_cadastral_identity"
    malformed = resolve_lot_geo("invalid", cadastral_numbers=[a])
    assert malformed.attempts[0]["reason"] == "malformed_cadastral_identity"


def test_cache_guard_rejects_point_for_one_member_of_an_ambiguous_lot():
    from types import SimpleNamespace
    from bankrotai.services.geo_save_guard import final_geo_result_allowed
    a, b = "76:23:010101:77", "76:23:010102:78"
    lot = SimpleNamespace(cadastral_number=a, cadastral_numbers=[a, b], needs_geo_check=False)
    result = CadastralObjectResult(query=a, cadastral_number=a, source="nspd", confidence="high",
                                   lat=57.62, lon=39.88)
    assert final_geo_result_allowed(lot, result) is False
    assert lot.needs_geo_check and result.attempts[-1]["reason"] == "ambiguous_cadastral_identity"


def test_multi_address_point_verified_again_at_save(monkeypatch):
    from types import SimpleNamespace
    from bankrotai.services.geo_save_guard import final_geo_result_allowed
    address = "Ярославль, улица Свободы, дом 10"
    numbers = ["76:23:010101:77", "76:23:010102:78"]
    def search(query, **kwargs):
        return CadastralObjectResult(query=query, address=address, source="photon",
                                      confidence="high", lat=57.62, lon=39.88)
    monkeypatch.setattr(geo.CADASTRAL_GEOCODER, "search_by_address", search)
    point = resolve_lot_geo(numbers[0], address, cadastral_numbers=numbers, bulk=True)
    assert point.lat == 57.62 and point.cadastral_number is None
    lot = SimpleNamespace(cadastral_number=numbers[0], cadastral_numbers=numbers,
                          address=address, region_name=None, region_code="76")
    assert final_geo_result_allowed(lot, point)
    lot.address = address.replace("10", "20")
    assert not final_geo_result_allowed(lot, point)


def test_multi_address_rejects_multiple_properties_and_conflicting_regions():
    from bankrotai.services.geo_multi_address import common_region

    numbers = ["76:23:010101:77", "76:23:010102:78"]
    address = "Ярославль, улица Свободы, дом 10"
    for extra in (" и 12", "–12", ", д. № 12", "; ул. Мира, 10", ", улица Мира"):
        assert not common_region(None, numbers, address + extra, "76", None)
    assert not common_region(None, numbers, address, "77", None)
    assert not common_region(None, numbers + ["77:23:010102:78"], address, None, None)
