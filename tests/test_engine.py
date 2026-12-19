from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from om_milvus.catalog import Catalog
from om_milvus.config import Problem
from om_milvus.discovery import Meter, Reader
from om_milvus.engine import Engine
from om_milvus.model import compact

from .fakes import collection, dense, field, indexes


def execute(o, directory, api, **changes):
    rep = Engine(replace(o, **changes), Catalog(api), factory=directory.factory).run()
    assert rep["discovered"] == sum(rep[k] for k in ("excluded", "succeeded", "partial", "failed"))
    assert rep["openClients"] == 0
    directory.assert_closed()
    return rep


def observation(o):
    with sqlite3.connect(o.statePath) as conn:
        value = conn.execute("SELECT observed FROM asset WHERE name='fabric'").fetchone()[0]
    return json.loads(value)


def test_connection_skips_empty_db_and_does_not_write(options, directory, api):
    directory.databases["empty"] = {}
    o = replace(options, includeAllDatabases=True)
    result = Engine(o, Catalog(api), factory=directory.factory).check()
    assert result["checks"] == [
        {"database": "default", "collections": 1, "detail": "OK"},
        {"database": "empty", "collections": 0, "detail": "SKIPPED_EMPTY_OR_FILTERED"},
    ]
    assert not Path(o.statePath).exists()
    assert not api.calls
    directory.assert_closed()


def test_same_name_different_databases_and_excluded_detail(options, directory, api):
    second = collection(cid=9007199254741001)
    second["fields"][2] = dense(dim=96)
    directory.databases["other"] = {"fabric": second, "ignored": collection("ignored", cid=210)}
    directory.databases["excluded"] = {"secret": collection("secret", cid=212)}
    rep = execute(
        options,
        directory,
        api,
        includeAllDatabases=True,
        useFqnForFiltering=True,
        databaseFilterPattern={"excludes": [r"\.excluded$"]},
        tableFilterPattern={"includes": [r"^samples\."], "excludes": [r"\.ignored$"]},
    )
    assert rep["status"] == "SUCCESS" and rep["discovered"] == 3 and rep["excluded"] == 1
    first = api.definition()
    second = api.definition(db="other")
    assert first["id"] != second["id"]
    assert first["fields"][2]["dimension"] == 1536 and second["fields"][2]["dimension"] == 96
    assert set(directory.detail) == {("default", "fabric"), ("other", "fabric")}


def test_partial_db_isolation(options, directory, api):
    directory.databases["unavailable"] = {}
    directory.databases["working"] = {"next": collection("next", cid=101)}

    def fail(action, db, kwargs):
        if action == "list_collections" and db == "unavailable":
            raise PermissionError("permission denied")

    directory.before = fail
    rep = execute(options, directory, api, includeAllDatabases=True, markDeletedTables=True)
    assert rep["status"] == "PARTIAL" and rep["succeeded"] == 2
    assert rep["unknownDatabases"] == ["unavailable"]
    assert rep["issues"][0]["code"] == "ACCESS_DENIED"
    assert rep["deletion"]["deleted"] == 0


def test_idempotent_rerun_does_not_touch_operator_metadata(options, directory, api):
    assert execute(options, directory, api)["status"] == "SUCCESS"
    row = api.table()
    row.update(
        description="Archived work",
        displayName="Our label",
        owners=[{"id": "user"}],
        tags=[{"tagFQN": "Manual.Review"}],
    )
    row["extension"]["notes"] = "hand edited"
    row["columns"][0].update(description="Primary identifier", tags=[{"tagFQN": "Reviewed"}])
    snapshot = deepcopy(row)
    writes = len(api.writes)
    assert execute(options, directory, api)["status"] == "SUCCESS"
    assert len(api.writes) == writes and row == snapshot
    raw = directory.databases["default"]["fabric"]
    raw["fields"].append(field("part", 107, 4, is_partition_key=True))
    raw["fields"].append(field("ordinal", 108, 5, is_clustering_key=True))
    assert execute(options, directory, api)["status"] == "SUCCESS"
    assert row["extension"]["notes"] == "hand edited"
    assert row["columns"][0] == snapshot["columns"][0]
    for k in ("description", "displayName", "tags", "owners", "id"):
        assert row[k] == snapshot[k]
    assert api.definition()["fields"][-2]["partitionKey"] is True
    assert api.definition()["fields"][-1]["clusteringKey"] is True


