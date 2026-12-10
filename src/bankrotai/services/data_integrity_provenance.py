"""GEO provenance and source-evidence verification for data integrity audits."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bankrotai.services.geo_address_candidates import extract_explicit_source_coordinates
from bankrotai.services.property_address_evidence import (
    extract_asset_property_address,
    property_address_precision,
)
from bankrotai.services.source_verification_metadata import (
    geo_input_sha256,
    source_field_evidence_sha256,
    source_field_value_sha256,
    verification_value,
)
from bankrotai.regions import (
    normalize_region_code,
    region_code_from_cadastral_number,
    region_code_from_text,
)

_DEFAULT_BUSINESS_TIMEZONE = "Europe/Moscow"

def _is_sha256(value: Any) -> bool:
    text_value = str(value or "")
    return len(text_value) == 64 and all(char in "0123456789abcdef" for char in text_value)


def _address_key(value: Any) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", str(value or "").casefold()).replace("ё", "е")


def _parse_aware_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _proof(source: Mapping[str, Any], field: str, value: Any) -> tuple[bool, str]:
    """Verify v3 field proof against the actual stored value and exact source identity.

    The legacy `sha256` is a digest of the reviewed evidence bundle, not a digest
    of an individual field. It is checked as a provenance pointer against
    repair_evidence_sha256. The independently recomputed value_sha256 binds the
    persisted field value itself. Legacy v1 entries are intentionally not certified.
    """
    raw = source.get("raw_data")
    if not isinstance(raw, dict):
        return False, "source_raw_data_missing"
    fields = raw.get("verified_source_fields")
    if not isinstance(fields, dict):
        return False, "verified_fields_missing"
    proof = fields.get(field)
    if not isinstance(proof, dict):
        return False, "field_proof_missing"
    if proof.get("proof_version") != 3 or proof.get("field") != field:
        return False, "legacy_or_unknown_proof_version"

    source_field = "source_status" if field == "auction_status" else field
    actual_value = verification_value(value)
    if actual_value != verification_value(source.get(source_field)):
        return False, "field_value_changed"
    if proof.get("value") != actual_value:
        return False, "proof_value_mismatch"
    expected_value_sha = source_field_value_sha256(actual_value)
    if proof.get("value_sha256") != expected_value_sha:
        return False, "field_value_hash_mismatch"

    evidence_sha = proof.get("evidence_sha256") or proof.get("sha256")
    if not _is_sha256(evidence_sha):
        return False, "evidence_digest_invalid"
    if evidence_sha != raw.get("repair_evidence_sha256"):
        return False, "evidence_digest_pointer_mismatch"
    if proof.get("sha256") != evidence_sha:
        return False, "evidence_digest_mismatch"

    if proof.get("source_system") != source.get("source_system"):
        return False, "proof_source_system_mismatch"
    if proof.get("external_id") != source.get("external_id"):
        return False, "proof_external_id_mismatch"
    proof_url = proof.get("source_url")
    source_urls = {source.get("source_url"), source.get("lot_url")} - {None, ""}
    if not isinstance(proof_url, str) or proof_url not in source_urls:
        return False, "proof_source_url_mismatch"

    checked_at_text = proof.get("checked_at_utc")
    checked_at = _parse_aware_timestamp(checked_at_text)
    if checked_at is None:
        return False, "proof_timestamp_invalid"
    if checked_at.astimezone(timezone.utc) > datetime.now(timezone.utc) + timedelta(minutes=5):
        return False, "proof_timestamp_in_future"
    expected_field_evidence_sha = source_field_evidence_sha256(
        field=field,
        source_system=str(source.get("source_system") or ""),
        external_id=str(source.get("external_id") or ""),
        source_url=proof_url,
        checked_at_utc=str(checked_at_text),
        evidence_sha256=str(evidence_sha),
        value=actual_value,
    )
    if proof.get("field_evidence_sha256") != expected_field_evidence_sha:
        return False, "field_evidence_hash_mismatch"
    return True, "verified"


def _as_utc(value: datetime | None, *, naive_timezone: str | None = None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        tz: tzinfo
        if naive_timezone:
            try:
                tz = ZoneInfo(naive_timezone)
            except ZoneInfoNotFoundError:
                tz = ZoneInfo(_DEFAULT_BUSINESS_TIMEZONE)
        else:
            tz = timezone.utc
        value = value.replace(tzinfo=tz)
    return value.astimezone(timezone.utc)


def _age_bucket(value: datetime | None, now_utc: datetime) -> str:
    observed = _as_utc(value)
    if observed is None:
        return "unknown"
    age_days = max(0.0, (now_utc - observed).total_seconds() / 86400)
    if age_days < 1:
        return "lt_1d"
    if age_days < 7:
        return "1_7d"
    if age_days < 30:
        return "7_30d"
    if age_days < 90:
        return "30_90d"
    return "90d_plus"


def _geo_status(
    lot: Mapping[str, Any],
    source: Mapping[str, Any] | None,
    snapshot: Mapping[str, Any] | None,
    canonical_region: str | None,
    has_any_snapshot: bool,
) -> tuple[str, list[str]]:
    reasons: list[str] = []
    hard_conflicts: list[str] = []
    lat, lon = lot.get("current_geo_lat"), lot.get("current_geo_lon")
    if lat is None and lon is None:
        return "absent", ["Координаты отсутствуют"]
    if lat is None or lon is None:
        return "conflict", ["Заполнена только одна координата"]
    try:
        if not (-90 <= float(lat) <= 90 and -180 <= float(lon) <= 180):
            return "conflict", ["Координаты вне допустимого диапазона"]
    except (TypeError, ValueError, OverflowError):
        return "conflict", ["Координаты имеют недопустимый тип"]

    if source is None:
        return "unconfirmed", ["Не найдена исходная запись с точным source_system и external_id"]
    if source.get("processed_lot_id") != lot.get("id"):
        hard_conflicts.append("Исходная запись привязана к другому обработанному лоту")
    if (
        source.get("source_system") != lot.get("source_system")
        or source.get("external_id") != lot.get("external_id")
    ):
        hard_conflicts.append("source_system или external_id исходной записи не совпадает")
    if (
        source.get("cadastral_number")
        and lot.get("cadastral_number")
        and "".join(str(source["cadastral_number"]).split())
        != "".join(str(lot["cadastral_number"]).split())
    ):
        hard_conflicts.append("Кадастровые номера SourceLot и ProcessedLot расходятся")

    region_claims: dict[str, str] = {}
    asset_evidence_address = extract_asset_property_address(
        title=source.get("title"),
        description=source.get("description"),
        cadastral_number=source.get("cadastral_number"),
    )
    asset_evidence_region = region_code_from_text(asset_evidence_address)
    source_address_region = region_code_from_text(source.get("address"))
    lot_address_region = region_code_from_text(lot.get("address"))
    region_values = (
        ("кадастр SourceLot", region_code_from_cadastral_number(source.get("cadastral_number"))),
        ("кадастр ProcessedLot", region_code_from_cadastral_number(lot.get("cadastral_number"))),
        ("адрес SourceLot", source_address_region if not asset_evidence_region or source_address_region == asset_evidence_region else None),
        ("адрес ProcessedLot", lot_address_region if not asset_evidence_region or lot_address_region == asset_evidence_region else None),
        ("регион SourceLot", normalize_region_code(source.get("region_code"))),
        ("регион ProcessedLot", normalize_region_code(lot.get("region_code"))),
        ("название региона SourceLot", region_code_from_text(source.get("region_name"))),
        ("название региона ProcessedLot", region_code_from_text(lot.get("region_name"))),
        ("регион CanonicalLot", normalize_region_code(canonical_region)),
    )
    for label, code in region_values:
        if code:
            region_claims[label] = code

    meta: dict[str, Any] = {}
    source_input: dict[str, Any] | None = None
    if snapshot is None:
        if has_any_snapshot:
            hard_conflicts.append("Сохранённые GEO-снимки не совпадают с текущими координатами или временем наблюдения")
        else:
            return "unconfirmed", ["Для текущих координат отсутствует GEO-снимок"]
    else:
        metadata = snapshot.get("metadata_json")
        meta = metadata if isinstance(metadata, dict) else {}
        snapshot_identity = meta.get("source_identity")
        if not isinstance(snapshot_identity, dict):
            reasons.append("В GEO-снимке отсутствует исходная идентичность")
        elif (
            snapshot_identity.get("source_system") != lot.get("source_system")
            or snapshot_identity.get("external_id") != lot.get("external_id")
        ):
            hard_conflicts.append("Исходная идентичность в GEO-снимке не совпадает с ProcessedLot")
        if meta.get("source_lot_id") != source.get("id"):
            reasons.append("ID исходной записи в GEO-снимке отсутствует или изменился")

        raw_source_input = meta.get("source_input")
        source_input = raw_source_input if isinstance(raw_source_input, dict) else None
        if source_input is None:
            reasons.append("В GEO-снимке отсутствуют точные поля, переданные георезолверу")
        else:
            input_source_system = str(snapshot_identity.get("source_system") or "") if isinstance(snapshot_identity, dict) else ""
            input_external_id = str(snapshot_identity.get("external_id") or "") if isinstance(snapshot_identity, dict) else ""
            expected_input_hash = geo_input_sha256(
                source_system=input_source_system,
                external_id=input_external_id,
                address=source_input.get("address"),
                cadastral_number=source_input.get("cadastral_number"),
                title=source_input.get("title"),
                description=source_input.get("description"),
                region_code=source_input.get("region_code"),
                region_name=source_input.get("region_name"),
            )
            if meta.get("source_input_sha256") != expected_input_hash:
                hard_conflicts.append("SHA-256 GEO-входных данных не соответствует сохранённым исходным полям")
            input_field_hashes = meta.get("source_input_field_sha256")
            input_field_hashes = input_field_hashes if isinstance(input_field_hashes, dict) else {}
            for field_name in ("address", "cadastral_number", "title", "description", "region_code", "region_name"):
                input_value = source_input.get(field_name)
                stored_field_hash = input_field_hashes.get(field_name)
                if input_value in (None, ""):
                    if stored_field_hash is not None:
                        hard_conflicts.append(f"Fingerprint GEO-поля {field_name} не соответствует сохранённому значению")
                elif stored_field_hash != source_field_value_sha256(input_value):
                    hard_conflicts.append(f"Fingerprint GEO-поля {field_name} не соответствует сохранённому значению")
                if input_value != lot.get(field_name):
                    # apply_lot_geo_result may replace the projection address with
                    # the normalized provider result; that is an expected output.
                    if field_name == "address" and lot.get("address") == meta.get("address"):
                        continue
                    reasons.append(f"Поле ProcessedLot {field_name} изменилось после GEO-наблюдения")

        stored_source_hashes = meta.get("source_field_sha256")
        stored_source_hashes = stored_source_hashes if isinstance(stored_source_hashes, dict) else {}
        for field_name in ("address", "cadastral_number", "title", "description", "region_code", "region_name"):
            current_value = source.get(field_name)
            stored_hash = stored_source_hashes.get(field_name)
            if current_value not in (None, "") and not stored_hash:
                reasons.append(f"Для поля SourceLot {field_name} отсутствует fingerprint на момент GEO-наблюдения")
            elif stored_hash and (
                current_value in (None, "") or stored_hash != source_field_value_sha256(current_value)
            ):
                reasons.append(f"Поле SourceLot {field_name} изменилось после GEO-наблюдения")

        stored_proofs = meta.get("source_field_proofs")
        stored_proofs = stored_proofs if isinstance(stored_proofs, dict) else {}
        raw_data = source.get("raw_data")
        source_raw: Mapping[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        current_proofs = source_raw.get("verified_source_fields")
        current_proofs = current_proofs if isinstance(current_proofs, dict) else {}
        for field_name in ("address", "cadastral_number", "title", "description"):
            current_proof = current_proofs.get(field_name)
            stored_proof = stored_proofs.get(field_name)
            if isinstance(current_proof, dict):
                valid, proof_reason = _proof(source, field_name, source.get(field_name))
                if not valid:
                    reasons.append(f"Текущее доказательство поля {field_name} не подтверждено: {proof_reason}")
                elif isinstance(stored_proof, dict) and (
                    stored_proof.get("value_sha256") != current_proof.get("value_sha256")
                ):
                    reasons.append(f"Значение доказательства поля {field_name} изменилось после GEO-наблюдения")
            elif isinstance(stored_proof, dict):
                reasons.append(f"Доказательство поля {field_name} из GEO-снимка больше не доступно")

        if lot.get("current_geo_source") is None:
            reasons.append("У текущей GEO-проекции отсутствует geo_source")
        elif snapshot.get("geo_source") != lot.get("current_geo_source"):
            hard_conflicts.append("geo_source снимка не совпадает с текущей GEO-проекцией")
        if snapshot.get("geo_confidence") != lot.get("current_geo_confidence"):
            reasons.append("Уровень уверенности снимка не совпадает с текущей GEO-проекцией")
        if lot.get("current_geo_observed_at") is None:
            reasons.append("У текущей GEO-проекции отсутствует дата наблюдения")
        elif snapshot.get("observed_at") != lot.get("current_geo_observed_at"):
            hard_conflicts.append("Дата наблюдения снимка не совпадает с текущей GEO-проекцией")
        if snapshot.get("geo_method") not in {"cadastral", "address", "source_coordinates"}:
            reasons.append("Метод геокодирования отсутствует или не входит в известный контракт")
        if not str(meta.get("query") or "").strip():
            reasons.append("В GEO-снимке отсутствует исходный запрос")
        if meta.get("source") != snapshot.get("geo_source"):
            reasons.append("Источник в metadata GEO-снимка не совпадает с geo_source")
        attempts = meta.get("attempts")
        last_attempt = attempts[-1] if isinstance(attempts, list) and attempts else None
        if not (
            isinstance(last_attempt, dict)
            and last_attempt.get("valid") is True
            and last_attempt.get("reason") == "validated"
        ):
            reasons.append("Нет финальной успешной записи валидации геокодирования")

        snapshot_cad = meta.get("cadastral_number")
        expected_cad = source.get("cadastral_number") or lot.get("cadastral_number")
        if expected_cad and snapshot_cad and (
            "".join(str(snapshot_cad).split()) != "".join(str(expected_cad).split())
        ):
            hard_conflicts.append("Кадастровый номер результата геокодирования отличается от исходного объекта")
        elif snapshot_cad and not expected_cad:
            reasons.append("GEO-снимок содержит кадастровый номер без подтверждённого исходного номера")

        if isinstance(source_input, dict):
            input_address_region = region_code_from_text(source_input.get("address"))
            input_region_values = (
                ("кадастр GEO-входа", region_code_from_cadastral_number(source_input.get("cadastral_number"))),
                ("адрес GEO-входа", input_address_region if not asset_evidence_region or input_address_region == asset_evidence_region else None),
                ("регион GEO-входа", normalize_region_code(source_input.get("region_code"))),
                ("название региона GEO-входа", region_code_from_text(source_input.get("region_name"))),
            )
            for label, code in input_region_values:
                if code:
                    region_claims[label] = code
        snapshot_region = region_code_from_text(meta.get("address"))
        if snapshot_region:
            region_claims["адрес GEO-снимка"] = snapshot_region
        if not meta.get("address"):
            reasons.append("В GEO-снимке отсутствует нормализованный адрес")

    unique_regions = set(region_claims.values())
    if len(unique_regions) > 1:
        hard_conflicts.append("Регион кадастра, адресов, нормализованных полей или GEO-снимка расходится")

    geo_method = snapshot.get("geo_method") if snapshot is not None else None
    if geo_method == "cadastral":
        source_cadastre = "".join(str(source.get("cadastral_number") or "").split())
        input_cadastre = "".join(str(source_input.get("cadastral_number") or "").split()) if isinstance(source_input, dict) else ""
        if not source_cadastre:
            reasons.append("В SourceLot отсутствует кадастровый номер для кадастрового геокодирования")
        elif not input_cadastre or input_cadastre != source_cadastre:
            hard_conflicts.append("Кадастровый номер, переданный георезолверу, не совпадает с SourceLot")
        else:
            valid, proof_reason = _proof(source, "cadastral_number", source.get("cadastral_number"))
            if not valid:
                reasons.append(f"Доказательство поля cadastral_number не подтверждено: {proof_reason}")
    elif geo_method in {"address", "source_coordinates"}:
        query_key = _address_key(meta.get("query"))
        if geo_method == "source_coordinates":
            input_address = source_input.get("address") if isinstance(source_input, dict) else None
            explicit_coordinates = extract_explicit_source_coordinates(input_address)
            if explicit_coordinates is None:
                reasons.append("Метод source_coordinates не подтверждён координатами в исходном адресе")
            elif (
                abs(float(lot["current_geo_lat"]) - explicit_coordinates[0]) > 0.000001
                or abs(float(lot["current_geo_lon"]) - explicit_coordinates[1]) > 0.000001
            ):
                hard_conflicts.append("Координаты GEO-проекции расходятся с координатами в исходном адресе")
        source_title = source.get("title")
        source_description = source.get("description")
        source_cadastral_value = source.get("cadastral_number")
        title_asset_address = extract_asset_property_address(
            title=source_title, cadastral_number=source_cadastral_value,
        )
        description_asset_address = extract_asset_property_address(
            description=source_description, cadastral_number=source_cadastral_value,
        )
        title_asset_key = _address_key(title_asset_address)
        description_asset_key = _address_key(description_asset_address)
        conflicting_asset_addresses = bool(
            title_asset_key and description_asset_key and title_asset_key != description_asset_key
        )
        asset_address = extract_asset_property_address(
            title=source_title,
            description=source_description,
            cadastral_number=source_cadastral_value,
        )
        asset_key = _address_key(asset_address)
        source_address_key = _address_key(source.get("address"))
        candidates: list[str] = []
        candidate_addresses: dict[str, str] = {}
        if conflicting_asset_addresses:
            hard_conflicts.append("Заголовок и описание SourceLot содержат разные адреса продаваемого объекта")
        elif asset_key and asset_key in query_key:
            if source_title and _address_key(extract_asset_property_address(
                title=source_title, cadastral_number=source_cadastral_value,
            )) == asset_key:
                candidates.append("title")
                candidate_addresses["title"] = asset_address or ""
            if source_description and _address_key(extract_asset_property_address(
                description=source_description, cadastral_number=source_cadastral_value,
            )) == asset_key:
                candidates.append("description")
                candidate_addresses["description"] = asset_address or ""
            if source_address_key == asset_key:
                candidates.append("address")
                candidate_addresses["address"] = str(source.get("address") or "")
        elif asset_key:
            reasons.append("Запрос геокодирования не совпадает с адресом конкретного объекта из первичного описания")
        elif not conflicting_asset_addresses and source_address_key and source_address_key in query_key:
            candidates.append("address")
            candidate_addresses["address"] = str(source.get("address") or "")

        if geo_method == "address":
            for candidate_address in candidate_addresses.values():
                if property_address_precision(candidate_address) < 4:
                    reasons.append("Адрес геокодирования недостаточно точен: нет подтверждённой улицы и дома")

        if not candidates:
            reasons.append("Запрос геокодирования не связан с подтверждённым адресом или описанием SourceLot")
        else:
            verified_candidate = False
            candidate_failures: list[str] = []
            for field in candidates:
                if not isinstance(source_input, dict) or source_input.get(field) != source.get(field):
                    candidate_failures.append(f"Поле GEO-входа {field} не совпадает с соответствующим полем SourceLot")
                    continue
                valid, proof_reason = _proof(source, field, source.get(field))
                if valid:
                    verified_candidate = True
                    break
                candidate_failures.append(f"Доказательство поля {field} не подтверждено: {proof_reason}")
            if not verified_candidate:
                reasons.extend(candidate_failures)
            if not verified_candidate and not reasons:
                reasons.append("Нет подтверждённого доказательства адреса геокодирования")
    else:
        reasons.append("Неизвестный или отсутствующий метод GEO")

    if hard_conflicts:
        return "conflict", hard_conflicts + reasons
    if reasons:
        return "partially_confirmed", reasons
    # V3 binds persisted fields and the evidence digest pointer, not the original bytes.
    # Never present local lineage consistency as independent primary-source verification.
    return "lineage_confirmed", ["Цепочка сохранённых данных проверена; содержимое первоисточника независимо не проверено"]


