"""Disconnect a real Milvus client at the last preflight. Only the fake catalog sees DELETE."""

import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import pytest
import requests
from pymilvus import MilvusClient

from om_milvus.catalog import Catalog
from om_milvus.config import Options
from om_milvus.engine import Engine
from om_milvus.reader import client_factory
from tests.fakes import Directory, MemoryCatalog, collection
from tests.integration.fixtures import temporary_collections

pytestmark = pytest.mark.skipif(
    os.environ.get("OM_MILVUS_FAULT_INJECTION") != "1",
    reason="Requires a disposable Toxiproxy and a standalone Milvus instance",
)


@pytest.fixture
def proxy():
    api = os.environ["OM_TOXIPROXY_API"].rstrip("/") + "/proxies"
    upstream = os.environ["OM_TOXIPROXY_UPSTREAM"]
    name = "omv_qa_" + uuid.uuid4().hex
    control = api + "/" + name
    assert requests.get(control, timeout=5).status_code == 404
    payload = {"name": name, "listen": "0.0.0.0:19558", "upstream": upstream}
    response = requests.post(api, json=payload, timeout=5)
    response.raise_for_status()
    created = response.json()
    assert created["name"] == name and created["upstream"] == upstream

    def enable(enabled):
        response = requests.post(control, json={"enabled": enabled}, timeout=5)
        response.raise_for_status()
        assert response.json()["enabled"] is enabled

    try:
        yield f"http://{urlsplit(api).hostname}:19558", enable, name
    finally:
        actual = requests.get(control, timeout=5).json()
        assert all(actual[k] == created[k] for k in ("name", "listen", "upstream"))
        requests.delete(control, timeout=5).raise_for_status()


@pytest.mark.parametrize("retries", [0, 3])
def test_disconnect_at_last_absence_check(proxy, tmp_path, retries):
    uri, enable, prefix = proxy
    opts = Options.parse(
        dict(
            service="samples",
            instance=prefix,
            uri=uri,
            authType="none",
            secure=False,
            statePath=str(tmp_path / "absence.sqlite"),
            visibilityKey=prefix,
            markDeletedTables=True,
            maxDeletesPerRun=1,
            maxRetries=retries,
            timeout=5,
        )
    )
    catalog = MemoryCatalog()
    absent = prefix + "_absent"
    fixture = Directory({"default": {absent: collection(absent, 77777)}})
    assert Engine(opts, Catalog(catalog), factory=fixture.factory).run()["status"] == "SUCCESS"
    tid = catalog.table(absent)["id"]
    injected = False

    def reconnect():
        time.sleep(0.08)
        enable(True)

    def fault_factory(**params):
        client = MilvusClient(**params)
        check = client.has_collection

        def interrupt(**kwargs):
            nonlocal injected
            assert kwargs["collection_name"] == absent
            if injected:
                return check(**kwargs)
            injected = True
            enable(False)
            with ThreadPoolExecutor(max_workers=1) as pool:
                restoring = pool.submit(reconnect)
                try:
                    return check(**kwargs)
                finally:
                    restoring.result(timeout=8)

        client.has_collection = interrupt
        return client

    def run(factory=client_factory):
        result = Engine(opts, Catalog(catalog), factory=factory, approved=[tid]).run()
        assert result["openClients"] == result["closeFailures"] == 0
        return result

    with temporary_collections(opts, prefix):
        first = run()
        assert first["status"] == "SUCCESS" and first["deletion"]["deleted"] == 0
        interrupted = run(fault_factory)
        assert injected and not catalog.table(absent)["deleted"]
        if retries:
            assert interrupted["status"] == "SUCCESS" and interrupted["sourceRetries"] > 0
        if interrupted["status"] == "SUCCESS":
            assert interrupted["deletion"]["reason"] == "UNSTABLE_READS"
        else:
            assert interrupted["issues"][0]["code"] == "UNAVAILABLE"
            assert run()["deletion"]["reason"] == "SCOPE_UNCERTAIN"
        assert run()["deletion"]["reason"] == "NO_ELIGIBLE_TABLES"
        assert run()["deletion"]["reason"] == "VERIFIED"
        assert catalog.table(absent)["deleted"]
        assert sum(method == "DELETE" for method, _ in catalog.writes) == 1
