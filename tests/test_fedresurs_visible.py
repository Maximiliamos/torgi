import pytest
from bankrotai.connectors.registry.fedresurs_visible import visible_prices, FedresursPublicError

GUID = "fc97f614-13f1-428c-967f-5030765960a7"
TEXT = """Прием заявок
29.04.2019 00:00 — 15.07.2019 00:00
Лот №1
Начальная цена
360 000,00 ₽
Лот №2
Начальная цена
90 000,00 ₽
Лот №3
Начальная цена
810 000,00 ₽"""


def test_chrome_visible_prices():
    def read(document):
        return visible_prices("https://fedresurs.ru/biddings/" + GUID, "ПП-41432 – Федресурс", document,
                              guid=GUID, number="ПП-41432")
    result = read(TEXT)
    assert list(result["start_prices"].values()) == [360000, 90000, 810000]
    assert not result["complete"] and not result["writes"]
    for bad in (TEXT.replace("№2", "№1"), TEXT.replace("Начальная цена", "Задаток"), TEXT + "\nНачальная цена\n42 ₽"):
        with pytest.raises(FedresursPublicError):
            read(bad)


def test_chrome_lots_tab_verifies_total_without_inventing_dates():
    def read(count):
        return visible_prices("https://fedresurs.ru/biddings/" + GUID + "/lots",
                              "ПП-41432. Лоты – Федресурс",
                              f"Найдено записей {count}\nЛот №" + TEXT.split("Лот №", 1)[1],
                              guid=GUID, number="ПП-41432")
    assert read(3)["visible_count_verified"]
    assert read(3)["application_period"] is None
    with pytest.raises(FedresursPublicError):
        read(4)
