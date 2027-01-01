import pytest
from bankrotai.connectors.registry.fedresurs_chrome import BASE, normalize, trade_period


def sample():
    guid = "11111111-1111-4111-8111-111111111111"
    row = dict(
        label="Лот №2",
        status="Объявлены торги",
        classifiers=["Квартиры"],
        description="Квартира, кадастровый номер 77:04:0002005:5585 Показать еще",
        fields={"Начальная цена": "4 470 000 ₽"},
    )
    return dict(
        guid=guid,
        number="42",
        stamp="2027-01-01",
        card=dict(
            url=BASE + guid,
            title="42 – Федресурс",
            lots=[row],
            fields={
                "Вид торгов": "Открытый аукцион",
                "Прием заявок": "01.01.2090 10:00 — 01.02.2090 10:00",
                "Период торгов": "02.02.2090 10:00 — нет данных",
            },
        ),
    )


def test_chrome_single():
    idx, reason, item = next(normalize(sample()))
    assert idx == 2 and reason == "candidate"
    assert item.start_price == 4470000 and item.auction_at.hour == 10
    assert "Показать еще" not in item.description
    assert not trade_period("нет данных")


def test_fail_closed():
    page = sample()
    page["card"]["title"] = "420 – Федресурс"
    with pytest.raises(ValueError, match="card_identity"):
        list(normalize(page))
    page = sample()
    page["card"]["full"] = "/biddings/" + page["guid"] + "/lots"
    with pytest.raises(ValueError, match="lots_identity"):
        list(normalize(page))


def test_unknown_price():
    page = sample()
    page["card"]["lots"][0]["fields"] = {}
    assert next(normalize(page))[1] == "missing_price"


def test_shared_home_address():
    from bankrotai.connectors.registry.fedresurs_chrome import shared_home_address

    text = (
        "Земельный участок 02:15:150101:12 и жилой дом 02:15:150101:231, "
        "расположенные по адресу: Республика Башкортостан, с Тугай, ул Садовая, д.7."
    )
    assert shared_home_address(text) == "Республика Башкортостан, с Тугай, ул Садовая, д.7"
    assert not shared_home_address(text.replace("расположенные", "расположенный"))
    assert not shared_home_address(text.replace("02:15:150101:12", "52:15:150101:12"))
    assert not shared_home_address(text + " Другой адрес: ул Иная, д. 2")
    assert not shared_home_address(text.replace("жилой дом", "гараж"))


def test_repeated_home():
    from bankrotai.connectors.registry.fedresurs_chrome import shared_home_address

    a = "Самарская область, г. Отрадный, ул. Зеленая, д.10"
    text = f"Жилой дом по адресу: {a}. Кадастровый номер 63:06:0202027:264. Земельный участок по адресу: {a}. Кадастровый номер 63:06:0202027:269."
    assert shared_home_address(text) == a
    assert shared_home_address(text.replace("д.10", "д.11", 1)) is None
    assert shared_home_address(text.replace("д.10", "д.10 корпус 2", 1)) is None
    assert shared_home_address(text.replace("область", "обл.", 1)) == a.replace("область", "обл.")
