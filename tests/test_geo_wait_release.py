from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bankrotai.db import Base, GeoFailure
from bankrotai.services.geo_wait_release import release_waits


def test_only_future_unchanged_waits_are_released_outside_provider_io():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    now = datetime(2026, 12, 15)
    opened = []

    @contextmanager
    def scope():
        with Session(engine) as db:
            opened.append(db)
            yield db
            db.commit()
            opened.pop()

    with scope() as db:
        for i in range(4):
            db.add(GeoFailure(lot_id=i + 1, status="network_wait",
                last_failed_at=now - timedelta(minutes=1), next_retry_at=now + timedelta(minutes=i - 1),
                error_message='{"attempts":[{"source":"nspd","operational":true}]}'))

    def health(provider):
        assert not opened and provider == "nspd"
        with scope() as db:
            db.scalar(select(GeoFailure).where(GeoFailure.lot_id == 4)).status = "resolved"
        return now.replace(tzinfo=timezone.utc).timestamp()

    with patch("bankrotai.services.geo_wait_release.last_available_success", side_effect=health) as check:
        assert release_waits(scope, now) == 1
        assert check.call_count == 1
        assert release_waits(scope, now) == 0
        assert check.call_count == 1
    with scope() as db:
        times = db.scalars(select(GeoFailure.next_retry_at).order_by(GeoFailure.lot_id)).all()
        assert times == [now - timedelta(minutes=1), now, now, now + timedelta(minutes=2)]
