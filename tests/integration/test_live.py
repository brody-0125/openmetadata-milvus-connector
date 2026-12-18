"""Opt-in service tests. Run only on disposable, isolated OpenMetadata and Milvus instances."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from om_milvus.catalog import Catalog, fqn
from om_milvus.config import Options
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError
from om_milvus.state import exclusive
from om_milvus.transport import HTTP

pytestmark = pytest.mark.skipif(
    os.environ.get("OM_MILVUS_INTEGRATION") != "1",
    reason="Requires disposable Milvus and OpenMetadata services",
)


@pytest.fixture
def sandbox(tmp_path):
    service = "omv_qa_" + uuid.uuid4().hex
    url = os.environ["OM_TEST_API"].rstrip("/")
    uri = os.environ["MILVUS_TEST_URI"]
    options = Options.parse(
        dict(
            service=service,
            instance=service,
            statePath=str(tmp_path / "state.sqlite"),
            uri=uri,
            secure=uri.startswith("https://"),
            authType="token" if os.getenv("MILVUS_TOKEN") else "none",
            maxRetries=0,
            timeout=15,
            maxWorkers=1,
        )
    )
    http = HTTP(url, os.environ["OM_JWT"], secure=url.startswith("https://"))
    catalog = Catalog(http)
    try:
        assert catalog.get("services/databaseServices", service) is None
        service_id = catalog.init(service)
        try:
            yield options, catalog
        finally:
            # Never operate on an existing service, even if a name is recycled.
            if catalog.init(service, register=False) == service_id:
                catalog.request(
                    "DELETE", f"/services/databaseServices/{service_id}?recursive=true&hardDelete=true"
                )
    finally:
        http.close()


@pytest.fixture
def collections(sandbox):
    from pymilvus import DataType, MilvusClient

    o, _ = sandbox
    client = MilvusClient(**o.connection(o.databaseName))
    owned = {}
    try:
        for suffix in ("_retry", "_sdk"):
            name = o.service + suffix
            assert not client.has_collection(name, timeout=15)
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.INT64, is_primary=True)
            schema.add_field("pattern", DataType.FLOAT_VECTOR, dim=16)
            client.create_collection(name, schema=schema, timeout=15)
            owned[name] = client.describe_collection(name, timeout=15)["collection_id"]
        yield list(owned)
    finally:
        failures = []
        try:
            for name, cid in owned.items():
                try:
                    if client.describe_collection(name, timeout=15)["collection_id"] != cid:
                        failures.append(name + " (identity changed)")
                        continue
                    client.drop_collection(name, timeout=15)
                except Exception as error:
                    failures.append(f"{name} ({type(error).__name__})")
        finally:
            client.close()
        if failures:
            pytest.fail("Collection cleanup failed for " + ", ".join(failures))


def _workflow(o, names):
    from metadata.workflow.metadata import MetadataWorkflow

    cfg = yaml.safe_load(
        (Path(__file__).parents[2] / "examples/workflow.yaml").read_text(encoding="utf-8")
    )
    src = cfg["source"]
    src["serviceName"] = o.service
    src["serviceConnection"]["config"]["connectionOptions"].update(
        uri=o.uri,
        instance=o.instance,
        statePath=o.statePath,
        secure=str(o.secure).lower(),
        authType=o.authType,
        maxRetries="0",
        timeout="15",
    )
    src["sourceConfig"]["config"]["tableFilterPattern"] = {"includes": ["^(" + "|".join(names) + ")$"]}
    server = cfg["workflowConfig"]["openMetadataServerConfig"]
    server["hostPort"] = os.environ["OM_TEST_API"].rstrip("/").removesuffix("/v1")
    server["securityConfig"]["jwtToken"] = os.environ["OM_JWT"]
    workflow = MetadataWorkflow.create(cfg)
    try:
        workflow.execute()
        workflow.raise_from_status()
        report = workflow.source.last_report
        assert report["status"] == "SUCCESS" and report["succeeded"] == len(names)
        assert not report["openClients"]
    finally:
        workflow.stop()


def test_interrupted_readback_then_workflow_create_and_repeat(sandbox, collections):
    o, catalog = sandbox
    first, second = collections
    key = fqn(o.service, "default", "default", first)

    class LostReadback(Catalog):
        def read(self, table):
            actual = super().read(table)
            if actual is not None and table == key:
                raise CatalogError("UNAVAILABLE", "readback")
            return actual

    scoped = replace(
        o, tableFilterPattern={"includes": ["^" + first + "$"]}, includePartitionDetails=True
    )
    report = Engine(scoped, LostReadback(catalog.transport)).run()
    assert report["issues"][0]["code"] == "UNAVAILABLE" and report["status"] != "SUCCESS"
    with exclusive(o.statePath) as db:
        assert db.execute("SELECT count(*) FROM asset").fetchone()[0] == 0
    row = catalog.read(key)
    catalog.patch(
        "tables", row, [{"op": "add", "path": "/columns/0/description", "value": "Reviewed column"}]
    )
    assert catalog.read(fqn(o.service, "default", "default", second)) is None
    _workflow(o, collections)
    saved = catalog.read(key)
    assert saved["id"] == row["id"] and saved["columns"][0]["description"] == "Reviewed column"
    before = {x["id"]: x["version"] for x in catalog.scan(o.service)}
    assert len(before) == 2
    _workflow(o, collections)
    assert {x["id"]: x["version"] for x in catalog.scan(o.service)} == before
    assert catalog.read(key)["columns"][0]["description"] == "Reviewed column"
    with exclusive(o.statePath) as db:
        assert db.execute("SELECT count(*) FROM asset").fetchone()[0] == 2
        assert db.execute("SELECT status FROM scope").fetchone()[0] == "SUCCESS"


def test_real_catalog_recovers_lost_delete_response_with_simulated_source(sandbox):
    from tests.fakes import Directory, collection

    o, catalog = sandbox
    opts = replace(o, markDeletedTables=True, maxDeletesPerRun=1, visibilityKey="qa")
    directory = Directory(
        {"default": {"first": collection("first", 25), "keeper": collection("keeper", 26)}}
    )

    class LostResponse(Catalog):
        def request(self, method, *args, **kwargs):
            response = super().request(method, *args, **kwargs)
            if method == "DELETE":
                raise CatalogError("UNAVAILABLE", "delete")
            return response

    def run(cat, ids=()):
        return Engine(opts, cat, factory=directory.factory, approved=ids).run()

    assert run(catalog)["succeeded"] == 2
    tid = catalog.read(fqn(o.service, "default", "default", "first"))["id"]
    del directory.databases["default"]["first"]
    assert run(catalog)["deletion"]["deleted"] == 0
    lost = run(LostResponse(catalog.transport), [tid])
    assert lost["issues"][0]["code"] == "UNAVAILABLE"
    report = run(catalog)
    assert report["status"] == "SUCCESS"
    assert report["deletion"]["recovered"] == 1 and report["deletion"]["deleted"] == 0
    assert report["events"] == {"SOFT_DELETED": 1}
    assert run(catalog)["events"] == {}


def test_live_explicit_lineage_verified_once_per_target(sandbox, collections, tmp_path):
    o, catalog = sandbox
    source, target = collections
    scoped = replace(o, tableFilterPattern={"includes": ["^(" + "|".join(collections) + ")$"]})
    assert Engine(scoped, catalog).run()["status"] == "SUCCESS"
    upstream = fqn(o.service, "default", "default", source)
    downstream = fqn(o.service, "default", "default", target)
    registry = tmp_path / "registry.json"
    declaration = {"path": ["pattern"], "upstream": upstream}
    registry.write_text(json.dumps({downstream: [declaration, declaration]}), encoding="utf-8")
    configured = replace(scoped, registryPath=str(registry), enableLineage=True)

    class Writes(Catalog):
        edges = 0

        def request(self, method, path, *args, **kwargs):
            if method == "PUT" and path == "/lineage":
                self.edges += 1
            return super().request(method, path, *args, **kwargs)

    writes = Writes(catalog.transport)
    for _ in range(2):
        result = Engine(configured, writes).run()
        assert result["status"] == "SUCCESS", result["issues"]
        assert writes.edges == 1
    saved = catalog.read(downstream)
    graph = catalog.request("GET", f"/lineage/table/{saved['id']}?upstreamDepth=1&downstreamDepth=0")
    assert [e["fromEntity"] for e in graph["upstreamEdges"]] == [catalog.read(upstream)["id"]]
