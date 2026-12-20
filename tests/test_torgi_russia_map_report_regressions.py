import pytest

from bankrotai.torgi_russia import TorgiRussiaClient

CITY_ADDRESS = "Ярославская обл., г. Рыбинск, пр-кт Северный, д. 17"
FIELD_ADDRESS = "Ярославская область, р-н Ярославский, с/о Лесной, СНТ Яблоко, учк 32"


@pytest.mark.parametrize(("description", "expected"), [
    (f"Жилое помещение, назначение - жилое, местонахождение: {CITY_ADDRESS}, "
     "кв. 17. Есть зарегистрированные физические лица.", CITY_ADDRESS),
    (f"Земельный участок, Адрес: {FIELD_ADDRESS} Общая площадь, м2: 1114 +/- 12 "
     "Вид права: Собственность Имущество принадлежит супругу должника", FIELD_ADDRESS),
    (f"Земельный участок, расположенный по адресу: Местоположение установлено относительно "
     f"ориентира, расположенного в границах участка. Почтовый адрес ориентира: {FIELD_ADDRESS}. "
     "Вид разрешенного использования объекта – для садоводства", FIELD_ADDRESS),
    (f"Земельный участок, Адрес: {FIELD_ADDRESS}. Залог, залогодержатель: Банк.",
     FIELD_ADDRESS),
    (f"Имущество, расположенное по адресу: {CITY_ADDRESS}, в составе: Помещение, "
     f"назначение: нежилое, местонахождение: {CITY_ADDRESS}", CITY_ADDRESS),
    (f"Земельный участок, по адресу: Местоположение установлено относительно ориентира, "
     f"расположенного вне границ участка. Почтовый адрес ориентира: {FIELD_ADDRESS}", None),
    (f"Место осмотра, местонахождение: {CITY_ADDRESS}", None),
    (f"Дом, адрес: {CITY_ADDRESS}; участок, адрес: {FIELD_ADDRESS}", None),
])
def test_exact_detail_uses_asset_only_address(description, expected):
    detail = TorgiRussiaClient.parse_detail_payload({"information": f"<p>{description}</p>"})
    assert detail["address"] == expected
