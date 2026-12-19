from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from bankrotai.connectors.etp_sources.interval_timing import application_window
from bankrotai.db import GeoQueryCache
from bankrotai.services.geo_backfill import GeoWorkItem, _cached_result
from bankrotai.services.geo_cache_contract import CACHE_CONTRACT
from bankrotai.services.nspd_reuse import reuse_nspd
from bankrotai.services.source_verification_metadata import preserve_verification_metadata
from bankrotai.services.linked_timing import target
from test_gis_batch_persistence import sessions


def schedule(rows):
    header = ["Дата начала интервала", "Дата начала приёма заявок на интервале",
              "Дата окончания приема заявок на интервале", "Дата окончания интервала"]
    html = "Информация о лоте №2<table>" + "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in [header, *rows])
    return BeautifulSoup(html + "</table>", "html.parser")


def test_only_application_columns_count():
    soup = schedule([["01.12.2026 10:00", "01.12.2026 10:15", "02.12.2026 09:00", "02.12.2026 10:00"],
                     ["02.12.2026 10:00", "02.12.2026 10:15", "03.12.2026 09:00", "03.12.2026 10:00"]])
    assert application_window(soup, "public-offers") == (datetime(2026, 12, 1, 10, 15), datetime(2026, 12, 3, 9))
    soup.append("Информация о лоте №3")
    assert application_window(soup, "public-offers") == (None, None)


@pytest.mark.parametrize("end", ["01.12.2026 09:00", "31.02.2027 10:00", "", "завершено"])
def test_do_not_guess_invalid_end(end):
    assert application_window(schedule([["", "01.12.2026 10:15", end, ""]]), "public-offers") == (None, None)


def test_timing_evidence_survives_matching_refresh_only():
    url = "https://torgi.cdtrf.ru/trades/1234"
    ident = "torgi-russia:133"
    old = {"linked_timing_v1": {"external_id": ident, "url": url, "checked": "original"}}
    fresh = dict(detail_external_id=ident, detail_identity_verified=True, etp_url=url, detail_enrichment_version=7)
    assert preserve_verification_metadata(fresh, old)["linked_timing_v1"]["checked"] == "original"
    for mismatch in (dict(etp_url=url + "0"), dict(date_conflicts=["auction_at"]), dict(detail_external_id="other")):
        assert "linked_timing_v1" not in preserve_verification_metadata({**fresh, **mismatch}, old)
    row = SimpleNamespace(raw_data={"detail_enrichment_version": 4, "verified_timing_links": fresh},
                          external_id=ident, source_system="torgi-russia.ru")
    assert target(row) == ("cdtrf.ru", "1234", url)
    assert row.raw_data["detail_enrichment_version"] == 4


def test_reuse_strict_number_and_preserve_time(monkeypatch):
    factory = sessions()
    number = "76:23:010101:1"
    now = datetime.now(timezone.utc)
    item = GeoWorkItem(1, number, [number], "Ярославль", None, None, "Ярославская область", "76")
    value = dict(query=number, cadastral_number=number, source="nspd", confidence="high", lat=57.62, lon=39.89,
                 cache_contract=CACHE_CONTRACT, observed_at=(now - timedelta(days=2)).isoformat())
    with factory() as db:
        with pytest.raises(ValueError, match="unverified_legacy_nspd_point"):
            _cached_result(value)
        value.update(has_boundary=True, geometry_json={
            "type": "Polygon", "coordinates": [[[39.88, 57.61], [39.9, 57.61], [39.89, 57.63], [39.88, 57.61]]],
        })
        db.add(GeoQueryCache(cache_key="other", result_json=value, provider="nspd",
                             expires_at=now + timedelta(days=28)))
        db.commit()
        output = {}
        monkeypatch.setattr("bankrotai.services.nspd_reuse.validate_geocoding_result", lambda *a, **k: (False, "address"))
        assert reuse_nspd(db, {"new": [item]}, output, now, _cached_result) == 0
        monkeypatch.setattr("bankrotai.services.nspd_reuse.validate_geocoding_result", lambda *a, **k: (True, "ok"))
        assert reuse_nspd(db, {"new": [item]}, output, now, _cached_result) == 1
        assert output["new"].cache_observed_at == now - timedelta(days=2)
        assert output["new"].cache_origin_key == "other"
        assert reuse_nspd(db, {"new": [item]}, output, now, _cached_result) == 0
        other = GeoWorkItem(2, number, [number, "76:23:010101:2"], None, None, None, None, "76")
        assert reuse_nspd(db, {"another": [other]}, {}, now, _cached_result) == 0
        db.add(GeoQueryCache(cache_key="conflict", result_json={**value, "lat": 57.65},
                             provider="nspd", expires_at=now + timedelta(days=28)))
        db.commit()
        assert reuse_nspd(db, {"third": [item]}, {}, now, _cached_result) == 0


def test_notice_is_not_classified_by_code_alone():
    from bankrotai.services.source_auction_facts import auction_timing_kind
    form = {"code": "IPS", "name": "Сообщение о предоставлении (реализации)"}
    row = SimpleNamespace(source_system="torgi.gov.ru", auction_type=None, raw_data={"raw": {"biddForm": form}})
    assert auction_timing_kind(row) == "notice"
    form["name"] = "Иное"
    assert auction_timing_kind(row) == "unknown"
    row.raw_data["gis_exact_timing_v1"] = {
        "source_system": "torgi.gov.ru", "external_id": None, "kind": "notice",
        "fields": {}, "conflicts": [],
    }
    assert auction_timing_kind(row) == "unknown"
