"""Status regressions carried forward from stale ETP branches."""
import pytest

from bankrotai.connectors.etp_sources.asset_classification import classify_etp_category
from bankrotai.connectors.etp_sources.status_normalization import _status


def test_future_application_window_is_scheduled_not_active() -> None:
    assert _status("Ожидается начало приема заявок") == "scheduled"
    assert _status("Ожидается начало приёма заявок") == "scheduled"


def test_completed_application_window_is_not_inferred_active() -> None:
    assert _status("Приём заявок завершён") == "unknown"
    assert _status("Завершен прием заявок") == "unknown"


@pytest.mark.parametrize(("status", "expected"), [
    ("Прием заявок окончен", "unknown"),
    ("Окончен приём заявок", "unknown"),
    ("Приём заявок закрыт", "unknown"),
    ("Приём заявок не идёт", "unknown"),
    ("Прием заявок еще не начался", "scheduled"),
    ("Торги не состоялись. Прием заявок завершен", "closed"),
    ("Прием заявок идет", "active"),
])
def test_lifecycle_markers_precede_generic_application_text(status, expected):
    assert _status(status) == expected


def test_parking_remains_parking_with_or_without_cadastre():
    assert classify_etp_category("Машино-место № 500, 14,9 м²") == "parking"
    assert classify_etp_category("Машино‑место, кадастровый номер 77:03:0010008:22174") == "parking"
    assert classify_etp_category("Квартира с машино-местом в паркинге") == "real_estate"
    assert classify_etp_category("Земельный участок, кадастровый номер 77:03:0010008:22174") == "land"
    assert classify_etp_category("Лот с кадастровым номером 77:03:0010008:22174") == "other"
