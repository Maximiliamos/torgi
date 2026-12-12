from datetime import datetime, timezone
from pathlib import Path
import runpy
from types import SimpleNamespace


SCRIPT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "source_inventory_readonly.py"))
build_inventory = SCRIPT["build_inventory"]
UNKNOWN = SCRIPT["UNKNOWN"]


def record(source="example.ru", **extra):
    return {"observed": datetime(2026, 12, 12, 22, tzinfo=timezone.utc), "name": source, "stored": 0, **extra}


def test_exclusions_include_paused_sources_and_legacy_aliases():
    records = [record(name) for name in ("fedresurs.ru", "tbankrot.ru", "TBankrot", "example.ru")]
    rows = list(build_inventory(records, {r["name"] for r in records}, {}))
    assert [row["Площадка"] for row in rows] == ["example.ru"]


def test_preflight_never_implies_import_success_or_inventory_coverage():
    entry = record(probe={"success": True, "catalogue_total": 999}, batch_status="running",
                   last_walk=datetime(2026, 12, 11, 23), paused="YES")
    row, = build_inventory([entry], {entry["name"]}, {})
    assert row["Предварительная проверка"] == "успех"
    assert row["Загрузка в этом запуске"] == "ещё нет записи"
    assert row["Последний успешный обход до конца выбранной выдачи МСК"] == "2026-12-12 02:00:00"
    assert row["Срез МСК"] == "2026-12-13 01:00:00"
    assert row["Пауза"] == "да"
    assert row["Активных продаж недвижимости у источника"] == UNKNOWN
    assert row["Подтверждённый охват продаж недвижимости"] == UNKNOWN


def test_failed_preflight_and_unchecked_blocked_profile_are_distinct():
    records = [
        record(probe={"success": False, "classification": {"category": "tls"}}),
        record("blocked.ru"),
    ]
    failed, blocked = build_inventory(
        records, {"example.ru"}, {"blocked.ru": SimpleNamespace(status="blocked", blocked_reason="429")}
    )
    assert failed["Ошибка проверки"] == "tls"
    assert failed["Предварительная проверка"] == "сбой"
    assert blocked["Предварительная проверка"] == UNKNOWN
    assert blocked["Профиль заблокирован"] == "да"
    assert blocked["Расписание МСК"] == "вне расписания"


def test_csv_zero_missing_and_spreadsheet_formula_are_distinct():
    safe = SCRIPT["safe"]
    assert safe(0) == "0"
    assert safe(None) == UNKNOWN
    assert safe(" =SUM(2)") == "' =SUM(2)"
