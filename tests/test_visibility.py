from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import IncompleteMetadata

from .fakes import collection


@pytest.mark.parametrize("empty", [False, True])
def test_visibility_loss_without_deletion_and_return(options, directory, api, empty):
    o = replace(options, includeAllDatabases=True, visibilityKey="principal")

    def sync(opts=o):
        return Engine(opts, Catalog(api), factory=directory.factory).run()

    directory.databases["other"] = {} if empty else {"green": collection("green", 22)}
    assert sync()["status"] == "SUCCESS"
    original = directory.databases.pop("other")
    writes = api.writes.copy()
    assert sync(replace(o, databaseFilterPattern={"includes": ["default"]}))["status"] == "SUCCESS"
    assert sync(replace(o, visibilityKey="new"))["status"] == "SUCCESS"
    report = sync()
    assert report["status"] == "PARTIAL" and report["unknownDatabases"] == ["other"]
    assert report["issues"][0]["code"] == "DATABASE_NOT_VISIBLE"
    assert report["deletion"]["deleted"] == 0 and api.writes == writes
    assert sync()["unknownDatabases"] == ["other"]
    directory.databases["other"] = original
    assert sync()["status"] == "SUCCESS"
    del directory.databases["other"]
    assert sync(replace(o, markDeletedTables=True))["unknownDatabases"] == ["other"]


def test_empty_and_filtered_discovery_do_not_advance_full_inventory(options, directory, api):
    o = replace(options, includeAllDatabases=True)
    directory.databases["temporary"] = {}
    first = replace(o, databaseFilterPattern={"includes": ["temporary"]})
    assert Engine(first, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    del directory.databases["temporary"]
    assert Engine(o, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    directory.databases.clear()
    report = Engine(o, Catalog(api), factory=directory.factory).run()
    assert report["unknownDatabases"] == ["default"] and report["status"] == "FAILED"
    assert not report["deletion"]["deleted"]


@pytest.mark.parametrize("key", ["databaseFilterPattern", "schemaFilterPattern", "tableFilterPattern"])
def test_inactive_patterns_do_not_bypass_visibility(options, directory, api, key):
    full = replace(options, includeAllDatabases=True, markDeletedTables=True, visibilityKey="id")
    directory.databases["second"] = {}
    assert Engine(full, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    directory.databases.pop("second")
    empty = replace(full, **{key: {"includes": [], "excludes": []}})
    result = Engine(empty, Catalog(api), factory=directory.factory).run()
    assert result["unknownDatabases"] == ["second"] and not result["deletion"]["deleted"]
    assert result["status"] != "SUCCESS"


def test_check_empty_inventory_and_scoped_error(options, directory):
    o = replace(options, includeAllDatabases=True)
    directory.databases.clear()
    with pytest.raises(IncompleteMetadata, match="EMPTY_DATABASE_INVENTORY"):
        Engine(o, None, factory=directory.factory).check()
    directory.databases["default"] = {}
    assert Engine(o, None, factory=directory.factory).check()["checks"][0]["collections"] == 0
    directory.databases["default"]["fabric"] = collection()

    def deny(action, db, params):
        if action == "list_indexes":
            raise PermissionError("private")

    directory.before = deny
    with pytest.raises(IncompleteMetadata, match="indexes/ACCESS_DENIED") as err:
        Engine(o, None, factory=directory.factory).check()
    assert "private" not in str(err.value)
    directory.assert_closed()
