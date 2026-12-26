from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.db import AppSetting
from bankrotai.geo import CadastralObjectResult, resolve_lot_geo, validate_geocoding_result
from bankrotai.services import yandex_geocoder as y
from bankrotai.services.geo_resilience import GeoProviderUnavailable
from bankrotai.services.geo_save_guard import final_geo_result_allowed

ADDRESS = "г. Тверь, ул. Дарвина, д. 4, корп. 2, квартира № 75"
QUERY = "г. Тверь, ул. Дарвина, д. 4, корп. 2"


@pytest.fixture
def licensed(monkeypatch):
    for k, v in {
        "GEO_YANDEX_ENABLED": "true",
        "GEO_YANDEX_PERSISTENT_MAP_STORAGE_AUTHORIZED": "true",
        "GEO_YANDEX_STORAGE_AGREEMENT": "synthetic-test-agreement",
        "GEO_YANDEX_LICENSE_EXPIRES_AT": (datetime.now(timezone.utc)+timedelta(days=10)).isoformat(),
        "GEO_YANDEX_DAILY_LIMIT": "100",
        "YANDEX_GEOCODER_API_KEY": "test-not-a-real-key",
    }.items():
        monkeypatch.setenv(k, v)
    return y.policy()


def response(*, precision="exact", house="4к2", locality="Тверь", street="улица Дарвина",
             region="Тверская область", point="35.9 56.8", found=1, copies=1, kind="house"):
    """Synthetic API structure; coordinates are illustrative, not live API output."""
    geo = {"GeoObject": {"Point": {"pos":point}, "metaDataProperty": {"GeocoderMetaData": {
        "kind":kind,"precision":precision,
        "text":f"Россия, {region}, {locality}, {street}, {house}",
        "Address":{"country_code":"RU","Components":[
            {"kind":"country","name":"Россия"},{"kind":"province","name":region},
            {"kind":"locality","name":locality},{"kind":"street","name":street},
            {"kind":"house","name":house},
        ]},
    }}}}
    return {"response":{"GeoObjectCollection":{
        "metaDataProperty":{"GeocoderResponseMetaData":{"request":QUERY,"found":str(found)}},
        "featureMember":[geo for _ in range(copies)],
    }}}


def parse(payload):
    return y.parse_response(payload, query=QUERY, source_address=ADDRESS, region_name=None, region_code=None)


def test_absent_license_and_frontend_key_are_not_permission(monkeypatch):
    monkeypatch.delenv("YANDEX_GEOCODER_API_KEY", raising=False)
    monkeypatch.setenv("VITE_YANDEX_MAPS_API_KEY", "not-a-server-key")
    monkeypatch.setenv("GEO_YANDEX_ENABLED", "true")
    assert y.policy() is None
    with patch.object(y, "lookup") as lookup:
        y.try_yandex(address=ADDRESS, region_name=None, region_code=None, cadastral_number=None,
                     category="real_estate", accept=Mock(), attempts=[])
        lookup.assert_not_called()


def test_expired_or_invalid_policy_not_enabled(licensed, monkeypatch):
    assert licensed.daily_limit == 100
    monkeypatch.setenv("GEO_YANDEX_DAILY_LIMIT", "1001")
    assert y.policy() is None
    monkeypatch.setenv("GEO_YANDEX_DAILY_LIMIT", "100")
    monkeypatch.setenv("GEO_YANDEX_LICENSE_EXPIRES_AT", "2020-01-01T00:00:00Z")
    assert y.policy() is None


def test_actual_tver_input_and_synthetic_unique_house():
    assert y.prepare_query(ADDRESS,None,None,"real_estate") == (QUERY,"eligible")
    result, reason = parse(response())
    assert reason == "validated" and result.source == "yandex"
    assert (result.lat,result.lon) == (56.8,35.9)
    assert result.confidence == "medium" and not result.has_boundary
    assert validate_geocoding_result(result, cadastral_number=None, address=ADDRESS, region_name=None) == (True,"validated")


@pytest.mark.parametrize("changes",[
    {"precision":"number"},{"precision":"near"},{"kind":"street"},{"house":"4к1"},
    {"locality":"Торжок"},{"street":"улица Дарвина другая"},{"region":"Омская область"},
    {"point":"56.8 35.9"},{"point":"NaN 56.8"},{"found":2},{"found":2,"copies":2},
])
def test_inexact_or_ambiguous_never_returns_coordinates(changes):
    assert parse(response(**changes))[0] is None