def test_metadata_only_guard(options, directory, api):
    rep = execute(
        options,
        directory,
        api,
        includeStatistics=True,
        includeLoadState=True,
        includePartitionDetails=True,
    )
    assert rep["status"] == "SUCCESS"
    assert set(directory.calls) == {
        "connect",
        "close",
        "get_server_version",
        "describe_database",
        "list_collections",
        "describe_collection",
        "list_indexes",
        "list_aliases",
        "list_partitions",
        "get_collection_stats",
        "get_load_state",
    }
    with Reader(options, "default", Meter(), directory.factory) as r:
        for method in (
            "query",
            "search",
            "load_collection",
            "flush",
            "release_collection",
            "drop_collection",
        ):
            with pytest.raises(Problem, match="FORBIDDEN_OPERATION"):
                r.call(method)


def test_stats_and_index_build_state_never_version_structural_data(options, directory, api):
    idx = directory.indexes["default", "fabric"] = indexes()
    idx["tone_idx"].update(state="InProgress", indexed_rows=4, total_rows=12, pending_index_rows=8)
    o = replace(options, includeStatistics=True, includeLoadState=True)
    assert execute(o, directory, api)["status"] == "SUCCESS"
    before = observation(o)
    assert before["statistics"]["entityCount"] == 7 and before["statistics"]["vectorCount"] is None
    assert before["indexStates"]["tone_idx"]["pending_index_rows"] == 8
    assert before["indexStates"]["tone_idx"]["indexed_rows"] == 4
    assert before["loadState"] == "NotLoad"
    snapshot = deepcopy(api.table())
    directory.count = None
    directory.load_state = "Loaded"
    idx["tone_idx"].update(state="Finished", indexed_rows=12, pending_index_rows=0)
    assert execute(o, directory, api)["status"] == "SUCCESS"
    after = observation(o)
    assert after["statistics"]["entityCount"] is None
    assert after["indexStates"]["tone_idx"]["status"] == "Finished"
    assert after["loadState"] == "Loaded"
    assert api.table() == snapshot


def test_sparse_metadata_can_be_safely_omitted(options, directory, api):
    directory.indexes["default", "fabric"] = indexes()
    directory.partitions = ["p0", "p1", "p2"]
    o = replace(options, includePartitionDetails=True, maxPartitionsPerCollection=2)
    assert execute(o, directory, api)["status"] == "SUCCESS"
    saved = deepcopy(api.definition())
    assert saved["partitionDetails"] == {
        "total": 3,
        "collected": 2,
        "omitted": 1,
        "names": ["p0", "p1"],
    }
    directory.databases["default"]["fabric"]["functions"] = []
    directory.indexes.clear()
    directory.partitions = []
    assert (
        execute(
            o, directory, api, includeFunctions=False, includeIndexes=False, includePartitions=False
        )["status"]
        == "SUCCESS"
    )
    assert api.definition() == saved
    assert execute(o, directory, api)["status"] == "SUCCESS"
    assert api.definition()["indexes"] == [] and api.definition()["functions"] == []
    assert api.definition()["partitionDetails"]["total"] == 0


def test_optional_metadata_failure_preserves_last_verified_definition(options, directory, api):
    directory.indexes["default", "fabric"] = indexes()
    assert execute(options, directory, api)["status"] == "SUCCESS"
    prior = deepcopy(api.table())

    def deny(action, db, kwargs):
        if action == "describe_index":
            raise PermissionError("permission denied")

    directory.before = deny
    rep = execute(options, directory, api)
    assert rep["status"] == "PARTIAL" and rep["partial"] == 1
    assert rep["sourceRetries"] == 0 and rep["deletion"]["deleted"] == 0
    assert api.table() == prior


def test_index_permutation_is_semantically_irrelevant(options, directory, api):
    directory.indexes["default", "fabric"] = indexes()
    assert execute(options, directory, api)["status"] == "SUCCESS"
    snapshot = deepcopy(api.table())
    directory.indexes["default", "fabric"] = dict(reversed(list(indexes().items())))
    assert execute(options, directory, api)["status"] == "SUCCESS"
    assert api.table() == snapshot


