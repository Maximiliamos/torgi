import pytest
from datetime import datetime, timezone
from redis.exceptions import ConnectionError

from bankrotai.services import fedresurs_request_budget as budget


@pytest.mark.parametrize("value,expected", [
    ("120",120), ("0",0), (" 1209600 ",1209600),
    ("Sun, 20 Dec 2026 12:00:00 GMT",1209600),
    ("Sun, 06 Dec 2026 11:59:59 GMT",0),
    (None,None), ("not a date",None), ("12.5",None), ("9"*100,None),
])
def test_retry_after_accepts_dates_and_preserves_long_provider_delays(value,expected):
    now=datetime(2026,12,6,12,tzinfo=timezone.utc)
    assert budget.retry_after_seconds(value,now=now)==expected


def test_fast_local_clock_cannot_shorten_the_server_retry_date():
    now=datetime(2026,12,6,16,tzinfo=timezone.utc)
    assert budget.retry_after_seconds("Sun, 06 Dec 2026 12:00:00 GMT",now=now,
        reference_date="Sun, 06 Dec 2026 11:00:00 GMT")==3600
    assert budget.retry_after_seconds("Sun, 06 Dec 2026 17:00:00 GMT",now=now,
        reference_date="invalid")==3600


def test_workers_compete_for_one_redis_slot(monkeypatch):
    calls=[];sleeps=[]
    answers=iter([True,False,True])
    class Client:
        def set(self,key,value,**kwargs):
            calls.append((key,kwargs))
            return next(answers)
    client=Client()
    monkeypatch.setenv("REDIS_URL","redis://example.invalid/0")
    monkeypatch.setattr(budget,"_redis_client",lambda _:client)
    monkeypatch.setattr(budget.time,"sleep",sleeps.append)
    budget.wait_for_request(1)
    budget.wait_for_request(1)
    assert len(calls)==3 and len(sleeps)==1
    assert all(key==budget.KEY and opts=={"nx":True,"px":1000} for key,opts in calls)


def test_unavailable_redis_never_falls_back_to_uncoordinated_requests(monkeypatch):
    class Client:
        def set(self,*args,**kwargs):
            raise ConnectionError("connection failed")
    monkeypatch.setenv("REDIS_URL","redis://example.invalid/0")
    monkeypatch.setattr(budget,"_redis_client",lambda _:Client())
    with pytest.raises(RuntimeError,match="no request sent"):
        budget.wait_for_request(1)


def test_expired_request_budget_cannot_reserve_a_slot(monkeypatch):
    monkeypatch.setenv("REDIS_URL","redis://example.invalid/0")
    with pytest.raises(RuntimeError,match="deadline exceeded"):
        budget.wait_for_request(1,deadline=0)


def test_local_clients_also_share_one_interval(monkeypatch):
    sleeps=[]
    monkeypatch.delenv("REDIS_URL",raising=False)
    monkeypatch.setattr(budget,"_NEXT_AT",0)
    monkeypatch.setattr(budget.time,"monotonic",lambda:10)
    monkeypatch.setattr(budget.time,"sleep",sleeps.append)
    budget.wait_for_request(1)
    budget.wait_for_request(1)
    assert sleeps==[1]