def test_bad_structure_is_operational():
    with pytest.raises(GeoProviderUnavailable, match="provider_protocol"):
        parse({"error":"bad"})


@pytest.mark.parametrize("address,region,code,category,reason",[
    ("обл Волгоградская Волгоградская область, Новоаннинский район, х. Бочаровский, ул. Центральная, 13а",
     "Владимирская область","33","real_estate","source_region_mismatch"),
    ("Российская Федерация, Саратовская обл., Татищевский м.р-н, с.п. Октябрьское, с. Октябрьский Городок, ул. Уханова, в районе з/у 120/1",
     None,None,"land","building_category_required"),
    ("г. Тверь, ул. Дарвина",None,None,"real_estate","property_locator_missing"),
    ("г. Тверь, ул. Дарвина, д. 4 и дом 5",None,None,"real_estate","non_house_or_compound_address"),
    ("г. Тверь, ул. Дарвина, д. 4, с кадастровым номером 69:40:0000000:1",None,None,"real_estate","non_house_or_compound_address"),
])
def test_real_and_regression_bad_inputs_do_not_become_house_points(address,region,code,category,reason):
    assert y.prepare_query(address,region,code,category) == (None,reason)


def test_chain_last_fallback_only_for_address_building(licensed,monkeypatch):
    monkeypatch.delenv("GEO_BULK_NSPDMPS_FALLBACK",raising=False)
    result,_ = parse(response())
    with patch("bankrotai.geo.CADASTRAL_GEOCODER.search_by_address",return_value=None), patch.object(y,"lookup",return_value=(result,"validated")) as lookup:
        actual = resolve_lot_geo(address=ADDRESS,bulk=True,property_category="real_estate")
        assert actual.source == "yandex" and lookup.call_count == 1
        assert resolve_lot_geo(address=ADDRESS,bulk=True,property_category="land").source == "geocoding_chain"
        assert lookup.call_count == 1
        assert resolve_lot_geo(address=ADDRESS,bulk=True,property_category="real_estate",
                               cadastral_numbers=["69:40:0000000:1","69:40:0000000:2"]).source == "geocoding_chain"
        assert lookup.call_count == 1


def test_existing_provider_wins(licensed):
    prior=CadastralObjectResult(query=QUERY, address="Россия, Тверская область, Тверь, улица Дарвина, 4к2",
                               lat=56.8,lon=35.9,source="photon",confidence="medium")
    with patch("bankrotai.geo.CADASTRAL_GEOCODER.search_by_address",return_value=prior), patch.object(y,"lookup") as lookup:
        assert resolve_lot_geo(address=ADDRESS,bulk=True,property_category="real_estate").source == "photon"
        lookup.assert_not_called()


def test_save_requires_active_license_current_address_and_empty_projection(licensed,monkeypatch):
    result,_=parse(response())
    lot=SimpleNamespace(category="real_estate",address=ADDRESS,region_name=None,region_code=None,
                        cadastral_number=None,cadastral_numbers=[],current_geo_lat=None,current_geo_lon=None)
    assert final_geo_result_allowed(lot,result)
    lot.current_geo_lat=56.7
    assert not final_geo_result_allowed(lot,result)
    lot.current_geo_lat=None
    lot.address=ADDRESS.replace("корп. 2","корп. 1")
    assert not final_geo_result_allowed(lot,result)
    lot.address=ADDRESS
    monkeypatch.setenv("GEO_YANDEX_PERSISTENT_MAP_STORAGE_AUTHORIZED","false")
    assert not final_geo_result_allowed(lot,result)


def test_durable_budget_counts_attempts_and_owner_and_never_resets(monkeypatch):
    engine=create_engine("sqlite://")
    AppSetting.__table__.create(engine)
    with Session(engine) as session:
        session.add(AppSetting(key=y.LEDGER_KEY,value=y.INITIAL_LEDGER))
        session.commit()
    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session
            session.commit()
    monkeypatch.setattr(y,"session_scope",scope)
    timeline=[10000.0]
    monkeypatch.setattr(y.time,"time",lambda:timeline[0])
    y._update_budget("token",reserve=True,daily_limit=1)
    with pytest.raises(y.BudgetWait):
        y._update_budget("other",reserve=True,daily_limit=1)
    with pytest.raises(y.BudgetWait):
        y._update_budget("other",reserve=False)
    y._update_budget("token",reserve=False,cooldown=86400)
    timeline[0]+=90
    with pytest.raises(y.BudgetWait):
        y._update_budget("other",reserve=True,daily_limit=5)
    timeline[0]+=86400
    y._update_budget("other",reserve=True,daily_limit=1)
    with Session(engine) as session:
        state=json.loads(session.scalar(select(AppSetting.value).where(AppSetting.key==y.LEDGER_KEY)))
    assert state["attempts"] == [timeline[0]] and state["owner"] == "other"


