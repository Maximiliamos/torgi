import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from bankrotai.services import reliability, sales_quality


@pytest.mark.parametrize("production,db,expected", [
    (True, "postgresql://db", 1), (False, "postgresql://db", 0), (True, "sqlite://", 0)
])
def test_one_initial_summary_per_production_process(monkeypatch, production, db, expected):
    targets = []
    monkeypatch.setattr(sales_quality, "get_settings", lambda: SimpleNamespace(
        is_production=production, database_url=db))
    monkeypatch.setattr(sales_quality, "threading", SimpleNamespace(
        Event=MagicMock(), Thread=lambda **kwargs: SimpleNamespace(start=lambda: targets.append(kwargs["target"]))))

    async def serve():
        async with sales_quality.sales_lifespan(None):
            assert targets.count(sales_quality._warm_reliability) == expected

    asyncio.run(serve())


def test_initial_failure_closes_session_and_leaves_request_retry_available(monkeypatch):
    context = MagicMock()
    session = context.__enter__.return_value
    calls = []
    monkeypatch.setattr(sales_quality, "SessionLocal", lambda: context)
    monkeypatch.setattr(reliability, "prepare_reliability_snapshot", lambda db: calls.append(("prepare", db)))

    def fail(db):
        calls.append(("summary", db))
        raise RuntimeError("cold database")

    monkeypatch.setattr(reliability, "reliability_summary", fail)
    sales_quality._warm_reliability()
    assert calls == [("prepare", session), ("summary", session)]
    context.__exit__.assert_called_once()
