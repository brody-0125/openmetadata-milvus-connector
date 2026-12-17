"""Contract tests for edge cases found during standalone validation."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

import pytest

from om_milvus import model
from om_milvus.catalog import Catalog
from om_milvus.config import Options, Problem
from om_milvus.engine import Engine
from om_milvus.state import exclusive

from .fakes import collection, indexes


def run(o, directory, api, approved=()):
    return Engine(o, Catalog(api), factory=directory.factory, approved=approved).run()


def test_unchanged_name_changed_field_id_cannot_transfer_curated_metadata(options, raw, directory, api):
    assert run(options, directory, api)["status"] == "SUCCESS"
    col = api.table()["columns"][2]
    col["description"] = "Curator notes for the old field"
    col["tags"] = [{"tagFQN": "Manual.Vetted", "labelType": "Manual"}]
    raw["fields"][2]["field_id"] = 650
    rep = run(options, directory, api)
    # Hold the change for explicit review if carrying the data over would be unsafe.
    assert rep["status"] != "SUCCESS"
    assert api.definition()["fields"][2]["id"] == "102"
    assert api.table()["columns"][2]["description"] == "Curator notes for the old field"
    assert not rep["deletion"]["deleted"]


def test_explicit_proxy_transport_retries_break_missing_streak(options, directory, api, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    directory.databases["default"]["stable"] = collection("stable", cid=12)
    o = replace(
        options, maxRetries=1, markDeletedTables=True, maxDeletesPerRun=1, visibilityKey="reader"
    )
    assert run(o, directory, api)["status"] == "SUCCESS"
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    run(o, directory, api)
    previous = directory.calls["list_collections"]

    def flaky(action, db, params):
        if action == "list_collections" and directory.calls[action] == previous + 1:
            raise TimeoutError("temporary")

    directory.before = flaky
    r = run(o, directory, api, [tid])
    assert r["sourceRetries"] == 1 and r["deletion"]["deleted"] == 0
    assert not api.table()["deleted"]
    assert run(o, directory, api, [tid])["deletion"]["deleted"] == 0


def test_partial_db_visibility_blocks_reconciliation_globally(options, directory, api):
    directory.databases["default"]["stable"] = collection("stable", cid=11)
    directory.databases["second"] = {"visible": collection("visible", cid=16)}
    o = replace(
        options,
        includeAllDatabases=True,
        markDeletedTables=True,
        maxDeletesPerRun=1,
        visibilityKey="reader",
    )
    assert run(o, directory, api)["succeeded"] == 3
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    run(o, directory, api)
    del directory.databases["second"]
    changed = run(o, directory, api, [tid])
    assert changed["deletion"]["deleted"] == 0
    assert not api.table()["deleted"]


def test_inconsistent_alias_across_two_collections_is_not_published(options, directory, api):
    directory.databases["default"]["green"] = collection("green", cid=11)
    directory.aliases["default", "live"] = "fabric"
    o = replace(options, maxWorkers=1)
    assert run(o, directory, api)["status"] == "SUCCESS"
    before = deepcopy(api.table("green"))

    def redirect_after_fabric(action, db, params):
        if action == "describe_collection" and params["collection_name"] == "green":
            directory.aliases["default", "live"] = "green"

    directory.before = redirect_after_fabric
    conflicted = run(o, directory, api)
    assert conflicted["status"] != "SUCCESS"
    assert "ALIAS_RETARGETED" not in conflicted["events"]
    assert api.table("green") == before
    directory.before = lambda *_: None
    assert run(o, directory, api)["events"] == {"ALIAS_RETARGETED": 1}


def test_new_field_layout_cannot_drop_a_struct_silently(options, raw):
    internal = {
        "field_id": 130,
        "name": "tiles",
        "type": 200,
        "fields": [
            {
                "field_id": 131,
                "name": "vector",
                "type": 106,
                "element_type": 101,
                "params": {"dim": 128, "max_capacity": 10},
            }
        ],
    }
    external = {
        "field_id": 130,
        "name": "tiles",
        "type": 22,
        "element_type": 201,
        "params": {"max_capacity": 10},
        "struct_fields": [{"field_id": 131, "name": "vector", "type": 101, "params": {"dim": 128}}],
    }
    first = model.definition({**raw, "struct_array_fields": [internal]}, "default", options)
    second = model.definition({**raw, "fields": [*raw["fields"], external]}, "default", options)
    assert model.digest(first) == model.digest(second)
    assert first["fields"][-1]["children"][0]["cardinality"] == "REPEATED"


def test_schema_field_order_change_does_not_collapse_distinct_topologies(options, raw, directory, api):
    assert run(options, directory, api)["status"] == "SUCCESS"
    previous = deepcopy(api.table())
    raw["fields"] = []
    rep = run(options, directory, api)
    assert rep["status"] != "SUCCESS" and api.table() == previous


def test_empty_or_invalid_index_response_never_clears_a_verified_definition(options, directory, api):
    directory.indexes["default", "fabric"] = indexes()
    assert run(options, directory, api)["status"] == "SUCCESS"
    previous = deepcopy(api.table())

    def malformed(action, db, params):
        if action == "describe_index":
            raise NotImplementedError("Unsupported response")

    directory.before = malformed
    r = run(options, directory, api)
    assert r["partial"] == 1 and api.table() == previous
    assert "UNSUPPORTED" in str(r["issues"])
    # Preserve the last verified observation as well as the scope's unsuccessful run status.
    with exclusive(options.statePath) as conn:
        assert conn.execute("SELECT status FROM scope").fetchone()[0] == "PARTIAL"
        assert conn.execute("SELECT run FROM asset").fetchone()[0] != r["runId"]


@pytest.mark.parametrize(
    "uri", ["https://host.invalid/db", "https://host.invalid/other?", "https://host.invalid\n"]
)
def test_database_identity_cannot_hide_in_a_uri_path(uri):
    with pytest.raises(Problem):
        Options.parse(dict(uri=uri, instance="local", service="test", statePath="journal.sqlite"))
