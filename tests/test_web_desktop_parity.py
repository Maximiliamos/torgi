from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from bankrotai import api
from bankrotai.auth import upsert_user
from bankrotai.db import Base, CanonicalLot, LotGeoSnapshot, ProcessedLot, SourceLot
from bankrotai.scrapers import TorgiGovClientError


def _authenticated_client(monkeypatch) -> tuple[TestClient, int]:
    engine = create_engine(
        "sqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    with scope() as session:
        upsert_user(session, "reader", "a sufficiently secure password", role="reader")
        lot = ProcessedLot(
            external_id="parity-lot",
            source="test",
            source_system="test",
            title="Лот для веб-инструментов",
            description="",
            category="land",
            region_slug="76",
            region_code="76",
            address="Ярославская область, г. Ярославль, ул. Свободы, д. 1",
            cadastral_number="76:23:010101:10",
            start_price=Decimal("900000"),
            current_price=Decimal("1000000"),
            auction_status="active",
            current_geo_lat=57.6261,
            current_geo_lon=39.8845,
            current_geo_source="test",
            current_geo_confidence="high",
        )
        session.add(lot)
        session.flush()
        canonical = CanonicalLot(
            canonical_key="parity-lot",
            legacy_processed_lot_id=lot.id,
            title=lot.title,
            category=lot.category,
        )
        session.add(canonical)
        session.flush()
        session.add(SourceLot(
            canonical_lot_id=canonical.id,
            processed_lot_id=lot.id,
            source_system="test",
            external_id=lot.external_id,
            source_url="https://example.test/lot/parity-lot",
            platform_name="Тестовая ЭТП",
            procedure_number="PROC-76-1",
            raw_data={"photos": [{"url": "https://example.test/photo.jpg"}]},
        ))
        session.add(LotGeoSnapshot(
            lot_id=lot.id,
            geo_source="test",
            geo_method="fixture",
            geo_confidence="high",
            centroid_lat=57.6261,
            centroid_lon=39.8845,
        ))
        lot_id = lot.id

    monkeypatch.setattr(api, "session_scope", scope)
    monkeypatch.setattr(api, "read_session_scope", scope)
    monkeypatch.setattr(api.settings, "app_env", "production")
    monkeypatch.setattr(api.settings, "api_read_only", True)
    monkeypatch.setattr(api.settings, "public_api_key", "service-key-that-is-long-enough")
    monkeypatch.setattr(api.settings, "auth_session_secret", "session-secret-" * 4)
    monkeypatch.setattr(
        api.settings,
        "database_url",
        "postgresql+psycopg://bankrotai:password@ep-example-pooler.eu.neon.tech/db"
        "?sslmode=require&channel_binding=require",
    )
    monkeypatch.setattr(api, "_consume_rate_limit", lambda _client_id: True)
    client = TestClient(api.app, base_url="https://testserver", headers={"X-API-Key": api.settings.public_api_key})
    login = client.post(
        "/api/auth/login",
        json={"username": "reader", "password": "a sufficiently secure password"},
    )
    assert login.status_code == 200
    return client, lot_id


def test_cold_bounded_map_defers_full_statistics(monkeypatch) -> None:
    client, _ = _authenticated_client(monkeypatch)
    api._map_response_cache.clear()
    api._map_statistics_cache.clear()

    def unexpected_statistics(*_args, **_kwargs):
        raise AssertionError("bounded viewport must not run cold global statistics")

    monkeypatch.setattr(api, "build_map_lot_statistics", unexpected_statistics)
    response = client.get(
        "/api/map/lots",
        params={"west": 20, "south": 45, "east": 60, "north": 70, "limit": 250},
    )

    assert response.status_code == 200
    assert response.json()["statistics_exact"] is False
    assert response.json()["returned"] == 1


def test_large_legacy_map_response_is_compressed_for_the_relay(monkeypatch) -> None:
    client, _ = _authenticated_client(monkeypatch)
    api._map_response_cache.clear()

    response = client.get(
        "/api/map/lots",
        params={"west": 20, "south": 45, "east": 60, "north": 70, "limit": 250},
        headers={"Accept-Encoding": "gzip"},
    )

    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert "Accept-Encoding" in response.headers["vary"]


def test_read_only_production_allows_curated_desktop_parity_tools(monkeypatch) -> None:
    client, lot_id = _authenticated_client(monkeypatch)

    map_response = client.get("/api/map/lots")
    assert map_response.status_code == 200
    map_payload = map_response.json()
    assert map_payload["total"] == 1
    assert map_payload["mapped_total"] == 1


    assert map_payload["without_coordinates"] == 0
    assert map_payload["updated_at"]
    assert map_payload["timings"]["server_ms"] >= 0
    assert map_response.headers["etag"]
    cached = client.get(
        "/api/map/lots",
        headers={"If-None-Match": map_response.headers["etag"]},
    )
    assert cached.status_code == 304
    assert cached.headers["x-map-cache"] == "HIT"
    outside = client.get(
        "/api/map/lots",
        params={"west": 30, "south": 50, "east": 31, "north": 51},
    )
    assert outside.status_code == 200
    assert outside.json()["items"] == []
    assert outside.json()["total"] == 1
    map_item = map_payload["items"][0]
    assert map_item["id"] == lot_id
    assert set(map_item) == {
        "id", "title", "address", "current_price", "start_price", "region_code", "status", "is_archived",
        "review_status", "lat", "lon",
    }
    filtered = client.get("/api/map/lots", params={"region_code": "76", "max_start_price": 1_000_000})
    assert [item["id"] for item in filtered.json()["items"]] == [lot_id]
    assert client.get(
        "/api/map/lots", params={"region_code": "77", "max_start_price": 1_000_000}
    ).json()["items"] == []
    detail_response = client.get(f"/api/map/lots/{lot_id}")
    assert detail_response.status_code == 200
    map_detail = detail_response.json()
    assert map_detail["source_name"] == "Тестовая ЭТП"
    assert map_detail["procedure_number"] == "PROC-76-1"
    assert map_detail["image_urls"] == ["https://example.test/photo.jpg"]
    assert map_detail["sources"] == [{
        "processed_lot_id": lot_id,
        "source_system": "test",
        "external_id": "parity-lot",
        "title": "Лот для веб-инструментов",
        "price": 1_000_000.0,
        "url": "https://example.test/lot/parity-lot",
        "is_primary": True,
    }]

    assert client.get("/api/quality").status_code == 200
    assert client.get("/api/sources").status_code == 200
    regions = client.get("/api/regions")
    assert regions.status_code == 200
    assert {"code": "76", "name": "Ярославская область"} in regions.json()
    assert client.get("/api/capabilities").json() == {
        "curated_mode": True,
        "region_sync": False,
        "bulk_torgi_sync": False,
        "background_jobs": False,
    }
    assert client.post(f"/api/lots/{lot_id}/watchlist").json()["watchlisted"] is True
    assert client.get("/api/watchlist").json()["total"] == 1
    assert client.post(f"/api/lots/{lot_id}/notes", json={"content": "Проверить документы"}).status_code == 201
    assert client.get(f"/api/lots/{lot_id}/notes").json()[0]["content"] == "Проверить документы"

    participation = client.put(
        f"/api/lots/{lot_id}/participation",
        json={"etp_accredited": True, "notes": "ЭЦП проверяется"},
    )
    assert participation.status_code == 200
    assert client.get(f"/api/lots/{lot_id}/participation").json()["etp_accredited"] is True

    calculation = client.post(
        f"/api/lots/{lot_id}/max-bid",
        json={
            "scenario_name": "Основной",
            "conservative_sale_price": 2_000_000,
            "repair_cost": 100_000,
            "holding_months": 6,
        },
    )
    assert calculation.status_code == 200
    assert calculation.json()["saved_scenario_id"] is not None
    assert client.get(f"/api/lots/{lot_id}/max-bid-scenarios").json()[0]["name"] == "Основной"

    imported = client.post(
        "/api/search/import",
        json={
            "external_id": "online-2",
            "source": "tbankrot",
            "source_system": "tbankrot.ru",
            "title": "Импортированный результат поиска",
            "description": "",
            "category": "land",
            "region_slug": "76",
            "current_price": 750_000,
            "auction_status": "active",
        },
    )
    assert imported.status_code == 201
    assert client.get("/api/lots").json()["total"] == 2

    # Queue-backed bulk mutations stay outside the curated web surface.
    assert client.post("/api/regions/yaroslavl/sync").status_code == 404


def test_gis_outage_returns_an_explicit_controlled_empty_state(monkeypatch) -> None:
    client, _ = _authenticated_client(monkeypatch)

    def unavailable(*_args, **_kwargs):
        raise TorgiGovClientError("upstream connect timeout")

    monkeypatch.setattr(api.TorgiGovClient, "search_lots", unavailable)
    response = client.get("/api/search/torgi-gov", params={"region": "Ярославская область"})

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["meta"]["source_available"] is False
    assert response.json()["meta"]["warnings"]


def test_fedresurs_public_search_passes_region_and_nested_cursor(monkeypatch) -> None:
    from bankrotai.services import fedresurs_property_search as search_service
    client, _ = _authenticated_client(monkeypatch)
    captured = {}
    def snapshot(**kwargs):
        captured.update(kwargs)
        return [], {"search_state": "running", "scanned_biddings": 5, "has_more": False}
    monkeypatch.setattr(search_service, "property_search_snapshot", snapshot)
    response = client.get("/api/search/fedresurs", params={"region": "Республика Ингушетия"})
    assert response.status_code == 200
    assert captured["region"] == "Республика Ингушетия"
    assert response.json()["meta"]["search_state"] == "running"
    continued = client.get("/api/search/fedresurs", params={"page": 101, "cursor": "opaque"})
    assert continued.status_code == 200
    assert captured["cursor"] == "opaque"
    assert client.get("/api/search/tbankrot", params={"page": 101}).status_code == 422
    assert client.get("/api/search/fedresurs", params={"price_min": "inf"}).status_code == 422


def test_fedresurs_web_search_respects_persisted_provider_refusal(monkeypatch) -> None:
    from bankrotai.db import SourceHealthState
    from bankrotai.services import fedresurs_property_search as search_service
    client, _ = _authenticated_client(monkeypatch)
    with api.session_scope() as session:
        session.add(SourceHealthState(source_system="fedresurs.ru",
            metadata_json={"fedresurs_access_refused_at":"2026-12-05T06:04:43+00:00"}))
    monkeypatch.delenv("FEDRESURS_AUTOMATIC_ACCESS_APPROVED_AT",raising=False)
    def forbidden(**kwargs):
        raise AssertionError("Provider must not be contacted while access is held")
    monkeypatch.setattr(search_service,"property_search_snapshot",forbidden)
    response=client.get("/api/search/fedresurs",params={"region":"Республика Ингушетия"})
    assert response.status_code==200
    assert response.json()["meta"]["search_state"]=="failed"
    assert response.json()["meta"]["total"] is None
    assert "provider refused" in response.json()["meta"]["warnings"][0]
    # The local catalogue remains usable; a held external source is not an app outage.
    assert client.get("/api/lots").status_code==200




def test_fedresurs_import_refreshes_source_data_instead_of_trusting_browser_fields(monkeypatch) -> None:
    from types import SimpleNamespace
    from bankrotai.connectors.registry.fedresurs_public import FedresursBiddingsConnector
    from bankrotai.domain import NormalizedLot

    client, _ = _authenticated_client(monkeypatch)
    captured = {}
    guid = "0bfb1414-f35a-4333-90b1-4cc43f356eee"
    authoritative = NormalizedLot(
        external_id=f"{guid}:1", source="fedresurs", source_system="fedresurs.ru",
        title="Объект из Федресурса", description="Проверено у источника", category="land",
        region_slug=None, region_name=None, address=None, cadastral_number="34:35:030120:21499",
        vin=None, area=27.2, start_price=858600, current_price=858600, auction_status="scheduled",
        lot_url=f"https://fedresurs.ru/biddings/{guid}", source_url=None,
        detail_level="public_api_lot", raw_data={"lot_number": 1}, efresb_message_number="25715622",
    )
    monkeypatch.setattr(FedresursBiddingsConnector, "fetch_lot_sync", lambda _self, external_id: authoritative)

    def persist(_session, normalized):
        captured["normalized"] = normalized
        return SimpleNamespace(id=123, external_id=normalized.external_id, source_system=normalized.source_system)

    monkeypatch.setattr(api, "persist_lot", persist)
    response = client.post("/api/search/import", json={
        "external_id": f"{guid}:1", "source": "fedresurs", "source_system": "fedresurs.ru",
        "title": "Устаревшее название", "current_price": 1,
        "lot_url": "https://untrusted.example/not-used",
    })
    assert response.status_code == 201
    assert captured["normalized"] is authoritative
    assert captured["normalized"].efresb_message_number == "25715622"


def test_explicit_tbankrot_import_enriches_current_price_and_status(monkeypatch) -> None:
    client, _ = _authenticated_client(monkeypatch)
    monkeypatch.setattr(
        api.TBankrotClient,
        "fetch_detail_fields",
        lambda _self, url: {
            "start_price": 4_500_000,
            "current_price": 4_275_000,
            "minimum_price": 450_000,
            "auction_status": "active",
            "image_urls": ["https://tbankrot.ru/uploads/7991236/real.jpg"],
            "detail_url": url,
        },
    )

    response = client.post(
        "/api/search/import",
        json={
            "external_id": "tbankrot:7991236",
            "source": "tbankrot",
            "source_system": "tbankrot.ru",
            "title": "Здание",
            "description": "",
            "category": "land",
            "region_slug": "76",
            "current_price": 4_500_000,
            "auction_status": "unknown",
            "lot_url": "https://tbankrot.ru/item?id=7991236",
        },
    )

    assert response.status_code == 201
    detail = client.get(f"/api/lots/{response.json()['id']}").json()
    assert detail["current_price"] == 4_275_000
    assert detail["auction_status"] == "active"


def test_browser_gis_search_bounds_both_fallback_attempts(monkeypatch) -> None:
    client, _ = _authenticated_client(monkeypatch)
    captured: dict[str, object] = {}

    def capture_init(self, *, timeout, base_url):
        captured["timeout"] = timeout
        captured["base_url"] = base_url

    monkeypatch.setattr(api.TorgiGovClient, "__init__", capture_init)
    monkeypatch.setattr(api.TorgiGovClient, "search_lots", lambda *_args: ([], {"total": 0}))

    response = client.get("/api/search/torgi-gov", params={"region": "Ярославская область"})

    assert response.status_code == 200
    assert captured["timeout"] == (2.0, 3.0)
    assert captured["base_url"] == api.settings.torgi_gov_base_url


def test_cadastre_search_does_not_mix_in_persisted_auction_lots(monkeypatch) -> None:
    client, _lot_id = _authenticated_client(monkeypatch)
    monkeypatch.setattr(
        api._CADASTRAL_GEOCODER,
        "search_by_cadastral_number",
        lambda query: api.CadastralObjectResult(
            query=query,
            cadastral_number=query,
            object_type="Здание",
            address="Кадастровый источник, отдельный от торгов",
            lat=57.69072,
            lon=39.77901,
            source="nspd",
            confidence="high",
            info={"Кадастровый номер": query},
        ),
    )
    monkeypatch.setattr(
        api.PHOTON_GEOCODER,
        "suggest_addresses",
        lambda _query, limit=10: [
            {"label": "Ярославль, ул. Свободы, д. 1", "lat": 57.6261, "lon": 39.8845}
        ],
    )

    by_number = client.get("/api/cadastre/search", params={"query": "76:23:010101:10"})
    by_address = client.get("/api/cadastre/search", params={"query": "ул. Свободы, д. 1"})

    assert by_number.status_code == 200
    assert by_number.json()["kind"] == "object"
    assert by_number.json()["object"]["source"] == "nspd"
    assert "lot_id" not in by_number.json()["object"]["info"]
    assert by_address.status_code == 200
    assert by_address.json()["kind"] == "address_suggestions"
    assert by_address.json()["items"][0]["label"] == "Ярославль, ул. Свободы, д. 1"


def test_cache_first_public_source_does_not_call_unavailable_live_site(monkeypatch) -> None:
    client, _ = _authenticated_client(monkeypatch)
    monkeypatch.setattr(api.settings, "online_source_cache_first", True)
    cached_item = {"external_id": "cached-1", "title": "Реальный сохранённый лот"}
    monkeypatch.setattr(api, "_cached_public_source_lots", lambda *_args, **_kwargs: ([cached_item], 1))
    monkeypatch.setattr(
        api.TBankrotClient,
        "search_filtered_lots",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("live site must not be called")),
    )

    response = client.get("/api/search/tbankrot", params={"region": "Ярославская область"})

    assert response.status_code == 200
    assert response.json()["items"] == [cached_item]
    assert response.json()["meta"] == {
        "total": 1,
        "cached": True,
        "source_available": None,
        "warnings": [],
    }


def test_cached_source_region_falls_back_to_address_when_region_metadata_is_missing(monkeypatch) -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def scope():
        with Session(engine) as session:
            yield session

    with scope() as session:
        canonical = CanonicalLot(
            canonical_key="lot-online-yaroslavl",
            title="земельный участок в ярославле",
            category="land",
        )
        session.add(canonical)
        session.flush()
        session.add(
            SourceLot(
                canonical_lot_id=canonical.id,
                source_system="lot-online.ru",
                external_id="lot-online:yaroslavl",
                title="земельный участок",
                address="ярославская область, г. ярославль",
                region_name=None,
                raw_data={},
                source_url="https://catalog.lot-online.ru/lot/yaroslavl",
            )
        )
        session.commit()

    monkeypatch.setattr(api, "read_session_scope", scope)
    items, total = api._cached_public_source_lots(
        "lot-online.ru",
        search="",
        region="ярославская область",
        price_min=None,
        price_max=None,
        page=1,
        page_size=20,
    )

    assert total == 1
    assert [item["external_id"] for item in items] == ["lot-online:yaroslavl"]