def test_rejected_http_rate_limit_records_durable_cooldown_without_exposing_key(licensed):
    response=Mock(status_code=429,headers={"Retry-After":"120"})
    response.__enter__=Mock(return_value=response)
    response.__exit__=Mock(return_value=False)
    with patch.object(y,"require_provider"),patch.object(y,"record_provider_failure"),patch.object(y,"_update_budget") as budget,patch.object(y.requests,"get",return_value=response) as get:
        with pytest.raises(GeoProviderUnavailable,match="rate_limited") as error:
            y.lookup(QUERY,source_address=ADDRESS,region_name=None,region_code=None,active_policy=licensed)
        assert "test-not-a-real-key" not in str(error.value)
        assert get.call_count == 1 and get.call_args.kwargs["allow_redirects"] is False
        assert budget.call_args.kwargs["cooldown"] >= 86400


def test_disabled_canary_never_opens_database(monkeypatch):
    from bankrotai.services import yandex_geo_canary as canary
    monkeypatch.delenv("YANDEX_GEOCODER_API_KEY",raising=False)
    with patch.object(canary,"SessionLocal") as db:
        assert canary.probe_lots([1233005])["calls"] == 0
        db.assert_not_called()


def test_hidden_cad_in_description_does_not_trigger_yandex(licensed,monkeypatch):
    monkeypatch.delenv("GEO_BULK_NSPDMPS_FALLBACK",raising=False)
    with patch("bankrotai.geo.CADASTRAL_GEOCODER.search_by_address",return_value=None), patch.object(y,"lookup") as lookup:
        result=resolve_lot_geo(address=ADDRESS,description="Объект 69:40:0000000:1",bulk=True,property_category="real_estate")
        assert result.source == "geocoding_chain"
        lookup.assert_not_called()


def test_cache_work_identity_includes_category_only_when_licensed(licensed):
    from dataclasses import replace
    from bankrotai.services.geo_backfill import GeoWorkItem, _work_key
    item=GeoWorkItem(1,None,None,ADDRESS,None,None,None,None,category="real_estate")
    assert _work_key(item) != _work_key(replace(item,category="land"))


def test_successful_transport_uses_official_endpoint_and_exact_query(licensed):
    data=json.dumps(response(),ensure_ascii=False).encode()
    reply=Mock(status_code=200,headers={})
    reply.__enter__=Mock(return_value=reply)
    reply.__exit__=Mock(return_value=False)
    reply.iter_content.return_value=[data]
    with patch.object(y,"require_provider"),patch.object(y,"record_provider_success") as success,patch.object(y,"_update_budget") as budget,patch.object(y.requests,"get",return_value=reply) as get:
        result,reason=y.lookup(QUERY,source_address=ADDRESS,region_name=None,region_code=None,active_policy=licensed)
    assert reason=="validated" and result.source=="yandex"
    assert get.call_args.args==(y.URL,)
    assert get.call_args.kwargs["params"]["geocode"]==QUERY
    assert get.call_args.kwargs["params"]["apikey"]=="test-not-a-real-key"
    assert get.call_args.kwargs["allow_redirects"] is False
    assert budget.call_count==2 and success.call_count==1
    assert "test-not-a-real-key" not in repr(result)


def test_yandex_persists_after_reopen(licensed, tmp_path):
    from bankrotai.db import Base, ProcessedLot, LotGeoSnapshot
    from bankrotai.geo import apply_lot_geo_result
    from bankrotai.services.map_view import build_map_lot_detail

    candidate, _ = parse(response())
    engine = create_engine("sqlite:///" + str(tmp_path / "synthetic.db"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        lot = ProcessedLot(external_id="synthetic", source="test", source_system="test",
                           category="real_estate", address=ADDRESS, title="Building",
                           description="", auction_status="active")
        session.add(lot)
        session.flush()
        assert apply_lot_geo_result(session, lot, candidate)
        session.commit()
    engine.dispose()
    with Session(engine) as session:
        stored = session.scalar(select(ProcessedLot))
        snapshot = session.scalar(select(LotGeoSnapshot))
        detail = build_map_lot_detail(session, stored.id)
        assert stored.current_geo_source == snapshot.geo_source == "yandex"
        assert (detail["lat"], detail["lon"]) == (56.8, 35.9)
    engine.dispose()