def test_unknown_type_is_visible(options, directory, api, raw):
    raw["fields"].append(field("mystery", 110, 34567))
    rep = execute(options, directory, api)
    assert rep["status"] == "SUCCESS" and rep["warningCodes"] == {"UNKNOWN_FIELD_TYPE": 1}
    assert api.table()["columns"][-1]["dataType"] == "UNKNOWN"
    assert api.definition()["fields"][-1]["type"] == "34567"


def test_definition_limits_trim_optional_details_and_block_required_loss(options, directory, api):
    directory.partitions = ["part_" + str(i) for i in range(200)]
    o = replace(options, includePartitionDetails=True)
    assert execute(o, directory, api)["status"] == "SUCCESS"
    bound = len(compact(api.definition()).encode()) - 200
    report = execute(o, directory, api, maxDefinitionBytes=bound)
    assert report["warningCodes"] == {"PARTITIONS_OMITTED": 1}
    assert api.definition()["partitionDetails"]["omitted"] == 200
    snapshot = deepcopy(api.table())
    report = execute(o, directory, api, maxDefinitionBytes=256)
    assert report["partial"] == 1 and report["issues"][0]["code"] == "DEFINITION_LIMIT"
    assert api.table() == snapshot


def test_ambiguous_topology_is_not_written(options, directory, api, raw):
    def change(action, db, params):
        if action == "describe_collection":
            raw["collection_id"] += 1

    directory.before = change
    report = execute(options, directory, api)
    assert report["partial"] == 1 and report["issues"][0]["code"] == "COLLECTION_CHANGED"
    assert directory.calls["describe_collection"] == 4
    assert ("POST", "/tables") not in api.writes


def test_fresh_identity_is_never_merged_into_old_catalog_table(options, directory, api, raw):
    assert execute(options, directory, api)["status"] == "SUCCESS"
    prior = deepcopy(api.table())
    raw["collection_id"] += 1
    report = execute(options, directory, api)
    assert report["failed"] == 1 and report["issues"][0]["code"] == "COLLECTION_RECREATED"
    assert api.table() == prior


def test_rename_and_field_replacement_are_observable(options, directory, api, raw):
    assert execute(options, directory, api)["status"] == "SUCCESS"
    raw["fields"][2]["field_id"] = 301
    assert execute(options, directory, api)["events"] == {"FIELD_RECREATED": 1}
    raw["collection_name"] = "newname"
    directory.databases["default"] = {"newname": raw}
    r = execute(options, directory, api, markDeletedTables=True)
    assert r["events"] == {"RENAME_CANDIDATE": 1} and not r["deletion"]["deleted"]
    assert api.table()["id"] != api.table("newname")["id"]


def test_alias_retarget_is_one_event_and_never_a_new_table(options, directory, api):
    directory.databases["default"]["green"] = collection("green", 102)
    directory.aliases["default", "current"] = "fabric"
    assert execute(options, directory, api)["events"] == {"ALIAS_CREATED": 1}
    directory.aliases["default", "current"] = "green"
    rep = execute(options, directory, api)
    assert rep["events"] == {"ALIAS_RETARGETED": 1} and rep["succeeded"] == 2
    assert api.definition("green")["aliases"] == ["current"]
    assert not api.definition()["aliases"]
    assert api.writes.count(("POST", "/tables")) == 2
    directory.aliases.clear()
    assert execute(options, directory, api)["events"] == {"ALIAS_REMOVED": 1}


def test_database_properties_are_preserved_on_read_failure(options, directory, api):
    directory.properties["default"] = {"database.replica.number": 2}
    assert execute(options, directory, api)["status"] == "SUCCESS"
    prior = deepcopy(api.objects["databases", "samples.default"])

    def fail(action, db, kwargs):
        if action == "describe_database":
            raise PermissionError("permission denied")

    directory.before = fail
    r = execute(options, directory, api)
    assert r["succeeded"] == 1 and r["warningCodes"]["DATABASE_PROPERTIES_ACCESS_DENIED"] == 1
    assert api.objects["databases", "samples.default"] == prior


