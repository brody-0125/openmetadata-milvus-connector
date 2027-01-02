from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.config import Problem
from om_milvus.engine import Engine
from om_milvus.governance import registry
from om_milvus.publication import consume


def declare(options, tmp_path, items):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"samples.default.default.fabric": items}), encoding="utf-8")
    return replace(options, registryPath=str(path))


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"path": "pattern", "model": "test"},
        {"path": ["pattern"], "model": "test", "dimension": 0},
        {"path": ["pattern"], "model": "test", "dimension": True},
        {"path": ["pattern"], "model": "test", "unexpected": "value"},
        {"path": ["pattern"], "version": "one"},
        {"path": ["pattern"], "model": "<invalid>"},
        {"path": ["pattern"], "model": '"ext.east"'},
        {"path": ["pattern"], "upstream": '"a.' + "b" * 177 + '"'},
    ],
)
def test_reject_malformed_registry(options, tmp_path, entry):
    with pytest.raises(Problem, match="INVALID_REGISTRY"):
        registry(declare(options, tmp_path, [entry]).registryPath)


@pytest.mark.parametrize("workflow", [False, True])
@pytest.mark.parametrize("duplicate", ["table", "upstream", "escaped", "identical"])
def test_ambiguous_registry_stops_before_lineage_and_can_retry(
    options, directory, api, tmp_path, workflow, duplicate
):
    first = api.add("tables", "other.db.default.one")
    api.add("tables", "other.db.default.two")
    table = '"samples.default.default.fabric"'
    entry = '{"path":["pattern"],"upstream":"other.db.default.one"}'
    other = entry.replace(".one", ".two")
    if duplicate == "table":
        raw = f"{{{table}:[{entry}],{table}:[{other}]}}"
    else:
        key = r"upstr\u0065am" if duplicate == "escaped" else "upstream"
        value = "one" if duplicate == "identical" else "two"
        repeated = entry[:-1] + f',"{key}":"other.db.default.{value}"}}'
        raw = f"{{{table}:[{repeated}]}}"
    path = tmp_path / "registry.json"
    o = replace(options, registryPath=str(path), enableLineage=True)

    def sync():
        catalog = Catalog(api)
        engine = Engine(o, catalog, factory=directory.factory, workflow=workflow)
        return consume(engine.stream(), catalog.create) if workflow else engine.run()

    path.write_text(raw, encoding="utf-8")
    report = sync()
    assert report["status"] == "FAILED"
    assert report["issues"][0]["code"] == "INVALID_REGISTRY"
    assert "other.db.default" not in json.dumps(report)
    assert not api.calls and not directory.calls
    with sqlite3.connect(o.statePath) as state:
        assert state.execute("SELECT count(*) FROM asset").fetchone()[0] == 0

    # Repeated entries in an array are valid and produce a single edge.
    path.write_text(f"{{{table}:[{entry},{entry}]}}", encoding="utf-8")
    assert sync()["status"] == "SUCCESS"
    assert [edge["fromEntity"] for edge in api.edges] == [first["id"]]


def test_conflicting_external_dimension_is_not_published(options, directory, api, tmp_path):
    o = declare(options, tmp_path, [{"path": ["pattern"], "model": "local", "dimension": 768}])
    rep = Engine(o, Catalog(api), factory=directory.factory).run()
    assert rep["warningCodes"] == {"MODEL_DIMENSION_OR_PATH_CONFLICT": 1}
    assert api.definition()["declarations"] == []
    assert api.definition()["fields"][2]["dimension"] == 1536 and not api.edges


def test_external_lineage_is_explicit_and_idempotent(options, directory, api, tmp_path):
    src = api.add("tables", "other.db.src.data")
    o = declare(
        options,
        tmp_path,
        [
            {
                "path": ["pattern"],
                "model": "demo",
                "dimension": 1536,
                "upstream": "other.db.src.data",
                "version": "1",
            }
        ],
    )
    o = replace(o, enableLineage=True)
    for _ in range(2):
        rep = Engine(o, Catalog(api), factory=directory.factory).run()
        assert rep["status"] == "SUCCESS"
    assert api.edges == [{"fromEntity": src["id"], "toEntity": api.table()["id"]}]
    d = api.definition()["declarations"][0]
    assert d["fieldId"] == "102" and d["origin"] == "registry" and d["model"] == "demo"
    assert api.writes.count(("PUT", "/lineage")) == 1


