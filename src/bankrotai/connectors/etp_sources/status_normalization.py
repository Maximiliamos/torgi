from __future__ import annotations

import re


def _status(value: str) -> str:
    """Map explicit public-auction states without guessing intermediate stages."""
    lowered = re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip().lower()
    closed_markers = (
        "торги отменен",
        "торги отменён",
        "не состоял",
        "торги заверш",
        "торги окончен",
        "аннулирован",
    )
    if any(marker in lowered for marker in closed_markers):
        return "closed"
    if "приостанов" in lowered:
        return "paused"
    if re.search(
        r"(?:при[её]м\s+заявок\s+(?:заверш|окончен|прекращ|закрыт|не\s+(?:вед[её]тся|ид[её]т))"
        r"|(?:заверш[её]н|окончен|прекращ[её]н|закрыт)\s+при[её]м\s+заявок"
        r"|заявки\s+не\s+принимаются)",
        lowered,
    ):
        return "unknown"
    scheduled_markers = (
        "торги объявлен",
        "статус торгов объявлен",
        "статус торгов по лоту объявлен",
        "извещени",
        "торги назначен",
        "ожидается начало приема заявок",
        "ожидается начало приёма заявок",
    )
    if any(marker in lowered for marker in scheduled_markers):
        return "scheduled"
    if re.search(r"при[её]м\s+заявок\s+(?:ещ[её]\s+)?не\s+нача", lowered):
        return "scheduled"
    if (
        re.search(r"при[её]м\s+заявок(?!\s+заверш)", lowered)
        or "идут торги" in lowered
        or "заявки принимаются" in lowered
    ):
        return "active"
    return "unknown"


def _vertrades_status(value: str) -> str:
    """Normalize only source statuses that have explicit evidence."""

    normalized = _status(value)
    if normalized != "unknown":
        return normalized
    if re.search(r"торги\s+по\s+лоту\s+отмен[её]н", value, re.I):
        return "closed"
    if re.search(r"заверш[её]нн?ые\s+торги", value, re.I):
        return "closed"
    if re.search(r"торги\s+заверш[её]н", value, re.I):
        return "closed"
    return "unknown"
