from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from unittest.mock import Mock

from bankrotai.services import map_runtime as runtime


def test_descriptor_warmup_never_waits_for_cold_build(monkeypatch):
    entered, finish = Event(), Event()
    version = "cold-test"
    index = runtime.RuntimeMapIndex(version, 0, {})
    monkeypatch.setattr(runtime, "_runtime_index", None)
    monkeypatch.setattr(runtime, "_warming_versions", {version})

    def build(session, dataset):
        entered.set()
        assert finish.wait(10)
        return index

    monkeypatch.setattr(runtime, "build_runtime_index", build)
    factory = Mock(return_value=nullcontext(Mock()))
    with ThreadPoolExecutor(max_workers=5) as pool:
        cold = pool.submit(runtime.get_runtime_index, factory, version)
        try:
            assert entered.wait(5)
            warmups = [
                pool.submit(runtime.schedule_runtime_index_warmup, factory, version)
                for _ in range(4)
            ]
            assert [job.result(timeout=2) for job in warmups] == [False] * 4
        finally:
            finish.set()
        assert cold.result() is index
    factory.assert_called_once()
