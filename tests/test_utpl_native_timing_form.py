from datetime import datetime

import pytest

from bankrotai.connectors.etp_sources.utpl_contract import (
    UtplLotSchemaError, parse_utpl_detail,
)
from bankrotai.db import SourceLot
from bankrotai.services.source_auction_facts import (
    auction_timing_kind, has_public_offer_period,
)


UTPL_ID = "utpl.ru:public-offers-129083"
UTPL_URL = "https://bankrupt.utpl.ru/public/public-offers/lots/view/129083/"
START = datetime(2026, 11, 23, 15)
END = datetime(2027, 1, 18, 15)


def test_utpl_public_offer_detail_native_route_and_procedure_agree():
    html = """
    <html><body>
    <h2>Информация о публичном предложении №0009451</h2>
    Дата начала первого интервала: 23.11.2026 15:00
    Дата окончания последнего интервала: 18.01.2027 15:00
    <h2>Информация о лоте №1</h2>
    Номер: 1 Наименование: Земельный участок
    Дата начала представления заявок на участие: 23.11.2026 15:00
    Статус: Приём заявок
    Дата окончания представления заявок на участие: 18.01.2027 15:00
    Начальная цена, руб.: 1000,00
    Классификатор ЕФРСБ: Земельные участки Документы
    </body></html>
    """
    parsed = parse_utpl_detail(UTPL_URL, html, external_id=UTPL_ID)
    assert parsed["auction_type"] == "Публичное предложение"
    assert parsed["procedure_number"] == "0009451"
    assert parsed["application_start"] == START
    assert parsed["application_deadline"] == END
    assert parsed["auction_at"] is None
    with pytest.raises(UtplLotSchemaError, match="procedure form contradicts"):
        parse_utpl_detail(
            UTPL_URL.replace("public-offers", "auctions"), html,
            external_id="utpl.ru:auctions-129083",
        )


@pytest.mark.parametrize("defect", [None, "wrong_id", "wrong_url", "missing_proof", "conflict", "wrong_value", "auction"])
def test_utpl_legacy_native_period_requires_exact_value_bound_receipts(defect):
    digest = "a" * 64
    proofs = {field: {
        "source_system": "utpl.ru", "external_id": UTPL_ID, "source_url": UTPL_URL,
        "sha256": digest, "value": value.isoformat(),
    } for field, value in (("application_start_at", START), ("application_deadline", END))}
    raw = {
        "individual_lot_identity_verified": True, "detail_identity_verified": True,
        "verified_source_fields": proofs,
        "map_auction_dates_refresh": {
            "source_system": "utpl.ru", "external_id": UTPL_ID, "sha256": digest,
            "status": "completed", "observed_auction_type": None,
            "observed_fields": ["application_start_at", "application_deadline"],
        },
    }
    if defect == "wrong_id":
        proofs["application_deadline"]["external_id"] = "utpl.ru:public-offers-129084"
    elif defect == "wrong_url":
        proofs["application_start_at"]["source_url"] = UTPL_URL.replace("public-offers", "auctions")
    elif defect == "missing_proof":
        raw.pop("verified_source_fields")
    elif defect == "conflict":
        raw["date_conflicts"] = ["application_deadline"]
    elif defect == "wrong_value":
        proofs["application_deadline"]["value"] = START.isoformat()
    source = SourceLot(
        source_system="utpl.ru", external_id=UTPL_ID, auction_type=None,
        application_start_at=START, application_deadline=END,
        auction_at=END if defect == "auction" else None, raw_data=raw,
    )
    assert auction_timing_kind(source) == ("public_offer" if defect is None else "unknown")
    assert has_public_offer_period(source) is (defect is None)