@pytest.mark.parametrize("workflow", [False, True])
def test_lineage_keeps_quoted_components(options, directory, api, tmp_path, workflow):
    upstream = '"ext.east".db.src."my.table"'
    pipeline = 'jobs."build.daily"'
    source = api.add("tables", upstream)
    job = api.add("pipelines", pipeline)
    api.add("tables", upstream.replace('"', ""))
    api.add("pipelines", pipeline.replace('"', ""))
    entry = {"path": ["pattern"], "upstream": upstream, "pipeline": pipeline}
    o = replace(declare(options, tmp_path, [entry]), enableLineage=True)
    for _ in range(2):
        catalog = Catalog(api)
        engine = Engine(o, catalog, factory=directory.factory, workflow=workflow)
        report = consume(engine.stream(), catalog.create) if workflow else engine.run()
        assert report["status"] == "SUCCESS"
    saved = api.definition()["declarations"][0]
    assert (saved["upstream"], saved["pipeline"]) == (upstream, pipeline)
    assert api.writes.count(("PUT", "/lineage")) == 1
    assert len(api.edges) == 1
    assert api.edges[0]["fromEntity"] == source["id"]
    assert api.edges[0]["lineageDetails"]["pipeline"]["id"] == job["id"]


@pytest.mark.parametrize("key", ["upstream", "pipeline"])
@pytest.mark.parametrize("name", ['"ext.east', 'e"xt.east".src', '"ext.east"src', '"ext".src', '"a.b"..c'])
def test_invalid_lineage_quotes_stop_before_io(options, directory, api, tmp_path, key, name):
    entry = {"path": ["pattern"], "upstream": "other.db.src.data"}
    entry[key] = name
    o = replace(declare(options, tmp_path, [entry]), enableLineage=True)
    report = Engine(o, Catalog(api), factory=directory.factory).run()
    assert report["issues"][0]["code"] == "INVALID_REGISTRY"
    assert not api.calls


def test_declared_upstream_must_exist(options, directory, api, tmp_path):
    o = declare(options, tmp_path, [{"path": ["tone"], "upstream": "unknown.db.src.thing"}])
    rep = Engine(replace(o, enableLineage=True), Catalog(api), factory=directory.factory).run()
    assert rep["issues"][0]["code"] == "UPSTREAM_NOT_RESOLVED"
    assert not rep["succeeded"] and not api.edges


