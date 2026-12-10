from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bankrotai.db import Base, ProcessedLot
from bankrotai.services.data_quality_kpi import (
    current_data_quality_kpi,
    field_applicability,
)


def _lot(external_id: str, **overrides) -> ProcessedLot:
    values = {
        "external_id": external_id,
        "source": "test",
        "source_system": "test",
        "title": "Земельный участок",
        "description": "",
        "category": "land",
        "auction_status": "active",
        "address": "Ярославская область, г. Ярославль",
        "cadastral_number": "76:23:010101:123",
        "start_price": Decimal("100000.00"),
        "current_price": None,
        "region_code": "76",
        "lot_url": "https://torgi.gov.ru/lot/123",
        "source_url": None,
        "is_archived": False,
        "duplicate_of_id": None,
    }
    values.update(overrides)
    return ProcessedLot(**values)


def _quality(*lots: ProcessedLot) -> dict:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(lots)
        session.commit()
        return current_data_quality_kpi(session)


@pytest.mark.parametrize(
    "category",
    [
        "apartment",
        "living",
        "commercial_room",
        "commercial_building",
        "commercial_building_with_land",
        "house",
        "land",
        "parking",
        "real_estate",
        "unfinished",
    ],
)
def test_real_estate_categories_require_address_and_cadastre(category: str) -> None:
    assert field_applicability(category, None, "address") is True
    assert field_applicability(category, None, "cadastre") is True


@pytest.mark.parametrize(
    "category",
    [
        "car",
        "vehicle",
        "equipment",
        "receivable",
        "receivables",
        "movable",
        "movable_property",
        "transport",
    ],
)
def test_known_movable_and_right_categories_do_not_require_address_or_cadastre(
    category: str,
) -> None:
    assert field_applicability(category, None, "address") is False
    assert field_applicability(category, None, "cadastre") is False


@pytest.mark.parametrize("category", ["other", "complex", "commodity", "unrecognized", ""])
def test_uncertain_categories_remain_unknown(category: str) -> None:
    assert field_applicability(category, None, "address") is None
    assert field_applicability(category, None, "cadastre") is None


def test_property_type_is_positive_property_evidence_but_conflict_stays_unknown() -> None:
    assert field_applicability("other", "ОСЗ", "address") is True
    assert field_applicability("commodity", "встроенное помещение", "cadastre") is True
    assert field_applicability("vehicle", "ОСЗ", "address") is None


def test_non_property_fields_are_required_for_every_category() -> None:
    for field in ("price", "status", "region", "url"):
        assert field_applicability("vehicle", None, field) is True
        assert field_applicability("other", None, field) is True


def test_unsupported_field_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported quality field"):
        field_applicability("land", None, "unknown_field")


def test_unknown_category_does_not_pollute_address_denominator() -> None:
    quality = _quality(
        _lot("land", address=" "),
        _lot("vehicle", category="vehicle", address=None, cadastral_number=None),
        _lot(
            "unknown",
            category="other",
            address=None,
            cadastral_number=None,
            property_type=None,
        ),
    )

    assert quality["population"] == 3
    assert quality["fields"]["address"]["applicable_fields"] == 1
    assert quality["fields"]["address"]["applicable_missing"] == 1
    assert quality["fields"]["address"]["not_applicable"] == 1
    assert quality["fields"]["address"]["unknown_applicability"] == 1
    assert quality["fields"]["cadastre"]["not_applicable"] == 1
    assert quality["fields"]["cadastre"]["unknown_applicability"] == 1
    assert quality["totals"]["applicable_fields"] == 14


def test_empty_population_has_null_completeness_not_zero_percent() -> None:
    quality = _quality()

    assert quality["population"] == 0
    assert quality["completeness_percent"] is None
    assert quality["defect_percent"] is None
    assert quality["fields"]["address"]["completeness_percent"] is None
    assert quality["fields"]["price"]["completeness_percent"] is None


def test_invalid_address_cadastre_status_region_and_url_are_reported() -> None:
    quality = _quality(
        _lot(
            "invalid-fields",
            address="Адрес не указан",
            cadastral_number="76:XX:010101:123",
            auction_status="unknown",
            region_code="999",
            lot_url="javascript:alert(1)",
            source_url=None,
        )
    )

    for field in ("address", "cadastre", "status", "region", "url"):
        assert quality["fields"][field]["invalid"] == 1
        assert quality["fields"][field]["invalid_values"] == 1
        assert quality["fields"][field]["present"] == 0

    assert quality["fields"]["price"]["present"] == 1
    assert quality["totals"]["invalid"] == 5
    assert quality["unknown_status"] == 1


def test_valid_address_cadastre_status_region_and_url_are_present() -> None:
    quality = _quality(
        _lot(
            "valid-fields",
            address="г. Ярославль, ул. Свободы, д. 1",
            cadastral_number="76:23:010101:123",
            auction_status="active",
            region_code="Ярославская область",
            lot_url="https://torgi.gov.ru/lot/123",
        )
    )

    for field in ("address", "cadastre", "status", "region", "url", "price"):
        assert quality["fields"][field]["present"] == 1
        assert quality["fields"][field]["invalid"] == 0
        assert quality["fields"][field]["applicable_missing"] == 0


