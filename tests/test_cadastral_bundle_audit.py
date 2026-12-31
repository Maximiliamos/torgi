"""Synthetic saved NSPD receipts only; no provider request or production data."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from bankrotai.services.cadastral_bundle_audit import audit_bundle, extract_mentions


NOW = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
A = "76:23:010101:1001"
B = "76:23:010101:1002"
C = "76:23:010101:1003"
D = "76:23:010101:1004"
ADDR1 = "Ярославская область, г. Ярославль, ул. Тестовая, д. 5"
ADDR2 = "Ярославская область, г. Ярославль, ул. Вторая, д. 7"
POLYGON = {"type": "Polygon", "coordinates": [[[39.8, 57.6], [39.81, 57.6], [39.81, 57.61], [39.8, 57.61], [39.8, 57.6]]]}
POLYGON2 = {"type": "Polygon", "coordinates": [[[39.9, 57.6], [39.91, 57.6], [39.91, 57.61], [39.9, 57.61], [39.9, 57.6]]]}


def receipt(number, kind, address, geometry=POLYGON, *, checked=NOW, approximate=False, duplicate=False, area=42.8):
    feature = {"type": "Feature", "properties": {"categoryName": kind,
        "options": {"cad_num": number, "readable_address": address, "area": area}},
        "geometry": geometry}
    if approximate:
        feature["properties"]["options"]["geocoderObject"] = True
    body = json.dumps({"features": [feature, feature] if duplicate else [feature]}).encode()
    return {"provider": "nspd", "http_status": 200, "checked_at_utc": checked.isoformat(),
            "cadastral_number": number, "response_sha256": hashlib.sha256(body).hexdigest(),
            "response_base64": base64.b64encode(body).decode()}


def clause(kind, number, address, area="42,8"):
    return f"{kind}, кадастровый номер {number}, адрес объекта: {address}, площадь {area} кв. м"


def audit(description, receipts, *, region="76", links=None):
    return audit_bundle(source="example", external_id="synthetic-1", description=description,
                        region_code=region, receipts=receipts, now=NOW, building_links=links)


def test_whole_premise_and_land_share_are_not_one_point():
    text = clause("Нежилое помещение", A, ADDR1) + "; " + clause("1/2 доля земельного участка", B, ADDR1)
    result = audit(text, {A: receipt(A, "Помещение", ADDR1), B: receipt(B, "Земельный участок", ADDR1)})
    by_number = {row["cadastral_number"]: row for row in result["candidates"]}
    assert by_number[A]["kind"] == "premise"
    assert by_number[A]["address"] == ADDR1
    assert by_number[A]["area_m2"] == 42.8
    assert by_number[A]["status"] == "usable" and by_number[A]["precision"] == "OBJECT"
    assert by_number[B]["role"] == "share" and by_number[B]["share"] == "1/2"
    assert by_number[B]["point"] is None
    assert result["publication_count"] == 1 and result["object_candidates"] == 2
    assert result["selected_point"] is None


def test_plot_and_building_keep_individual_geometry():
    text = clause("Земельный участок", A, ADDR1, "1000") + "; " + clause("Здание", B, ADDR1)
    result = audit(text, {A: receipt(A, "Земельный участок", ADDR1, area=1000), B: receipt(B, "Здание", ADDR1, POLYGON2)})
    assert result["status_counts"] == {"usable": 2}
    assert [c["kind"] for c in result["candidates"]] == ["land", "building"]
    assert result["candidates"][0]["point"] != result["candidates"][1]["point"]
    assert result["selected_point"] is None


def test_package_with_distinct_addresses_keeps_distinct_candidates():
    text = clause("Здание", A, ADDR1) + "\n" + clause("Здание", B, ADDR2)
    result = audit(text, {A: receipt(A, "Здание", ADDR1), B: receipt(B, "Здание", ADDR2, POLYGON2)})
    assert [c["address"] for c in result["candidates"]] == [ADDR1, ADDR2]
    assert result["object_candidates"] == 2
    assert result["status_counts"] == {"usable": 2}


def test_two_premises_same_building_are_distinct_and_only_building_precision():
    text = clause("Помещение", A, ADDR1) + "; " + clause("Помещение", B, ADDR1)
    receipts = {A: receipt(A, "Помещение", ADDR1, None), B: receipt(B, "Помещение", ADDR1, None),
                C: receipt(C, "Здание", ADDR1)}
    without = audit(text, receipts)
    assert without["status_counts"] == {"evidence_missing": 2}
    links = {number: {"building": C, "fragment": f"Помещение кадастровый номер {number} расположено в здании кадастровый номер {C}"}
             for number in (A, B)}
    result = audit(text, receipts, links=links)
    assert [c["cadastral_number"] for c in result["candidates"]] == [A, B]
    assert all(c["precision"] == "BUILDING" and c["geometry_cadastral_number"] == C
               for c in result["candidates"])
    assert result["candidates"][0]["point"] == result["candidates"][1]["point"]
    assert result["object_candidates"] == 2 and result["selected_point"] is None


def test_region_conflict_does_not_select_an_object():
    result = audit(clause("Здание", A, ADDR1), {A: receipt(A, "Здание", ADDR1)}, region="69")
    candidate = result["candidates"][0]
    assert candidate["status"] == "ambiguous" and candidate["reason"] == "cadastral_region_conflict"
    assert candidate["point"] is None


def test_neighbor_encumbrance_quarter_and_ambiguous_clause():
    text = (
        clause("Здание", A, ADDR1) + f"; соседний земельный участок {B}; обременение {C}; кадастровый квартал 76:23:010101; "
        f"Помещение {D} и земельный участок 76:23:010101:1005"
    )
    result = audit(text, {})
    by_number = {c["cadastral_number"]: c for c in result["candidates"]}
    assert by_number[B]["role"] == "neighbor" and by_number[B]["status"] == "excluded"
    assert by_number[C]["role"] == "encumbrance"
    assert by_number["76:23:010101"]["role"] == "quarter"
    assert by_number[D]["reason"] == "multiple_numbers_in_clause"
    assert all(c["point"] is None for c in result["candidates"])


@pytest.mark.parametrize(("change", "status"), [
    ("stale", "stale"), ("digest", "ambiguous"), ("duplicate", "ambiguous"),
    ("approximate", "evidence_missing"), ("missing", "evidence_missing"),
])
def test_evidence_fail_closed(change, status):
    geometry = {"type": "Point", "coordinates": [39.8, 57.6]} if change == "approximate" else POLYGON
    proof = receipt(A, "Здание", ADDR1, geometry,
                    checked=NOW - timedelta(hours=25) if change == "stale" else NOW,
                    approximate=change == "approximate", duplicate=change == "duplicate")
    if change == "digest":
        proof["response_sha256"] = "0" * 64
    result = audit(clause("Здание", A, ADDR1), {} if change == "missing" else {A: proof})
    assert result["candidates"][0]["status"] == status
    assert result["candidates"][0]["point"] is None


def test_conflicting_mentions_and_wrong_building_link_are_ambiguous():
    result = audit(clause("Здание", A, ADDR1) + "; " + clause("Здание", A, ADDR2),
                   {A: receipt(A, "Здание", ADDR1)})
    assert result["candidates"][0]["reason"] == "conflicting_mentions"
    result = audit(clause("Помещение", A, ADDR1),
                   {A: receipt(A, "Помещение", ADDR1, None), C: receipt(C, "Здание", ADDR2)},
                   links={A: {"building": C, "fragment": f"Помещение {A} расположено в здании {C}"}})
    assert result["candidates"][0]["point"] is None


@pytest.mark.parametrize("source", ["tbankrot.ru", "fedresurs.ru", "tbankrot", "fedresurs"])
def test_excludes_paused_sources(source):
    with pytest.raises(ValueError):
        audit_bundle(source=source, external_id="example", description="", region_code=None, receipts={}, now=NOW)


def test_address_only_clauses_keep_separate_candidates():
    mentions = extract_mentions("Здание, адрес объекта: " + ADDR1 + "; Здание, адрес объекта: " + ADDR2)
    assert len(mentions) == 2 and all(m.cadastral_number is None for m in mentions)
    assert mentions[0].address != mentions[1].address

def test_trace_distinguishes_source_role_raw_only_and_legacy_without_exporting_text():
    from bankrotai.services.cadastral_bundle_audit import trace_processed_cadastres
    result = trace_processed_cadastres(processed_numbers=[A, B, C, D],
        source_description=clause("Здание", A, ADDR1),
        processed_description=clause("Здание", C, ADDR1),
        source_structured_fields={"native_cad_numbers": [B]})
    assert result["counts"] == {
        "source_role_clause_retained": 1, "source_structured_value_without_role": 1,
        "processed_description_only": 1, "legacy_source_evidence_missing": 1,
    }
    assert ADDR1 not in str(result) and all(number not in str(result) for number in (A, B, C, D))

def test_no_false_exclusion_when_legal_clause_follows_asset_number():
    text = clause("Здание", A, ADDR1) + ", обременения отсутствуют"
    result = audit(text, {A: receipt(A, "Здание", ADDR1)})
    # The observed address may be uncertain with legal tail but the asset role
    # remains an asset, rather than tagging the cadastral number as encumbrance.
    assert result["candidates"][0]["role"] == "asset"
