"""Evidence-backed lifecycle stages for the 22-source ETP inventory.

A source being configured or having a registered connector is not, by itself,
proof that its catalogue, detail parser, canary or production acceptance works.
"""
from __future__ import annotations

import re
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
    "canary_ready": "Готов к пробному запуску",
    "production_enabled": "В боевой среде",
    "paused": "На паузе",
    "retired": "Выведен из эксплуатации",
}

NEXT = {
    "discovered": "Подтвердить каталог, стабильные ID и пагинацию.",
    "catalogue_verified": "Проверить идентичность и ключевые поля карточек.",
    "detail_verified": "Подтвердить регрессионные тесты на реальных примерах.",
    "parser_tested": "Провести ограниченную проверку без записи данных на точной ревизии.",
    "canary_ready": "Зафиксировать приёмку боевого развёртывания с указанием точного SHA.",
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
    verified_sha = record.get("verified_sha")
    if not isinstance(verified_at, str) or not verified_at.strip():
        return None
    if not isinstance(reference, str) or not reference.strip():
        return None
    if not isinstance(verified_sha, str) or re.fullmatch(r"[0-9a-fA-F]{40}", verified_sha.strip()) is None:
        return None
    try:
        datetime.fromisoformat(verified_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return {
        "verified_at": verified_at.strip()[:64],
        "evidence": reference.strip()[:240],
        "verified_sha": verified_sha.strip().lower(),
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
    deployed_sha: str | None = None,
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

    catalogue_verified = discovered and catalogue_at is not None
    detail_verified = catalogue_verified and explicit["detail_verified"] is not None
    parser_tested = detail_verified and explicit["parser_tested"] is not None
    canary_ready = parser_tested and explicit["canary_ready"] is not None
    production_record = explicit["production_enabled"]
    current_sha = str(deployed_sha or "").strip().lower()
    exact_deploy = bool(
        re.fullmatch(r"[0-9a-f]{40}", current_sha)
        and production_record is not None
        and production_record["verified_sha"] == current_sha
    )
    canary_record = explicit["canary_ready"]
    exact_canary = canary_record is not None and canary_record["verified_sha"] == current_sha
    production_verified = (
        canary_ready and registered and configured and exact_deploy and exact_canary
    )

    paused_verified = paused and bool(paused_setting_key)
    retired_verified = retired and bool(retired_setting_key)

    evidence: dict[str, dict[str, Any]] = {
        "discovered": {
            "verified": bool(discovered),
            "evidence": "direct_etp_catalogue.PROFILES" if discovered else None,
            "verified_at": None,
        },
        "catalogue_verified": {
            "verified": catalogue_verified,
            "evidence": "successful_complete_source_run" if catalogue_verified else None,
            "verified_at": catalogue_at,
        },
        "detail_verified": {
            "verified": detail_verified,
            "evidence_present": explicit["detail_verified"] is not None,
            "evidence": explicit["detail_verified"]["evidence"] if detail_verified and explicit["detail_verified"] else None,
            "verified_at": explicit["detail_verified"]["verified_at"] if detail_verified and explicit["detail_verified"] else None,
            "verified_sha": explicit["detail_verified"]["verified_sha"] if detail_verified and explicit["detail_verified"] else None,
        },
        "parser_tested": {
            "verified": parser_tested,
            "evidence_present": explicit["parser_tested"] is not None,
            "evidence": explicit["parser_tested"]["evidence"] if parser_tested and explicit["parser_tested"] else None,
            "verified_at": explicit["parser_tested"]["verified_at"] if parser_tested and explicit["parser_tested"] else None,
            "verified_sha": explicit["parser_tested"]["verified_sha"] if parser_tested and explicit["parser_tested"] else None,
        },
        "canary_ready": {
            "verified": canary_ready,
            "evidence_present": explicit["canary_ready"] is not None,
            "evidence": explicit["canary_ready"]["evidence"] if canary_ready and explicit["canary_ready"] else None,
            "verified_at": explicit["canary_ready"]["verified_at"] if canary_ready and explicit["canary_ready"] else None,
            "verified_sha": explicit["canary_ready"]["verified_sha"] if canary_ready and explicit["canary_ready"] else None,
        },
        "production_enabled": {
            "verified": production_verified,
            "configured": bool(configured),
            "registered": bool(registered),
            "deployment_sha_matches": exact_deploy,
            "canary_sha_matches": exact_canary,
            "evidence_present": production_record is not None,
            "evidence": production_record["evidence"] if production_verified and production_record else None,
            "verified_at": production_record["verified_at"] if production_verified and production_record else None,
            "verified_sha": production_record["verified_sha"] if production_verified and production_record else None,
        },
        "paused": {
            "active": paused_verified,
            "evidence": paused_setting_key if paused_verified else None,
            "verified_at": _iso(paused_setting_updated_at) if paused_verified else None,
        },
        "retired": {
            "active": retired_verified,
            "evidence": retired_setting_key if retired_verified else None,
            "verified_at": _iso(retired_setting_updated_at) if retired_verified else None,
        },
    }

    if retired_verified:
        stage: str | None = "retired"
        reason = "Источник явно выведен из эксплуатации настройкой."
        checked_at = _iso(retired_setting_updated_at)
    elif paused_verified:
        stage = "paused"
        reason = "Для источника включена ручная пауза."
        checked_at = _iso(paused_setting_updated_at)
    elif production_verified and production_record is not None:
        stage = "production_enabled"
        reason = production_record["evidence"]
        checked_at = production_record["verified_at"]
    elif canary_ready and explicit["canary_ready"] is not None:
        stage = "canary_ready"
        reason = explicit["canary_ready"]["evidence"]
        checked_at = explicit["canary_ready"]["verified_at"]
    elif parser_tested and explicit["parser_tested"] is not None:
        stage = "parser_tested"
        reason = explicit["parser_tested"]["evidence"]
        checked_at = explicit["parser_tested"]["verified_at"]
    elif detail_verified and explicit["detail_verified"] is not None:
        stage = "detail_verified"
        reason = explicit["detail_verified"]["evidence"]
        checked_at = explicit["detail_verified"]["verified_at"]
    elif catalogue_verified:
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
    if configured and not production_verified and not paused_verified and not retired_verified:
        reason = (
            f"{reason} Источник включён в конфигурацию, но подтверждение приёмки "
            "боевого развёртывания отсутствует или не подтверждены предыдущие этапы."
        )
        next_action = "Завершить проверку карточек, парсера и пробный запуск; зафиксировать приёмку на SHA развёрнутой версии."

    stage_key = stage or ""
    return {
        "readiness_stage": stage,
        "readiness_stage_ru": LABELS.get(stage_key, "Вне реестра"),
        "readiness_reason": reason,
        "readiness_next_action": next_action,
        "readiness_checked_at": checked_at,
        "readiness_evidence": evidence,
    }