def test_valid_alternate_url_keeps_field_present_but_reports_bad_url_value() -> None:
    quality = _quality(
        _lot(
            "alternate-url",
            lot_url="ftp://invalid.example/lot",
            source_url="https://torgi.gov.ru/lot/123",
        )
    )

    item = quality["fields"]["url"]
    assert item["present"] == 1
    assert item["invalid"] == 0
    assert item["invalid_values"] == 1
    assert item["partial_invalid"] == 1
    assert item["defect_percent"] == 0.0


def test_cadastral_numbers_list_can_supply_valid_number_and_preserve_bad_alternative() -> None:
    quality = _quality(
        _lot(
            "cadastre-list",
            cadastral_number="bad-number",
            cadastral_numbers=["76:23:010101:123", "also-bad"],
        )
    )

    item = quality["fields"]["cadastre"]
    assert item["present"] == 1
    assert item["invalid"] == 0
    assert item["invalid_values"] == 2
    assert item["partial_invalid"] == 1


@pytest.mark.parametrize(
    (
        "start_price",
        "current_price",
        "present",
        "missing",
        "invalid",
        "invalid_values",
        "partial_invalid",
        "legacy_non_positive",
    ),
    [
        (Decimal("100"), None, 1, 0, 0, 0, 0, 0),
        (Decimal("-100"), Decimal("120"), 1, 0, 0, 1, 1, 1),
        (Decimal("100"), Decimal("-1"), 1, 0, 0, 1, 1, 1),
        (Decimal("-100"), Decimal("0"), 0, 0, 1, 2, 0, 1),
        (None, None, 0, 1, 0, 0, 0, 0),
        (Decimal("0"), None, 0, 0, 1, 1, 0, 1),
        (None, Decimal("250"), 1, 0, 0, 0, 0, 0),
    ],
)
def test_price_alternatives_are_classified_per_lot(
    start_price,
    current_price,
    present: int,
    missing: int,
    invalid: int,
    invalid_values: int,
    partial_invalid: int,
    legacy_non_positive: int,
) -> None:
    quality = _quality(
        _lot(
            "price-case",
            start_price=start_price,
            current_price=current_price,
        )
    )

    item = quality["fields"]["price"]
    assert item["present"] == present
    assert item["applicable_missing"] == missing
    assert item["invalid"] == invalid
    assert item["invalid_values"] == invalid_values
    assert item["partial_invalid"] == partial_invalid
    assert quality["non_positive_price"] == legacy_non_positive


def test_legacy_api_fields_and_population_denominator_remain_available() -> None:
    quality = _quality(
        _lot("complete"),
        _lot(
            "missing",
            address=None,
            cadastral_number=None,
            start_price=None,
            current_price=None,
            region_code=None,
            lot_url=None,
        ),
    )

    expected_legacy_keys = {
        "missing_address",
        "missing_cadastre",
        "missing_price",
        "unknown_status",
        "missing_region",
        "missing_url",
        "non_positive_price",
    }
    assert expected_legacy_keys.issubset(quality)
    assert set(quality["percentages"]) == expected_legacy_keys
    assert quality["missing_address"] == 1
    assert quality["missing_price"] == 1
    assert quality["percentages"]["missing_address"] == 50.0
    assert quality["fields"]["address"]["applicable_missing"] == 1
    assert quality["fields"]["address"]["applicable_fields"] == 2


def test_legacy_non_positive_price_counts_lot_even_when_alternate_price_is_valid() -> None:
    quality = _quality(
        _lot(
            "mixed-price",
            start_price=Decimal("-10"),
            current_price=Decimal("100"),
        )
    )

    assert quality["non_positive_price"] == 1
    assert quality["percentages"]["non_positive_price"] == 100.0
    assert quality["fields"]["price"]["present"] == 1
    assert quality["fields"]["price"]["invalid"] == 0
    assert quality["fields"]["price"]["partial_invalid"] == 1


@pytest.mark.parametrize(
    "address",
    [
        "123",
        "???",
        "https://torgi.gov.ru/lot/123",
        "www.example.com",
        "не указан адрес",
    ],
)
def test_malformed_address_values_are_invalid(address: str) -> None:
    quality = _quality(_lot("bad-address", address=address))
    assert quality["fields"]["address"]["invalid"] == 1
    assert quality["fields"]["address"]["invalid_values"] == 1


@pytest.mark.parametrize(
    "url",
    [
        "ftp://torgi.gov.ru/lot/123",
        "https:///missing-host",
        "https://bad host/lot",
        "https://bad..host/lot",
        "https://bad_host/lot",
        "https://%zz/lot",
    ],
)
def test_malformed_url_values_are_invalid(url: str) -> None:
    quality = _quality(_lot("bad-url", lot_url=url))
    assert quality["fields"]["url"]["invalid"] == 1
    assert quality["fields"]["url"]["invalid_values"] == 1
