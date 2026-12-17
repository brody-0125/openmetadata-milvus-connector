from __future__ import annotations

import json
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.config import Problem
from om_milvus.engine import Engine
from om_milvus.governance import registry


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
    ],
)
def test_reject_malformed_registry(options, tmp_path, entry):
    with pytest.raises(Problem, match="INVALID_REGISTRY"):
        registry(declare(options, tmp_path, [entry]).registryPath)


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
