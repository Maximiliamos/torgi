"""Fail-closed current publication predicate for explicit building points."""
from sqlalchemy import BigInteger, String, and_, case, cast, func, literal, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement

from bankrotai.db import LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.services.geo_building_precision import ANCILLARY_BUILDINGS, CADASTRAL_PATTERN, MAX_RAW_PROOF_TEXT
from bankrotai.services.geo_building_source_digest import INGESTION_VOLATILE_PATTERNS


class _JsonBooleanToken(FunctionElement):
    """Exact JSON boolean token; never cast arbitrary strings to SQL BOOLEAN."""
    type = String()
    inherit_cache = True


@compiles(_JsonBooleanToken)
@compiles(_JsonBooleanToken, "sqlite")
def _sqlite_json_boolean(element, compiler, **kwargs):
    root, path, *_ = list(element.clauses)
    return "json_type(%s, %s)" % (compiler.process(root, **kwargs), compiler.process(path, **kwargs))


@compiles(_JsonBooleanToken, "postgresql")
def _postgres_json_boolean(element, compiler, **kwargs):
    root, _, *keys = list(element.clauses)
    return "CAST(jsonb_extract_path(CAST(%s AS JSONB), %s) AS TEXT)" % (
        compiler.process(root, **kwargs), ", ".join(compiler.process(key, **kwargs) for key in keys),
    )


class SourceRawProofDigest(FunctionElement):
    """Hash the database's stored JSON, never copy raw source contents to the snapshot."""
    type = String()
    inherit_cache = True


@compiles(SourceRawProofDigest)
@compiles(SourceRawProofDigest, "sqlite")
def _sqlite_raw_proof_digest(element, compiler, **kwargs):
    root = list(element.clauses)[0]
    return "bankrotai_building_raw_sha256(CAST(%s AS TEXT))" % compiler.process(root, **kwargs)


@compiles(SourceRawProofDigest, "postgresql")
def _postgres_raw_proof_digest(element, compiler, **kwargs):
    root = list(element.clauses)[0]
    obj = f"CAST({compiler.process(root, **kwargs)} AS JSONB)"
    valid = [f"jsonb_typeof({obj}) = 'object'"]
    filtered = obj
    for key, pattern in INGESTION_VOLATILE_PATTERNS.items():
        literal_key = compiler.render_literal_value(key, String())
        literal_pattern = compiler.render_literal_value(f"^{pattern}$", String())
        field = f"jsonb_extract_path({obj}, {literal_key})"
        field_text = f"jsonb_extract_path_text({obj}, {literal_key})"
        valid.append(f"({field} IS NULL OR (jsonb_typeof({field}) = 'string' AND {field_text} ~ {literal_pattern}))")
        filtered += f" - {literal_key}"
    return (f"CASE WHEN {' AND '.join(valid)} THEN "
            f"encode(sha256(convert_to(CAST(({filtered}) AS TEXT), 'UTF8')), 'hex') ELSE NULL END")


def _json_boolean(root, *keys):
    return _JsonBooleanToken(root, literal("$." + ".".join(keys)), *(literal(key) for key in keys))


def _empty_json(value):
    text = value.as_string()
    return or_(text.is_(None), text.in_(("[]", "null", "")))


def _safe_numeric(value):
    # PostgreSQL JSON text casts must not raise on malformed/stale proof.
    text = cast(value.as_string(), String)
    return case((text.regexp_match(r"^-?[0-9]{1,18}(?:\.[0-9]{1,18})?(?:[eE][+-]?[0-9]{1,2})?$"),
                 value.as_float()), else_=None)


def _safe_id(value):
    text = cast(value.as_string(), String)
    return case((text.regexp_match(r"^[0-9]{1,18}$"), cast(text, BigInteger)), else_=None)


