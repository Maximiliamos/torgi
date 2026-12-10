"""Evidence-backed readiness stages for the 22 ETP inventory."""
from __future__ import annotations
from datetime import datetime
from typing import Any

STAGES = ("discovered", "catalogue_verified", "detail_verified", "parser_tested",
          "canary_ready", "production_enabled", "paused", "retired")
LABELS = {
 "discovered":"Обнаружен", "catalogue_verified":"Каталог проверен",
 "detail_verified":"Карточки проверены", "parser_tested":"Парсер протестирован",
 "canary_ready":"Готов к canary", "production_enabled":"В production",
 "paused":"На паузе", "retired":"Выведен из эксплуатации",
}
NEXT = {
 "discovered":"Подтвердить каталог, стабильные ID и пагинацию.",
 "catalogue_verified":"Проверить идентичность и ключевые поля карточек.",
 "detail_verified":"Подтвердить регрессионные тесты на реальных примерах.",
 "parser_tested":"Провести ограниченный read-only canary на точной ревизии.",
 "canary_ready":"Включать в production только после отдельного acceptance.",
 "production_enabled":"Контролировать свежесть, полноту снимков и сбои.",
 "paused":"Не обращаться к источнику до снятия ручной паузы.",
 "retired":"Сохранить историю; загрузки не планировать.",
}

def _evidence(metadata: dict[str, Any] | None, stage: str):
    root = metadata if isinstance(metadata, dict) else {}
    values = root.get("readiness_evidence")
    item = values.get(stage) if isinstance(values, dict) else None
    if not isinstance(item, dict): return None
    at, ref = item.get("verified_at"), item.get("evidence")
    if not isinstance(at, str) or not isinstance(ref, str) or not ref.strip(): return None
    try: datetime.fromisoformat(at.replace("Z","+00:00"))
    except ValueError: return None
    return {"verified_at":at[:64], "evidence":ref[:240]}

def build_source_readiness(*, discovered: bool, configured: bool, registered: bool,
                           paused: bool, retired: bool, last_complete_success_at=None,
                           metadata_json: dict[str, Any] | None=None):
    full_at = last_complete_success_at.isoformat() if isinstance(last_complete_success_at, datetime) else last_complete_success_at
    ev = {"discovered":{"verified":bool(discovered),"evidence":"22_source_profile_registry" if discovered else None,"verified_at":None},
          "catalogue_verified":{"verified":bool(full_at),"evidence":"successful_complete_source_run" if full_at else None,"verified_at":full_at}}
    explicit = {s:_evidence(metadata_json,s) for s in ("detail_verified","parser_tested","canary_ready")}
    for s,v in explicit.items(): ev[s]={"verified":v is not None,"evidence":v["evidence"] if v else None,"verified_at":v["verified_at"] if v else None}
    ev["production_enabled"]={"verified":bool(configured),"evidence":"default_source_specs" if configured else None,"verified_at":None}
    ev["paused"]={"active":bool(paused),"evidence":"source_paused_setting" if paused else None}
    ev["retired"]={"active":bool(retired),"evidence":"source_retired_setting" if retired else None}
    if retired: stage, reason, at = "retired","Источник явно выведен из эксплуатации.",None
    elif paused: stage, reason, at = "paused","Включена ручная пауза.",None
    elif configured: stage, reason, at = "production_enabled","Источник включён в default_source_specs; это не гарантия здоровья.",None
    elif explicit["canary_ready"]: stage, reason, at = "canary_ready",explicit["canary_ready"]["evidence"],explicit["canary_ready"]["verified_at"]
    elif explicit["parser_tested"]: stage, reason, at = "parser_tested",explicit["parser_tested"]["evidence"],explicit["parser_tested"]["verified_at"]
    elif explicit["detail_verified"]: stage, reason, at = "detail_verified",explicit["detail_verified"]["evidence"],explicit["detail_verified"]["verified_at"]
    elif full_at: stage, reason, at = "catalogue_verified","Есть успешный полный проход; индивидуальные карточки этим не подтверждаются.",full_at
    elif discovered:
        stage, reason, at = "discovered","Профиль найден; наличие коннектора не подтверждает готовность." if registered else "Профиль найден; следующие этапы не подтверждены.",None
    else: stage, reason, at = None,"Нет в реестре.",None
    return {"readiness_stage":stage,"readiness_stage_ru":LABELS.get(stage,"Вне реестра"),
            "readiness_reason":reason,"readiness_next_action":NEXT.get(stage),
            "readiness_checked_at":at,"readiness_evidence":ev}
