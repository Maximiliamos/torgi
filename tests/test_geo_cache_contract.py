from dataclasses import replace
from datetime import datetime, timedelta, timezone

from bankrotai.geo import CadastralObjectResult
from bankrotai.services.geo_backfill import GeoWorkItem, _cache_payload, _work_key
from bankrotai.services.geo_cache_contract import cache_observed_at


def test_cache_key_matches_exact_inputs_not_sort_or_abbreviated_evidence(monkeypatch):
    item = GeoWorkItem(1, None, ["76:23:010101:77", "76:23:010101:78"],
                       "Ярославль", "Комплекс", "здание 15", "Ярославская область", "76",
                       "test", "id1")
    key = _work_key(item)
    assert key != _work_key(replace(item, cadastral_numbers=list(reversed(item.cadastral_numbers))))
    assert key != _work_key(replace(item, description="здание 16"))
    assert key == _work_key(replace(item, lot_id=99, external_id="id99"))
    monkeypatch.setenv("GEO_PHOTON_INDEX_EPOCH", "new-index")
    assert key != _work_key(item)


def test_cached_observation_uses_explicit_original_time_not_expiry():
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    stamp = now - timedelta(days=3)
    expires = now + timedelta(days=5)
    data = _cache_payload(CadastralObjectResult(query="verified"), observed_at=stamp)
    assert cache_observed_at(data, now=now, expires_at=expires) == stamp
    assert cache_observed_at(data, now=now, expires_at=stamp) is None
    assert cache_observed_at({**data, "observed_at": (now + timedelta(seconds=1)).isoformat()},
                             now=now, expires_at=expires) is None
    assert cache_observed_at({"query": "legacy"}, now=now, expires_at=expires) is None