def building_projection_condition(lot=ProcessedLot, *, snapshot_id=None):
    """Require the actual current snapshot AND its exact still-current source owner.

    Existing unmarked points are handled by the caller's unchanged policies.
    """
    snap = aliased(LotGeoSnapshot)
    owner = aliased(SourceLot)
    newer = aliased(LotGeoSnapshot)
    metadata = snap.metadata_json
    info = metadata["info"]
    native = info["photon_native_feature"]
    props = native["properties"]
    coords = native["geometry"]["coordinates"]
    checked_native = info["building_validated_native"]
    checked_props = checked_native["properties"]
    checked_coords = checked_native["geometry"]["coordinates"]
    source_input = metadata["source_input"]
    raw = owner.raw_data
    receipt = or_(
        and_(_json_boolean(raw, "detail_identity_verified") == "true",
             raw["detail_external_id"].as_string() == owner.external_id),
        and_(owner.source_system == "sistematorg.com",
             _json_boolean(raw, "individual_lot_identity_verified") == "true",
             _json_boolean(raw, "per_lot_detail_verified") == "true",
             _json_boolean(raw, "is_property_lot") == "true",
             owner.external_id == literal("sistematorg.com:") + raw["trade_id"].as_string()
             + literal(":") + raw["lot_id"].as_string()),
    )
    current_input = [
        source_input[name].as_string().is_not_distinct_from(getattr(lot, name))
        for name in ("address", "title", "description", "region_code", "region_name", "cadastral_number")
    ]
    return and_(
        lot.current_geo_confidence == "building",
        lot.current_geo_source == "photon",
        lot.current_geo_lat.is_not(None), lot.current_geo_lon.is_not(None),
        lot.current_geo_observed_at.is_not(None), func.length(lot.geo_input_hash) == 64,
        lot.needs_geo_check.is_(False),
        or_(lot.cadastral_number.is_(None), lot.cadastral_number == ""),
        or_(lot.cadastral_numbers.is_(None), cast(lot.cadastral_numbers, String).in_(("[]", "null"))),
        select(snap.id).join(owner, owner.id == _safe_id(metadata["source_lot_id"])).where(
            snap.lot_id == lot.id,
            *([snap.id == snapshot_id] if snapshot_id is not None else []),
            ~select(newer.id).where(newer.lot_id == lot.id, newer.observed_at == lot.current_geo_observed_at,
                                    newer.centroid_lat == lot.current_geo_lat, newer.centroid_lon == lot.current_geo_lon,
                                    newer.id > snap.id).correlate(lot, snap).exists(),
            snap.centroid_lat == lot.current_geo_lat, snap.centroid_lon == lot.current_geo_lon,
            snap.observed_at == lot.current_geo_observed_at,
            snap.geo_source == "photon", snap.geo_confidence == "building", snap.geo_method == "address",
            or_(snap.geometry_json.is_(None), cast(snap.geometry_json, String) == 'null'),
            metadata["source_identity"]["source_system"].as_string() == lot.source_system,
            metadata["source_identity"]["external_id"].as_string() == lot.external_id,
            func.length(metadata["source_input_sha256"].as_string()) == 64,
            func.length(metadata["source_field_sha256"]["title"].as_string()) == 64,
            func.length(metadata["source_field_sha256"]["address"].as_string()) == 64,
            _json_boolean(metadata, "has_boundary") == "false",
            metadata["cadastral_number"].as_string().is_(None),
            *current_input,
            info["precision"].as_string() == "building",
            info["provider_confidence"].as_string().in_(("high", "medium")),
            _json_boolean(metadata, "info", "photon_building_unique") == "true",
            info["building_geo_input_hash"].as_string() == lot.geo_input_hash,
            info["building_source_external_id"].as_string() == lot.external_id,
            _safe_id(info["building_source_lot_id"]) == owner.id,
            native["geometry"]["type"].as_string() == "Point",
            _safe_numeric(coords[0]) == lot.current_geo_lon, _safe_numeric(coords[1]) == lot.current_geo_lat,
            _safe_id(props["osm_id"]) > 0, props["osm_type"].as_string().in_(("N", "W", "R")),
            props["osm_key"].as_string() == "building", props["type"].as_string() == "house",
            props["osm_value"].as_string().is_not(None), func.length(func.trim(props["osm_value"].as_string())) > 0,
            func.lower(func.trim(props["osm_value"].as_string())).not_in(ANCILLARY_BUILDINGS),
            func.upper(props["countrycode"].as_string()) == "RU",
            checked_native["geometry"]["type"].as_string() == "Point",
            _safe_numeric(checked_coords[0]) == lot.current_geo_lon,
            _safe_numeric(checked_coords[1]) == lot.current_geo_lat,
            _safe_id(checked_props["osm_id"]) == _safe_id(props["osm_id"]),
            *(checked_props[key].as_string().is_not_distinct_from(props[key].as_string()) for key in (
                "osm_type", "osm_key", "osm_value", "type", "countrycode", "state", "city", "town",
                "village", "hamlet", "locality", "district", "county", "municipality", "street", "housenumber")),

            owner.processed_lot_id == lot.id, owner.source_system == lot.source_system,
            owner.external_id == lot.external_id, owner.is_active.is_(True), owner.is_archived.is_(False),
            owner.source_status.in_(("active", "scheduled")), lot.auction_status.in_(("active", "scheduled")),
            lot.is_archived.is_(False), lot.duplicate_of_id.is_(None),
            owner.title.is_not_distinct_from(lot.title), owner.description.is_not_distinct_from(lot.description),
            owner.address.is_not_distinct_from(lot.address), owner.region_code.is_not_distinct_from(lot.region_code),
            info["building_category"].as_string().is_not_distinct_from(lot.category),
            info["building_source_category"].as_string().is_not_distinct_from(owner.category),
            info["building_source_region_name"].as_string().is_not_distinct_from(owner.region_name),
            info["building_source_auction_type"].as_string().is_not_distinct_from(owner.auction_type),
            info["building_source_transaction"].as_string().is_not_distinct_from(raw["typeTransaction"].as_string()),
            info["building_official_transaction"].as_string().is_not_distinct_from(raw["raw"]["typeTransaction"].as_string()),
            or_(owner.cadastral_number.is_(None), owner.cadastral_number == ""),
            or_(_json_boolean(raw, "source_sale_eligibility").is_(None),
                _json_boolean(raw, "source_sale_eligibility").in_(("true", "null"))),
            func.length(cast(raw, String)) <= MAX_RAW_PROOF_TEXT,
            func.length(info["building_source_raw_sha256"].as_string()) == 64,
            info["building_source_raw_sha256"].as_string() == SourceRawProofDigest(raw),
            ~cast(raw, String).regexp_match(CADASTRAL_PATTERN.removeprefix(r"\b")),
            *(_empty_json(raw[key]) for key in ("cadastral_numbers", "cadastrals", "cadastral_number",
                                                "cadastralNumber", "cadNumber")),
            *(_empty_json(raw["raw"][key]) for key in ("cadastral_numbers", "cadastrals", "cadastral_number",
                                                       "cadastralNumber", "cadNumber")),
            receipt,
        ).correlate(lot).exists(),
    )


def public_geo_projection_condition(lot=ProcessedLot):
    """Non-building projections retain their existing policy unchanged."""
    # CASE confines the correlated proof lookup to the new marker population.
    return case((lot.current_geo_confidence == "building", building_projection_condition(lot)),
                else_=True).is_(True)


def map_geo_coverage(session, population, has_geo):
    building = ProcessedLot.current_geo_confidence == "building"
    raw_point = ProcessedLot.current_geo_lat.is_not(None) & ProcessedLot.current_geo_lon.is_not(None)
    return session.execute(select(
        func.count(), func.count().filter(has_geo), func.count().filter(has_geo, building),
        func.count().filter(raw_point, building, ~public_geo_projection_condition()),
    ).select_from(ProcessedLot).where(*population)).one()
