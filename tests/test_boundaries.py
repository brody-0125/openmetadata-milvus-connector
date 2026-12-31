"""Cross-layer invariants from the post-validation review."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError, StateError, http_error
from om_milvus.model import matching
from om_milvus.reader import Meter, Reader
from om_milvus.state import exclusive

from .fakes import collection, dense, field, indexes


def sync(o, api, directory, *approved):
    result = Engine(o, Catalog(api, o.maxRetries), factory=directory.factory, approved=approved).run()
    directory.assert_closed()
    return result


def test_disabled_scopes_keep_stable_metadata_but_do_not_rebind_changed_fields(
    options, api, directory, raw
):
    raw["fields"][2]["description"] = "Details about the former field"
    raw["fields"][1]["description"] = "Stable description"
    directory.indexes["default", "fabric"] = indexes()
    assert sync(replace(options, includeDescriptions=True), api, directory)["status"] == "SUCCESS"
    raw["fields"][2]["field_id"] = 421
    raw["fields"][5]["field_id"] = 422
    o = replace(options, includeIndexes=False, includeFunctions=False)
    assert sync(o, api, directory)["status"] == "SUCCESS"
    d = api.definition()
    assert d["fields"][1]["description"] == "Stable description"
    assert "description" not in d["fields"][2] and "description" not in api.table()["columns"][2]
    assert [idx["name"] for idx in d["indexes"]] == ["tone_idx"]
    assert d["functions"] == []


@pytest.mark.parametrize("remove", [False, True])
def test_curated_nested_field_survives_parent_recreation_or_removal(
    options, api, directory, raw, remove
):
    raw["fields"].append(
        field("tiles", 301, 22, element_type=201, struct_fields=[dense("patch", 302, 64)])
    )
    sync(options, api, directory)
    api.table()["columns"][-1]["children"][0]["description"] = "Manual"
    baseline = deepcopy(api.table())
    if remove:
        raw["fields"].pop()
    else:
        raw["fields"][-1]["field_id"] = 450
    r = sync(options, api, directory)
    assert r["status"] == "PARTIAL" and r["issues"][0]["code"] == "CURATED_FIELD_CONFLICT"
    assert api.table() == baseline


def test_recreated_field_requires_rebinding_a_path_based_model(options, api, directory, raw, tmp_path):
    path = tmp_path / "models.json"
    entry = {"path": ["pattern"], "model": "local", "dimension": 1536}
    items = {"samples.default.default.fabric": [entry]}
    path.write_text(json.dumps(items))
    o = replace(options, registryPath=str(path))
    assert sync(o, api, directory)["status"] == "SUCCESS"
    raw["fields"][2]["field_id"] = 305
    assert sync(o, api, directory)["issues"][0]["code"] == "REGISTRY_REBIND_REQUIRED"
    entry["fieldId"] = "305"
    path.write_text(json.dumps(items))
    assert sync(o, api, directory)["status"] == "SUCCESS"
    assert api.definition()["declarations"][0]["fieldId"] == "305"


def test_fresh_alias_is_not_committed_before_the_database_finishes(options, api, directory):
    directory.databases["default"]["woven"] = collection("woven", 204)
    directory.aliases["default", "live"] = "fabric"

    def change(action, db, kwargs):
        if action == "describe_collection" and kwargs["collection_name"] == "woven":
            directory.aliases[db, "live"] = "woven"

    directory.before = change
    r = sync(replace(options, maxWorkers=1), api, directory)
    assert r["status"] != "SUCCESS"
    assert r["partial"] == 2 and r["succeeded"] == 0
    assert not any(m == "POST" and p == "/tables" for m, p in api.writes)


def test_guarded_get_retry_during_preflight_breaks_the_absence_streak(
    options, api, directory, monkeypatch
):
    monkeypatch.setattr("time.sleep", lambda _: None)
    directory.databases["default"]["keep"] = collection("keep", 205)
    o = replace(
        options, markDeletedTables=True, visibilityKey="operator", maxDeletesPerRun=1, maxRetries=1
    )
    assert sync(o, api, directory)["status"] == "SUCCESS"
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    sync(o, api, directory)

    def timeout(method, path, payload):
        if method == "GET" and "fabric" in path:
            api.before = lambda *args: None
            raise http_error(503)

    api.before = timeout
    report = sync(o, api, directory, tid)
    assert report["catalogRetries"] == 1
    assert report["deletion"]["reason"] == "UNSTABLE_READS"
    assert sync(o, api, directory, tid)["deletion"]["deleted"] == 0
    assert not api.table()["deleted"]


def test_changed_catalog_definition_holds_entire_delete_batch(options, api, directory):
    for i, key in enumerate(("keep", "extra")):
        directory.databases["default"][key] = collection(key, 206 + i)
    o = replace(options, markDeletedTables=True, visibilityKey="operator", maxDeletesPerRun=2)
    sync(o, api, directory)
    ids = [api.table(key)["id"] for key in ("extra", "fabric")]
    for key in ("extra", "fabric"):
        del directory.databases["default"][key]
    sync(o, api, directory)
    d = api.definition()
    d["aliases"] = ["different"]
    api.table()["extension"]["milvusDefinition"] = json.dumps(d)
    report = sync(o, api, directory, *ids)
    assert report["issues"][0]["code"] == "STALE_TARGET"
    assert not any(m == "DELETE" for m, p in api.calls)


def test_read_boundary_suppresses_sdk_error_text_and_releases_filters(options, directory, caplog):
    logger = logging.getLogger("pymilvus.decorators")
    before = logger.filters.copy()

    def log(action, db, params):
        if action == "list_collections":
            logger.error("SYNTHETIC_PRIVATE_MESSAGE")

    directory.before = log
    with Reader(options, "default", Meter(), directory.factory) as reader:
        assert reader.call("list_collections") == ["fabric"]
    assert logger.filters == before and "SYNTHETIC_PRIVATE_MESSAGE" not in caplog.text


def test_scope_uses_separate_hashes_for_indexes_and_aliases(options, api, directory):
    def hashes():
        with exclusive(options.statePath) as conn:
            row = json.loads(conn.execute("SELECT observed FROM asset").fetchone()[0])
            return row["schemaHash"], row["indexes"]["hash"], row["aliases"]["hash"]

    sync(options, api, directory)
    a = hashes()
    directory.indexes["default", "fabric"] = indexes()
    sync(options, api, directory)
    b = hashes()
    directory.aliases["default", "live"] = "fabric"
    sync(options, api, directory)
    c = hashes()
    assert a[0] == b[0] == c[0] and a[1] != b[1] == c[1] and a[2] == b[2] != c[2]


def test_catalog_scan_is_scoped_and_guards_repeated_cursors(options, api, directory):
    sync(options, api, directory)
    assert len(list(Catalog(api).scan("samples"))) == 1
    assert any(p.startswith("/databases?") and "service=samples" in p for _, p in api.calls)
    assert all("database=samples.default" in p for _, p in api.calls if p.startswith("/tables?"))

    def repeat(method, path, result):
        if "paging" in result:
            result["paging"]["after"] = "same"

    api.after = repeat
    with pytest.raises(CatalogError, match="PAGING_CYCLE"):
        list(Catalog(api).scan("samples"))


def test_soft_deleted_name_is_not_automatically_restored(options, api, directory):
    sync(options, api, directory)
    api.table()["deleted"] = True
    before = api.writes.copy()
    assert sync(options, api, directory)["issues"][0]["code"] == "SOFT_DELETED"
    assert api.writes == before


def test_engine_cannot_double_count_a_run(options, api, directory):
    engine = Engine(options, Catalog(api), factory=directory.factory)
    assert engine.run()["status"] == "SUCCESS"
    with pytest.raises(StateError, match="ENGINE_ALREADY_USED"):
        engine.run()


@pytest.mark.parametrize("kind", ["scalar", "json"])
@pytest.mark.parametrize("reuse", [False, True])
def test_excluded_index_does_not_resurrect_a_vector_binding(
    options, api, directory, raw, kind, reuse
):
    raw["fields"].append(field("attrs", 106, "JSON"))
    selected = replace(options, includeScalarIndexes=False, includeJsonIndexes=False)
    current = directory.indexes["default", "fabric"] = indexes()
    assert sync(selected, api, directory)["status"] == "SUCCESS"
    column = api.table()["columns"][2]
    column["description"] = "Curated pattern"
    before = api.definition()["indexes"]
    expected = [i for i in before if i["name"] != "pattern_idx"]
    del current["pattern_idx"]
    name = "pattern_idx" if reuse else "caption_idx"
    replacement = {"index_name": name, "field_name": "caption", "index_type": "INVERTED"}
    if kind == "json":
        replacement.update(field_name="attrs", json_path='attrs["tag"]', json_cast_type="varchar")
    current[name] = replacement

    writes = len(api.writes)
    for _ in range(2):
        assert sync(selected, api, directory)["status"] == "SUCCESS"
        assert api.definition()["indexes"] == expected
        assert not list(matching(api.definition(), dimension=1536, metric="IP", algorithm="HNSW"))
        assert "HNSW" not in api.table()["extension"]["milvusVectors"]
        assert api.table()["columns"][2]["description"] == "Curated pattern"
        assert len(api.writes) == writes + 1


@pytest.mark.parametrize("target", ["caption", "id"])
def test_disabled_scalar_index_must_still_refer_to_the_original_field(
    options, api, directory, target
):
    index = {"index_name": "by_value", "field_name": "caption", "index_type": "INVERTED"}
    directory.indexes["default", "fabric"] = {"by_value": index}
    assert sync(options, api, directory)["status"] == "SUCCESS"
    original = api.definition()["indexes"]
    assert len(original) == 1
    index["field_name"] = target
    assert sync(replace(options, includeScalarIndexes=False), api, directory)["status"] == "SUCCESS"
    assert api.definition()["indexes"] == (original if target == "caption" else [])
