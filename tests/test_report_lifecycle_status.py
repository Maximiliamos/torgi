from types import SimpleNamespace

import pytest

from bankrotai.torgi_russia import TorgiRussiaClient
from bankrotai.torgi_russia_status import keep_verified_closure, public_auction_status
from test_torgi_russia import _new_site_lot, _nextjs_search_html


@pytest.mark.parametrize("value", [
    "Торги: приём заявок окончен",
    "Аукцион не завершён",
    "Подача заявок завершена",
    "Завершён очередной период публичного предложения",
    "Закрыт приём ценовых предложений",
    "Подведение итогов торгов",
    "inactive",
    "Приём заявок не начался",
    {"title": "Торги отменены", "code": "active"},
])
def test_ambiguous_or_stage_status_is_not_a_terminal_publication(value):
    assert public_auction_status(value) == "unknown"


@pytest.mark.parametrize("upstream, markup, expected", [
    (None, "<div class='lot-data__text'><span>Статус торгов:</span> Торги не состоялись</div>", "closed"),
    (None, "<section class='recommended'><div class='lot-data__text'><span>Статус торгов:</span> "
           "Торги не состоялись</div></section>", "unknown"),
    (None, "<div class='lot-data__text'><span>Статус:</span> Торги не состоялись</div>", "unknown"),
    ("Идёт приём заявок", "<div class='lot-data__text'><span>Статус торгов:</span> "
                          "Торги не состоялись</div>", "unknown"),
    ({"title": "Идёт приём заявок", "code": "closed"},
        "<div class='lot-data__text'><span>Статус торгов:</span> Торги не состоялись</div>", "unknown"),
])
def test_exact_torgi_russia_card_status_uses_only_consistent_scoped_evidence(upstream, markup, expected):
    item = _new_site_lot(lot_id=123)
    item["status"] = upstream
    detail = TorgiRussiaClient.parse_lot_page(
        _nextjs_search_html([item]) + markup,
        "https://xn----etbpba5admdlad.xn--p1ai/lot/123",
    )
    assert detail.detail_identity_verified
    assert detail.auction_status == expected


@pytest.mark.parametrize("incoming, expected", [
    ({}, "closed"),
    ({"detail_enrichment_status": "failed"}, "closed"),
    ({"detail_enrichment_status": "success", "detail_identity_verified": True,
      "detail_external_id": "torgi-russia:999", "detail_fetched_at": "2026-12-18T10:00:00+00:00",
      "auction_status": "active"}, "closed"),
    ({"detail_enrichment_status": "success", "detail_identity_verified": True,
      "detail_external_id": "torgi-russia:123", "detail_fetched_at": "2026-12-18T08:59:59+00:00",
      "auction_status": "active"}, "closed"),
    ({"detail_enrichment_status": "success", "detail_identity_verified": True,
      "detail_external_id": "torgi-russia:123", "detail_fetched_at": "2026-12-18T10:00:00+00:00",
      "auction_status": "active"}, "active"),
])
def test_shallow_or_stale_status_cannot_resurrect_verified_closure(incoming, expected):
    url = "https://xn----etbpba5admdlad.xn--p1ai/lot/123"
    previous = SimpleNamespace(source_system="torgi-russia.ru", external_id="torgi-russia:123",
        is_archived=True, archive_reason="source_status", source_status="closed", source_url=url)
    lot = SimpleNamespace(source_system=previous.source_system, external_id=previous.external_id,
        auction_status="active", raw_data=incoming)
    proof = {"evidence_kind": "parsed_exact_source_closure", "source_system": previous.source_system,
        "external_id": previous.external_id, "source_url": url, "value": "closed",
        "checked_at_utc": "2026-12-18T09:00:00+00:00"}
    keep_verified_closure(lot, previous, {"verified_source_fields": {"auction_status": proof}})
    assert lot.auction_status == expected


@pytest.mark.parametrize("status, expected", [
    ("Окончен", "closed"),
    ("Идёт приём заявок", "active"),
    ("Приём заявок окончен", "unknown"),
    ("", "unknown"),
])
def test_arbbitlot_status_is_not_taken_from_pause_or_other_lot(status, expected):
    from bankrotai.connectors.etp_sources.arbbitlot import parse_detail

    html = f"""
      <html><body><h1>Земельный участок</h1>
        Информация о публичном предложении №1234567
        <fieldset><legend>Информация о приостановке лота</legend>Торги приостановлены</fieldset>
        <fieldset><legend>Информация о лоте №1</legend>
          <table><tr><td class="tdTitle">Статус:</td><td class="tdContent">{status}</td></tr></table>
          Начальная цена, руб.: 500 000,00
        </fieldset>
        <fieldset><legend>Информация о лоте №2</legend>
          <table><tr><td class="tdTitle">Статус:</td><td class="tdContent">Отменён</td></tr></table>
        </fieldset>
      </body></html>
    """
    lot = parse_detail(html, detail_url="https://torgi.arbbitlot.ru/public/public-offers/lots/view/123/")
    assert lot.auction_status == expected


@pytest.mark.parametrize("use_batch", [False, True])
def test_catalogue_sync_does_not_reopen_exact_closed_publication(monkeypatch, use_batch):
    import asyncio
    from datetime import datetime, timezone

    from sqlalchemy import select

    from bankrotai.db import ProcessedLot, SourceLot
    from bankrotai.logic import persist_lot
    from bankrotai.services.ingestion import NationwideIngestionService, SourceSyncResult
    from bankrotai.services.publication_closure import apply_observed_closure
    from test_gis_batch_persistence import add_run, make_lot, sessions

    factory = sessions()
    id_ = "torgi-russia:123"

    def observation():
        incoming = make_lot(id_, "torgi-russia.ru")
        incoming.lot_url = incoming.source_url = "https://xn----etbpba5admdlad.xn--p1ai/lot/123"
        incoming.title, incoming.category = "Земельный участок", "land"
        return incoming

    with factory() as db:
        persist_lot(db, observation())
        db.commit()
        source = db.scalar(select(SourceLot))
        detail = observation()
        detail.auction_status = "closed"
        detail.raw_data.update({"auction_status": "closed", "detail_identity_verified": True,
                                "detail_external_id": id_})
        assert apply_observed_closure(db, source_id=source.id, detail=detail,
                                     fetched_at=datetime.now(timezone.utc), run_id="exact")
        db.commit()
        add_run(db, "catalogue")
        db.commit()

    async def detail_unavailable(_):
        raise RuntimeError("mock temporary upstream error")

    connector = SimpleNamespace(capabilities={"detail_enrichment"}, detail_enrichment_version=8,
        compatible_detail_enrichment_versions=frozenset({8}), detail_enrichment_on_listing_change=False,
        detail_max_age_hours=24, enrich_lot=detail_unavailable)
    service = NationwideIngestionService(factory, use_gis_batch_persistence=use_batch)
    monkeypatch.setattr(service, "_heartbeat", lambda *_: None)
    result = SourceSyncResult(source_system="torgi-russia.ru")
    asyncio.run(service._persist_page("catalogue", result, [observation()], connector=connector))
    with factory() as db:
        source = db.scalar(select(SourceLot))
        projection = db.scalar(select(ProcessedLot))
        assert result.items_seen == 1
        assert source.last_sync_run_id == "catalogue"
        assert source.is_archived and projection.is_archived
        assert not source.is_active