def test_recompute_owned_tags_without_removing_manual_tags(options, directory, api):
    assert Engine(options, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    original = [
        {"tagFQN": "Editorial.Approved", "labelType": "Manual"},
        {"tagFQN": "MilvusVector.FLOAT_VECTOR", "labelType": "Manual"},
        {"tagFQN": "Other.Auto", "labelType": "Automated"},
    ]
    api.table()["tags"] = [*original, {"tagFQN": "MilvusVector.STALE", "labelType": "Automated"}]
    o = replace(options, enableAutomaticVectorTags=True)
    assert Engine(o, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    final = api.table()["tags"]
    assert all(item in final for item in original)
    assert {t["tagFQN"] for t in final} == {t["tagFQN"] for t in original} | {
        "MilvusVector.SPARSE_FLOAT_VECTOR",
        "MilvusVector.BINARY_VECTOR",
    }
    assert len(final) == 5


@pytest.mark.parametrize("workflow", [False, True])
@pytest.mark.parametrize("state", ["Confirmed", "Suggested"])
def test_vector_tag_refresh_preserves_automated_glossary_terms(
    options, directory, api, workflow, state
):
    def sync(o):
        catalog = Catalog(api)
        engine = Engine(o, catalog, factory=directory.factory, workflow=workflow)
        return consume(engine.stream(), catalog.create) if workflow else engine.run()

    assert sync(options)["status"] == "SUCCESS"
    term = {
        "source": "Glossary",
        "tagFQN": "MilvusVector.Retention",
        "labelType": "Automated",
        "state": state,
    }
    stale = {**term, "source": "Classification", "tagFQN": "MilvusVector.STALE"}
    api.table()["tags"] = [term.copy(), stale.copy()]
    patches = []

    def capture(method, path, data):
        if method == "PATCH":
            patches.extend(op["value"] for op in data if op["path"] == "/tags")

    api.before = capture
    tagged = replace(options, enableAutomaticVectorTags=True)
    assert sync(tagged)["status"] == "SUCCESS"
    assert len(patches) == 1
    assert term in patches[0] and stale not in patches[0]
    assert term in api.table()["tags"] and stale not in api.table()["tags"]
    assert sync(tagged)["status"] == "SUCCESS"
    assert term in api.table()["tags"] and len(patches) == 1


def test_lineage_deduplicates_declarations_and_rechecks_all_edges(options, directory, api, tmp_path):
    pipeline = api.add("pipelines", "jobs.embedding")
    for name in ("first", "second"):
        api.add("tables", "other.db.default." + name)
    declarations = [
        {"path": [field], "upstream": "other.db.default." + table, "pipeline": "jobs.embedding"}
        for field in ("pattern", "tone")
        for table in ("first", "second")
    ]
    o = replace(declare(options, tmp_path, declarations), enableLineage=True)
    for iteration in (0, 1):
        api.calls.clear()
        result = Engine(o, Catalog(api), factory=directory.factory).run()
        assert result["status"] == "SUCCESS"
        assert len(api.edges) == 2
        assert all(e["lineageDetails"]["pipeline"]["id"] == pipeline["id"] for e in api.edges)
        assert api.writes.count(("PUT", "/lineage")) == (0 if iteration else 2)
        reads = [path for method, path in api.calls if method == "GET"]
        assert sum(p.startswith("/lineage/table/") for p in reads) == (1 if iteration else 2)
        assert sum(p.startswith("/tables/name/other.") for p in reads) == 2
        assert sum(p.startswith("/pipelines/name/") for p in reads) == 1


@pytest.mark.parametrize("failure", ["conflict", "unknown", "lost", "malformed"])
def test_lineage_preflight_and_combined_readback(options, directory, api, tmp_path, failure):
    api.add("tables", "other.db.default.one")
    api.add("tables", "other.db.default.two")
    api.add("pipelines", "jobs.embedding")
    api.add("pipelines", "jobs.conflict")
    one = {"path": ["tone"], "upstream": "other.db.default.one", "pipeline": "jobs.embedding"}
    two = {"path": ["pattern"], "upstream": "other.db.default.two"}
    if failure == "conflict":
        two.update(upstream=one["upstream"], pipeline="jobs.conflict")
    if failure == "unknown":
        two["upstream"] = "missing.db.default.source"

    def damage(method, path, data):
        if method == "GET" and path.startswith("/lineage/"):
            if failure == "lost" and data["upstreamEdges"]:
                data["upstreamEdges"].pop(0)
            if failure == "malformed":
                data["upstreamEdges"] = None

    api.after = damage
    o = replace(declare(options, tmp_path, [one, two]), enableLineage=True)
    report = Engine(o, Catalog(api), factory=directory.factory).run()
    assert report["status"] != "SUCCESS" and not report["succeeded"]
    assert len(api.edges) == (2 if failure == "lost" else 0)
    assert (
        report["issues"][0]["code"]
        == {
            "conflict": "LINEAGE_PIPELINE_CONFLICT",
            "unknown": "UPSTREAM_NOT_RESOLVED",
            "lost": "LINEAGE_READBACK",
            "malformed": "LINEAGE_READBACK",
        }[failure]
    )
