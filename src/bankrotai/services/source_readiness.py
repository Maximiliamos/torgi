"""Evidence-backed lifecycle stages for the 22-source ETP inventory.

A source being configured or having a registered connector is not, by itself,
proof that its catalogue, detail parser, canary or production acceptance works.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

STAGES = (
    "discovered",
    "catalogue_verified",
    "detail_verified",
    "parser_tested",
    "canary_ready",
    "production_enabled",
    "paused",
    "retired",
)

LABELS = {
    "discovered": "Обнаружен",
    "catalogue_verified": "Каталог проверен",
    "detail_verified": "Карточки проверены",
    "parser_tested": "Парсер протестирован",
    "canary_ready": "Готов к canary",
    "production_enabled": "В production",
    "paused": "На паузе",
    "retired": "Выведен из эксплуатации",
}

NEXT = {
    "discovered": "Подтвердить каталог, стабильные ID и пагинацию.",
    "catalogue_verified": "Проверить идентичность и ключевые поля карточек.",
    "detail_verified": "Подтвердить регрессионные тесты на реальных примерах.",
    "parser_tested": "Провести ограниченный read-only canary на точной ревизии.",
    "canary_ready": "Зафиксировать production acceptance на развёрнутом SHA.",
    "production_enabled": "Контролировать свежесть, полноту снимков и причины сбоев.",
    "paused": "Не обращаться к источнику до ручного снятия паузы.",
    "retired": "Сохранить историю; новые загрузки не планировать.",
}


def _iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    normalized = value.strip()
    return normalized or None


def _explicit_evidence(
    metadata_json: dict[str, Any] | None,
    stage: str,
) -> dict[str, str] | None:
    root = metadata_json if isinstance(metadata_json, dict) else {}
    values = root.get("readiness_evidence")
    if not isinstance(values, dict):
        return None
    record = values.get(stage)
    if not isinstance(record, dict):
        return None

    verified_at = record.get("verified_at")
    reference = record.get("evidence")
    if not isinstance(verified_at, str) or not verified_at.strip():
        return None
    if not isinstance(reference, str) or not reference.strip():
        return None
    try:
        datetime.fromisoformat(verified_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return {
        "verified_at": verified_at.strip()[:64],
        "evidence": reference.strip()[:240],
    }


def build_source_readiness(
    *,
    discovered: bool,
    configured: bool,
    registered: bool,
    paused: bool,
    retired: bool,
    last_complete_success_at: datetime | str | None = None,
    metadata_json: dict[str, Any] | None = None,
    paused_setting_key: str | None = None,
    paused_setting_updated_at: datetime | str | None = None,
    retired_setting_key: str | None = None,
    retired_setting_updated_at: datetime | str | None = None,
) -> dict[str, Any]:
    """Build readiness only from evidence; config and registration are attributes."""
    catalogue_at = _iso(last_complete_success_at)
    explicit = {
        stage: _explicit_evidence(metadata_json, stage)
        for stage in (
            "detail_verified",
            "parser_tested",
            "canary_ready",
            "production_enabled",
        )
    }
    production_record = explicit["production_enabled"]
    production_verified = configured and production_record is not None

    evidence: dict[str, dict[str, Any]] = {
        "discovered": {
            "verified": bool(discovered),
            "evidence": "direct_etp_catalogue.PROFILES" if discovered else None,
            "verified_at": None,
        },
        "catalogue_verified": {
            "verified": catalogue_at is not None,
            "evidence": "successful_complete_source_run" if catalogue_at else None,
            "verified_at": catalogue_at,
        },
    }
    for stage in ("detail_verified", "parser_tested", "canary_ready"):
        record = explicit[stage]
        evidence[stage] = {
            "verified": record is not None,
            "evidence": record["evidence"] if record else None,
            "verified_at": record["verified_at"] if record else None,
        }
    evidence["production_enabled"] = {
        "verified": production_verified,
        "configured": bool(configured),
        "evidence": production_record["evidence"] if production_verified and production_record else None,
        "verified_at": production_record["verified_at"] if production_verified and production_record else None,
    }
    evidence["paused"] = {
        "active": bool(paused),
        "evidence": paused_setting_key if paused else None,
        "verified_at": _iso(paused_setting_updated_at) if paused else None,
    }
    evidence["retired"] = {
        "active": bool(retired),
        "evidence": retired_setting_key if retired else None,
        "verified_at": _iso(retired_setting_updated_at) if retired else None,
    }

    if retired:
        stage: str | None = "retired"
        reason = "Источник явно выведен из эксплуатации настройкой."
        checked_at = _iso(retired_setting_updated_at)
    elif paused:
        stage = "paused"
        reason = "Для источника включена ручная пауза."
        checked_at = _iso(paused_setting_updated_at)
    elif production_verified and production_record is not None:
        stage = "production_enabled"
        reason = production_record["evidence"]
        checked_at = production_record["verified_at"]
    elif explicit["canary_ready"] is not None:
        stage = "canary_ready"
        reason = explicit["canary_ready"]["evidence"]
        checked_at = explicit["canary_ready"]["verified_at"]
    elif explicit["parser_tested"] is not None:
        stage = "parser_tested"
        reason = explicit["parser_tested"]["evidence"]
        checked_at = explicit["parser_tested"]["verified_at"]
    elif explicit["detail_verified"] is not None:
        stage = "detail_verified"
        reason = explicit["detail_verified"]["evidence"]
        checked_at = explicit["detail_verified"]["verified_at"]
    elif catalogue_at is not None:
        stage = "catalogue_verified"
        reason = "Есть успешный полный проход; карточки и парсер этим не подтверждаются."
        checked_at = catalogue_at
    elif discovered:
        stage = "discovered"
        reason = (
            "Профиль найден; наличие коннектора не подтверждает готовность."
            if registered
            else "Профиль найден; следующие этапы пока не подтверждены."
        )
        checked_at = None
    else:
        stage = None
        reason = "Источник отсутствует в реестре 22 ETP-профилей."
        checked_at = None

    next_action = NEXT.get(stage or "")
    if configured and not production_verified and not paused and not retired:
        reason = (
            f"{reason} Источник включён в конфигурацию, но отдельное evidence "
            "production acceptance отсутствует."
        )
        next_action = "Подтвердить acceptance и записать timestamped evidence на deployed SHA."

    stage_key = stage or ""
    return {
        "readiness_stage": stage,
        "readiness_stage_ru": LABELS.get(stage_key, "Вне реестра"),
        "readiness_reason": reason,
        "readiness_next_action": next_action,
        "readiness_checked_at": checked_at,
        "readiness_evidence": evidence,
    }
