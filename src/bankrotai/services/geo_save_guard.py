"""Persist GEO results only while their source inputs remain unchanged."""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select

from bankrotai.db import ProcessedLot


def final_geo_result_allowed(lot, result):
    """Cached and fallback results must satisfy the current lot before saving."""
    if result is not None and getattr(result, "confidence", None) == "building" and result.source != "photon":
        return False
    if (result is None or result.lat is None or result.lon is None
            or getattr(result, "source", None) == "manual"):
        return True
    from bankrotai.services.exact_asset_subject import unsafe_asset_geo_reason
    from bankrotai.services.geo_parking_precision import parking_result_rejection

    if reason := unsafe_asset_geo_reason(lot, result) or parking_result_rejection(lot, result):
        lot.needs_geo_check = True
        result.attempts = list(result.attempts or []) + [
            {"source": result.source, "valid": False, "reason": reason}]
        result.error = "validation:" + reason
        return False
    if result.source == "yandex":
        from bankrotai.services.yandex_geocoder import BUILDING_CATEGORIES, policy
        if (policy() is None or lot.category not in BUILDING_CATEGORIES
                or lot.current_geo_lat is not None or lot.current_geo_lon is not None):
            return False
    if result.source == "reestr54" and (lot.current_geo_lat is not None or lot.current_geo_lon is not None):
        # The pilot can fill gaps, not move an existing map point or override
        # a hand-checked location during forced re-geocoding.
        return False
    from bankrotai.geo import single_cadastral_identity, validate_geocoding_result

    if result.source == "photon_locality":
        from sqlalchemy.orm import object_session
        from bankrotai.services.geo_locality import can_save_center

        session = object_session(lot)
        if session is None or not can_save_center(session, lot, result):
            return False
    cadastre, identity_error = single_cadastral_identity(lot.cadastral_number, lot.cadastral_numbers)
    if identity_error == "ambiguous_cadastral_identity" and getattr(lot, "address", None):
        from bankrotai.services.geo_multi_address import common_region, verified_point

        region = common_region(lot.cadastral_number, lot.cadastral_numbers, lot.address,
                               lot.region_code, lot.region_name)
        valid = (getattr(lot, "current_geo_lat", None) is None and getattr(lot, "current_geo_lon", None) is None
                 and any(a.get("source") == "multi_asset_address" and a.get("valid") is True
                         for a in result.attempts or [] if isinstance(a, dict))
                 and verified_point(result, lot.address, region, lot.region_name))
        reason = "multi_asset_address_unverified"
    elif identity_error:
        valid, reason = False, identity_error
    else:
        valid, reason = validate_geocoding_result(result, cadastral_number=cadastre,
            address=lot.address, region_name=lot.region_name, region_code=lot.region_code)
    if valid:
        from bankrotai.services.geo_building_precision import building_precision_rejection

        if building_reason := building_precision_rejection(lot, result):
            valid, reason = False, building_reason
    if not valid:
        lot.needs_geo_check = True
        result.attempts = list(result.attempts or []) + [
            {"source": result.source, "valid": False, "reason": reason}]
        result.error = "validation:" + reason
    return valid


def _same_inputs(lot, item, expected_key):
    from bankrotai.services.geo_backfill import GeoWorkItem, _work_key

    current = GeoWorkItem(
        lot.id, lot.cadastral_number, lot.cadastral_numbers, lot.address,
        lot.title, lot.description, lot.region_name, lot.region_code,
        source_system=lot.source_system, external_id=lot.external_id, category=lot.category,
    )
    return (
        lot.id == item.lot_id and not lot.is_archived
        and lot.duplicate_of_id is None
        and (lot.source_system, lot.external_id) == (item.source_system, item.external_id)
        and _work_key(current) == expected_key
    )


def save_geo_chunk(session_factory: Callable[[], Any], chunk, resolved):
    from bankrotai.services.geo_backfill import _save_geo_item

    with session_factory() as session:
        lots = {lot.id: lot for lot in session.scalars(
            select(ProcessedLot)
            .where(ProcessedLot.id.in_([item.lot_id for _, item in chunk]))
            .order_by(ProcessedLot.id).with_for_update()
        ).all()}
        outcomes = []
        for key, item in chunk:
            lot = lots.get(item.lot_id)
            if lot is None:
                continue
            outcome = (_save_geo_item(session, lot, resolved.get(key))
                       if _same_inputs(lot, item, key) else (False, "geo_input_changed"))
            outcomes.append((item.lot_id, outcome))
        session.commit()
        return outcomes


def save_geo_item_isolated(session_factory: Callable[[], Any], key, item, resolved):
    from bankrotai.services.geo_backfill import _record_scheduled_failure, _save_geo_item

    try:
        with session_factory() as session:
            lot = session.scalar(select(ProcessedLot).where(
                ProcessedLot.id == item.lot_id,
            ).with_for_update())
            if lot is None:
                return None
            if not _same_inputs(lot, item, key):
                return False, "geo_input_changed"
            outcome = _save_geo_item(session, lot, resolved.get(key))
            session.commit()
            return outcome
    except Exception as exc:
        with session_factory() as session:
            _record_scheduled_failure(session, item.lot_id, str(exc))
            session.commit()
        return False, f"persistence:{exc.__class__.__name__}"[:160]
