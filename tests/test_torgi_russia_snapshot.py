import importlib.util
import json
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "verify_torgi_russia_snapshot", Path(__file__).resolve().parents[1] / "scripts/verify_torgi_russia_snapshot.py",
)
assert spec is not None and spec.loader is not None
snapshot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshot)


def saved_page(*, lot_id=321, status="Торги завершены", link_host="torgi.gov.ru", more_links=()):
    data = {"lot": {
        "id": lot_id, "title": "Квартира", "status": status,
        "stages": {
            "begin_bid_time": "2026-10-06 12:00:00", "end_bid_time": "2026-10-19 23:59:00",
            "begin_offer_time": "2026-10-21 10:00:00",
        },
        "source_links": [
            {"link": f"https://{link_host}/new/public/lots/lot/21000004310000003314_18/(lotInfo:info)?fromRec=false"},
            *({"link": link} for link in more_links),
        ],
    }}
    return ("<script>self.__next_f.push(" + json.dumps([1, "1:" + json.dumps(data)]) + ")</script>").encode()


def test_saved_snapshot_reports_exact_data_but_not_current_access_or_freshness():
    data = saved_page()
    result = snapshot.inspect_snapshot(data, "torgi-russia:321")
    assert result["external_id"] == "torgi-russia:321"
    assert result["status_as_saved"] == "closed"
    assert result["primary_gis_id"] == "21000004310000003314_18"
    assert result["clocks_as_saved"]["application_start_at"] == "2026-10-06T12:00:00"
    assert result["freshness_verified"] is False
    assert result["source_requests"] == result["database_writes"] == 0
    assert len(result["sha256"]) == 64


@pytest.mark.parametrize("data", [saved_page(lot_id=322), b"<html><h1>403 Forbidden</h1></html>",
                                 b"<main><h1>Lot 321</h1><p>closed</p></main>"])
def test_wrong_identity_or_block_page_cannot_create_snapshot_observation(data):
    with pytest.raises((ValueError, RuntimeError)):
        snapshot.inspect_snapshot(data, "321")


def test_offsite_link_is_not_exposed_as_primary_gis_evidence():
    assert snapshot.inspect_snapshot(saved_page(link_host="torgi.gov.ru.example"), "321")["primary_gis_id"] is None



def test_multiple_distinct_exact_official_links_are_not_resolved_by_order():
    url = "https://torgi.gov.ru/new/public/lots/lot/21000004310000003314_19"
    result = snapshot.inspect_snapshot(saved_page(more_links=[url]), "321")
    assert result["primary_gis_id"] is result["primary_gis_url"] is None
    assert result["status_as_saved"] == "closed"


def test_two_url_variants_of_one_official_publication_still_bind():
    url = "https://torgi.gov.ru/new/public/lots/lot/21000004310000003314_18"
    assert snapshot.inspect_snapshot(saved_page(more_links=[url]), "321")["primary_gis_id"] == "21000004310000003314_18"
