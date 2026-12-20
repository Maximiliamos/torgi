from __future__ import annotations

from bankrotai.extractors import (
    extract_address,
    extract_area,
    extract_area_result,
    extract_price,
    extract_price_result,
)


def test_price_prefers_labeled_price_over_deposit_and_area() -> None:
    text = (
        "Площадь 12 500 м2. Начальная цена: 2 400 000 000 руб. "
        "Задаток 240 000 000 руб."
    )
    result = extract_price_result(text)
    assert result.value == 2_400_000_000
    assert result.rule_id == "price.start_price"
    assert result.confidence == "high"
    assert result.source_fragment
    assert extract_price(text) == result.value


def test_price_does_not_guess_between_unlabeled_amounts() -> None:
    result = extract_price_result("Суммы: 1 000 000 руб. и 2 000 000 руб.")
    assert result.value is None
    assert result.rule_id == "price.ambiguous_currency_amounts"
    assert result.warnings


def test_area_does_not_choose_maximum_when_types_are_ambiguous() -> None:
    text = "Земля 10 000 м2, строение 500 м2."
    result = extract_area_result(text)
    assert result.value is None
    assert result.rule_id == "area.ambiguous_multiple"
    assert extract_area(text) is None


def test_labeled_building_area_has_provenance() -> None:
    text = "Нежилое здание общей площадью 10215.5 м2, участок 25000 м2."
    result = extract_area_result(text)
    assert result.value == 10215.5
    assert result.rule_id == "area.building_labeled"
    assert result.confidence == "high"
    assert result.source_fragment


def test_extract_address_supports_lot_online_labels_and_trims_asset_tail() -> None:
    title = (
        "Нежилые помещения, адрес: Москва, Долгоруковская ул., д. 4А, "
        "этажи -2, -1, имущество (82 поз.)"
    )
    assert extract_address(title) == "Москва, Долгоруковская ул., д. 4А"

    parenthesized = (
        "Адрес (местоположение): Рязанская область, г. Сасово, ул. Ленина, д. 7; "
        "Кадастровый номер 62:27:0010101:15"
    )
    assert extract_address(parenthesized) == "Рязанская область, г. Сасово, ул. Ленина, д. 7"


def test_property_address_does_not_include_cadastre_or_project_sections():
    location = "Тестовая область, Тестовый р-н, рп Пример"
    assert extract_address(
        f"Проектная документация на объект: дом по адресу: {location} "
        "на земельном участке 76:17:12345:678 в составе следующих разделов: Пояснительная записка"
    ) == location
    assert extract_address(f"Адрес: {location}, земельный участок 5") == f"{location}, земельный участок 5"
