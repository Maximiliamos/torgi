"""PostgreSQL inventory snapshot. Run in the ingestion worker with python - < scripts/source_inventory_readonly.py > inventory.csv.

No HTTP requests. All timestamps in Moscow time. Counts in source_lots include historical
entries and other property types. A complete walk of a selected paginator is not evidence
of the number of active real estate sales on the provider's website.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import sys
from typing import Any

EXCLUDED = {"fedresurs.ru", "tbankrot.ru", "tbankrot", "fedresurs"}
UNKNOWN = "неизвестно"
MSK = timezone(timedelta(hours=3))

# Keep the latest attempt even if preflight was skipped. Never reuse a previous
# attempt's successful probe. Do not mix auction_dates jobs with catalogue imports.
SQL = """
WITH attempt AS (
    SELECT id, status, created_at, checkpoint_json
    FROM lot_sync_runs WHERE trigger_type = 'scheduled_incr'
    ORDER BY created_at DESC, id DESC LIMIT 1
), history AS (
    SELECT s.source_system,
        max(s.finished_at) FILTER (WHERE s.status = 'success') AS last_ok,
        max(s.finished_at) FILTER (WHERE s.status IN ('failed', 'partial')) AS last_bad,
        max(s.finished_at) FILTER (WHERE s.status = 'success' AND s.complete_source_run) AS last_walk
    FROM lot_sync_source_runs s JOIN lot_sync_runs r ON r.id = s.sync_run_id
    WHERE r.trigger_type <> 'auction_dates' AND s.source_system = ANY(:sources)
    GROUP BY s.source_system
), stored AS (
    SELECT source_system, count(*) AS n FROM source_lots
    WHERE source_system = ANY(:sources) GROUP BY source_system
)
SELECT CURRENT_TIMESTAMP AS observed, k.name, a.created_at, a.status AS batch_status,
    a.checkpoint_json -> 'preflight' -> 'results' -> k.name AS probe,
    p.value AS paused, h.metadata_json ->> 'circuit_state' AS circuit,
    h.metadata_json ->> 'last_error_category' AS category,
    s.status, s.pages_scanned, s.items_seen, s.items_failed, s.progress_at,
    history.last_ok, history.last_bad, history.last_walk, coalesce(stored.n,0) AS stored
FROM unnest(CAST(:sources AS text[])) AS k(name)
LEFT JOIN attempt a ON TRUE
LEFT JOIN app_settings p ON p.key = 'source_paused:' || k.name
LEFT JOIN source_health_states h ON h.source_system = k.name
LEFT JOIN lot_sync_source_runs s ON s.sync_run_id = a.id AND s.source_system = k.name
LEFT JOIN history ON history.source_system = k.name
LEFT JOIN stored ON stored.source_system = k.name
ORDER BY k.name COLLATE "C"
"""


def stamp(value: datetime | None) -> str:
    if value is None:
        return UNKNOWN
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(MSK).strftime("%Y-%m-%d %H:%M:%S")


def safe(value: Any) -> str:
    if value is None or value == "":
        return UNKNOWN
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def build_inventory(records, scheduled, profiles):
    for row in records:
        source = row["name"]
        if source.casefold() in EXCLUDED:
            continue
        profile = profiles.get(source)
        blocked = profile is not None and profile.status == "blocked"
        paused = str(row.get("paused")).strip().casefold() in {"1", "yes", "on", "true"}
        probe = row.get("probe") or {}
        result = {True: "успех", False: "сбой"}.get(probe.get("success"), UNKNOWN)
        current = row.get("status")
        if not current and row.get("batch_status") == "running" and probe.get("success") is True:
            current = "ещё нет записи"
        yield {
            "Площадка": source,
            "Срез МСК": stamp(row["observed"]),
            "Расписание МСК": "09:00 / 21:00" if source in scheduled else "вне расписания",
            "Пауза": "да" if paused else "нет",
            "Профиль заблокирован": "да" if blocked else "нет",
            "Причина блокировки профиля": profile.blocked_reason if blocked else "—",
            "Состояние защиты источника в базе": row.get("circuit"),
            "Создан общий запуск МСК": stamp(row.get("created_at")),
            "Общий запуск": row.get("batch_status"),
            "Предварительная проверка": result,
            "Ошибка проверки": (probe.get("classification") or {}).get("category") or "—",
            "Загрузка в этом запуске": current,
            "Прогресс МСК": stamp(row.get("progress_at")),
            "Страниц": row.get("pages_scanned"),
            "Просмотрено записей": row.get("items_seen"),
            "Ошибок записей": row.get("items_failed"),
            "Последняя успешная загрузка МСК": stamp(row.get("last_ok")),
            "Последний сбой или частичная загрузка МСК": stamp(row.get("last_bad")),
            "Последняя категория ошибки по журналу здоровья": row.get("category"),
            "Последний успешный обход до конца выбранной выдачи МСК": stamp(row.get("last_walk")),
            "Записей в БД включая архив и другие категории": row["stored"],
            "Активных продаж недвижимости у источника": UNKNOWN,
            "Подтверждённый охват продаж недвижимости": UNKNOWN,
        }


def main() -> None:
    from sqlalchemy import text
    from bankrotai.connectors.etp_sources.profiles import PROFILES
    from bankrotai.db import SessionLocal
    from bankrotai.services.scheduled_ingestion_modes import SCHEDULED_SOURCE_IDS

    profiles = {p.source_id: p for p in PROFILES}
    sources = sorted(k for k in set(profiles) | SCHEDULED_SOURCE_IDS if k.casefold() not in EXCLUDED)
    with SessionLocal() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '20s'"))
        session.execute(text("SET LOCAL max_parallel_workers_per_gather = 0"))
        records = session.execute(text(SQL), {"sources": sources}).mappings().all()
    rows = list(build_inventory(records, SCHEDULED_SOURCE_IDS, profiles))
    if sorted(r["Площадка"] for r in rows) != sources:
        raise RuntimeError("Missing or repeated source in inventory")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), delimiter=";")
    writer.writeheader()
    writer.writerows({k: safe(v) for k, v in row.items()} for row in rows)
    sys.stdout.buffer.write(output.getvalue().encode("utf-8-sig"))


if __name__ == "__main__":
    main()
