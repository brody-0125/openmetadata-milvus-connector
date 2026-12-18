import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.transport import HTTP

from .fakes import collection


@pytest.mark.parametrize("workers", [1, 3])
@pytest.mark.parametrize("fail", [False, True, "cancel"])
def test_catalog_sessions_close_with_each_database(api, options, directory, workers, fail, monkeypatch):
    o = replace(options, includeAllDatabases=True, maxWorkers=workers)
    for i in range(8):
        directory.databases[f"db_{i}"] = {
            f"item_{j}": collection(f"item_{j}", j + 300) for j in range(5)
        }
    sessions = []
    peak = 0
    lock = threading.Lock()

    class Session:
        def __init__(self):
            nonlocal peak
            self.headers = {}
            self.closes = 0
            self.calls = 0
            self.thread = threading.get_ident()
            with lock:
                sessions.append(self)
                peak = max(peak, sum(not s.closes for s in sessions))

        def request(self, method, url, **kwargs):
            assert self.thread == threading.get_ident() and not self.closes
            self.calls += 1
            if fail and "/tables/name/samples.db_2.default." in url:
                if fail == "cancel":
                    raise KeyboardInterrupt
                raise TimeoutError("synthetic")
            data = api.request(method, url.split("/api/v1")[1], kwargs["json"])
            return SimpleNamespace(status_code=200, content=b"{}", json=lambda: data)

        def close(self):
            self.closes += 1

    monkeypatch.setattr("om_milvus.transport.requests.Session", Session)
    http = HTTP("https://api.example.invalid/api/v1", "synthetic")
    try:
        engine = Engine(o, Catalog(http), factory=directory.factory)
        if fail == "cancel":
            with pytest.raises(KeyboardInterrupt):
                engine.run()
        else:
            report = engine.run()
            assert report["status"] == ("PARTIAL" if fail else "SUCCESS")
        assert 1 < peak <= workers + 1
        assert len(sessions) > (2 if fail == "cancel" else 8) and len(http.sessions) == 1
        assert http.sessions[0] is sessions[0] and sessions[0].calls > 1
        assert sum(s.calls for s in sessions[1:]) > len(sessions)
    finally:
        http.close()
    assert all(s.closes == 1 for s in sessions)
    directory.assert_closed()
