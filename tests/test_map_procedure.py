from types import SimpleNamespace

from bankrotai.services.map_procedure import procedure


def test_sber_purchase_is_scoped_to_verified_goods():
    sale = SimpleNamespace(source_system="sberbank-ast.ru")
    data = {"source_purchase_id": "2345"}
    assert procedure(sale, data) == (None, None)
    data["individual_lot_identity_verified"] = True
    mirror = SimpleNamespace(source_system="torgi-russia.ru",
        etp_url="https://utp.sberbank-ast.ru/Bankruptcy/NBT/PurchaseView/8/0/0/2345")
    assert procedure(sale, data) == procedure(mirror, {}) == ("sber:2345", None)


def test_fedresurs_requires_matching_lot_and_platform():
    sale = SimpleNamespace(source_system="fedresurs.ru", external_id="listing:3")
    data = {"lot_number": 3, "lot": {"number": 3}, "bidding": {
        "tradePlace": {"name": "Межрегиональная Электронная Торговая Система"},
        "number": "123-МЭТС-3"}}
    assert procedure(sale, data) == ("mets:123", "3")
    data["bidding"]["number"] = "123-МЭТС-2"
    assert procedure(sale, data) == (None, None)