def test_accounting_does_not_double_count_warnings(options, directory, api):
    directory.databases["default"] = {f"c{i}": collection(f"c{i}", 100 + i) for i in range(10)}
    directory.databases["default"]["c1"]["fields"].append(field("other", 124, 2055))

    def fail(action, db, kwargs):
        name = kwargs.get("collection_name")
        if (name, action) in {("c6", "list_indexes"), ("c7", "describe_collection")}:
            raise PermissionError("permission denied")

    directory.before = fail
    r = execute(options, directory, api, tableFilterPattern={"excludes": ["^c[89]$"]})
    assert r["status"] == "PARTIAL"
    assert [r[k] for k in ("discovered", "excluded", "succeeded", "partial", "failed")] == [
        10,
        2,
        6,
        1,
        1,
    ]
    assert r["warningCodes"] == {"UNKNOWN_FIELD_TYPE": 1, "indexes/ACCESS_DENIED": 1}
    assert r["warnings"] == sum(r["warningCodes"].values())


def test_transient_and_permanent_errors_have_distinct_retry_budgets(
    options, directory, api, monkeypatch
):
    monkeypatch.setattr("time.sleep", lambda _: None)

    def fail(action, db, kwargs):
        if action == "list_collections" and directory.calls[action] < 3:
            raise TimeoutError("temporary")

    directory.before = fail
    rep = execute(options, directory, api, maxRetries=2)
    assert rep["status"] == "SUCCESS" and rep["sourceRetries"] == 2

    def denied(action, db, kwargs):
        if action == "get_server_version":
            raise PermissionError("PERMISSION_DENIED")

    directory.before = denied
    rep = execute(options, directory, api, maxRetries=3)
    assert rep["status"] == "FAILED" and rep["sourceRetries"] == 0
    assert rep["issues"][0]["code"] == "ACCESS_DENIED"


def test_source_marker_never_reaches_reporting_catalog_or_journal(options, directory, api, raw, caplog):
    marker = "SYNTHETIC_DISALLOWED_MARKER"
    raw["functions"][0]["params"] = {"credential": marker}
    raw["fields"][0]["description"] = marker
    raw["properties"]["arbitrary"] = marker
    assert execute(options, directory, api)["status"] == "SUCCESS"

    def fail(action, db, kwargs):
        if action == "list_collections":
            raise ValueError(marker)

    directory.before = fail
    rep = execute(options, directory, api)
    assert rep["status"] == "FAILED"
    assert marker not in compact(rep) + repr(api.objects) + caplog.text
    assert marker.encode() not in Path(options.statePath).read_bytes()


@pytest.mark.parametrize(
    ("enabled", "changed", "held"),
    [(False, "count", False), (True, "count", True), (False, "identity", True), (False, "field", True)],
)
def test_check_only_fences_partition_count_when_enabled(options, directory, raw, enabled, changed, held):
    raw["num_partitions"] = 1

    def change(action, db, kwargs):
        if action == "describe_collection" and directory.calls[action] == 2:
            if changed == "count":
                raw["num_partitions"] = 2
            elif changed == "identity":
                raw["collection_id"] += 1
            else:
                raw["fields"][2]["params"]["dim"] = 96

    directory.before = change
    engine = Engine(
        replace(options, includePartitions=enabled, maxConsistencyRetries=0),
        None,
        factory=directory.factory,
    )
    if held:
        with pytest.raises(Problem, match="COLLECTION_CHANGED"):
            engine.check()
    else:
        assert engine.check()["checks"][0]["detail"] == "OK"
        assert not directory.calls["list_partitions"]


def test_disabled_partition_scan_preserves_catalog_count_and_details(options, directory, raw, api):
    raw["num_partitions"] = 1
    directory.partitions = ["first"]
    o = replace(options, includePartitionDetails=True, maxConsistencyRetries=0)
    assert execute(o, directory, api)["status"] == "SUCCESS"
    saved = deepcopy(api.definition())
    listed = directory.calls["list_partitions"]
    next_describe = directory.calls["describe_collection"] + 2

    def add_partition(action, db, kwargs):
        if action == "describe_collection" and directory.calls[action] == next_describe:
            raw["num_partitions"] = 2
            directory.partitions.append("second")

    directory.before = add_partition
    assert execute(o, directory, api, includePartitions=False)["status"] == "SUCCESS"
    assert directory.calls["list_partitions"] == listed
    assert api.definition()["num_partitions"] == saved["num_partitions"] == 1
    assert api.definition()["partitionDetails"] == saved["partitionDetails"]
