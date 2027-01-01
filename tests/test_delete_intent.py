from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError
from om_milvus.state import exclusive

from .fakes import collection


@pytest.fixture
def removal(options, directory, api):
    o = replace(options, visibilityKey="principal", markDeletedTables=True, maxDeletesPerRun=1)
    directory.databases["default"]["keeper"] = collection("keeper", 921)

    def run(*ids):
        return Engine(o, Catalog(api), factory=directory.factory, approved=ids).run()

    run()
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    assert run(tid)["deletion"]["deleted"] == 0
    return o, tid, run


@pytest.mark.parametrize("where", ["response", "readback", "interruption"])
def test_matching_tombstone_recovered_once_without_replay(api, removal, where):
    opts, tid, run = removal

    def lose(method, path, data):
        if where == "response" and method == "DELETE":
            raise CatalogError("UNAVAILABLE")
        if where == "readback" and method == "GET" and path.startswith("/tables/" + tid + "?"):
            raise CatalogError("UNAVAILABLE")
        if where == "interruption" and method == "DELETE":
            raise KeyboardInterrupt

    api.after = lose
    if where == "interruption":
        with pytest.raises(KeyboardInterrupt):
            run(tid)
    else:
        assert run(tid)["status"] != "SUCCESS"
    assert api.table()["deleted"]
    with exclusive(opts.statePath) as conn:
        assert conn.execute("SELECT tid FROM pending_delete").fetchone()[0] == tid
    api.after = lambda *_: None
    result = run()
    assert result["events"] == {"SOFT_DELETED": 1}
    assert result["deletion"]["recovered"] == 1 and result["deletion"]["deleted"] == 0
    for _ in range(6):
        assert run(tid)["issues"] == []
    assert sum(m == "DELETE" for m, _ in api.writes) == 1
    with exclusive(opts.statePath) as conn:
        assert not conn.execute("SELECT 1 FROM asset WHERE tid=?", (tid,)).fetchone()
        assert not conn.execute("SELECT 1 FROM pending_delete").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='SOFT_DELETED'").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["service", "name", "checksum", "unknown", "id"])
def test_uncertain_tombstone_blocks_further_action(api, removal, change):
    opts, tid, run = removal

    def fail(method, path, data):
        if method == "DELETE":
            raise CatalogError("UNAVAILABLE")

    api.after = fail
    assert run(tid)["status"] != "SUCCESS"

    def damage(method, path, data):
        if method == "GET" and path.startswith("/tables/" + tid + "?"):
            if change == "name":
                data["fullyQualifiedName"] = "elsewhere"
            if change == "id":
                data["id"] = "not-the-approved-uuid"
            if change == "checksum":
                data["extension"]["milvusDefinition"] = data["extension"]["milvusDefinition"].replace(
                    '"format":1', '"format":1,"extra":1'
                )
            if change == "unknown":
                data.pop("deleted")

    if change == "service":
        api.objects["services/databaseServices", "samples"]["id"] = "new"
    api.after = damage
    assert run(tid)["status"] != "SUCCESS"
    assert sum(m == "DELETE" for m, _ in api.writes) == 1
    with exclusive(opts.statePath) as conn:
        assert conn.execute("SELECT tid FROM pending_delete").fetchone()[0] == tid
        assert conn.execute("SELECT tid FROM asset WHERE tid=?", (tid,)).fetchone()


def test_unapplied_delete_requires_fresh_absence_and_approval(api, removal):
    _, tid, run = removal

    def fail(method, path, data):
        if method == "DELETE":
            raise CatalogError("UNAVAILABLE")

    api.before = fail
    assert run(tid)["status"] != "SUCCESS"
    api.before = lambda *_: None
    assert run(tid)["deletion"]["reason"] == "DELETE_NOT_APPLIED"
    assert not run(tid)["deletion"]["deleted"]
    assert run()["deletion"]["reason"] == "APPROVAL_REQUIRED"
    assert not api.table()["deleted"]
    assert run(tid)["deletion"]["deleted"] == 1


def test_delete_recovery_precedes_alias_transfer(options, directory, api):
    o = replace(options, visibilityKey="principal", markDeletedTables=True, maxDeletesPerRun=1)
    directory.databases["default"]["green"] = collection("green", 22)
    directory.aliases["default", "live"] = "fabric"

    def run(*ids):
        return Engine(o, Catalog(api), factory=directory.factory, approved=ids).run()

    assert run()["events"] == {"ALIAS_CREATED": 1}
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    directory.aliases.clear()
    assert run(tid)["deletion"]["deleted"] == 0

    def lose(method, path, data):
        if method == "DELETE":
            raise CatalogError("UNAVAILABLE")

    api.after = lose
    assert run(tid)["status"] != "SUCCESS"
    assert api.table()["deleted"]
    api.after = lambda *_: None
    directory.aliases["default", "live"] = "green"
    report = run(tid)
    assert report["status"] == "SUCCESS"
    assert report["deletion"]["reason"] == "RECOVERED"
    assert report["events"] == {"SOFT_DELETED": 1, "ALIAS_RETARGETED": 1}
    assert api.definition("green")["aliases"] == ["live"]
    assert not run()["events"]
    assert sum(m == "DELETE" for m, _ in api.writes) == 1


def test_recovery_not_blocked_by_unrelated_source_failure(removal, directory, api):
    opts, tid, run = removal

    def lose(method, path, data):
        if method == "DELETE":
            raise CatalogError("UNAVAILABLE")

    api.after = lose
    assert run(tid)["status"] != "SUCCESS"
    api.after = lambda *_: None

    def deny(action, db, params):
        if action == "describe_collection":
            raise PermissionError("permission denied")

    directory.before = deny
    report = run(tid)
    assert report["status"] != "SUCCESS"
    assert report["events"] == {"SOFT_DELETED": 1}
    with exclusive(opts.statePath) as conn:
        assert not conn.execute("SELECT 1 FROM pending_delete").fetchone()
    directory.before = lambda *_: None
    assert not run(tid)["events"]
    assert sum(m == "DELETE" for m, _ in api.writes) == 1


@pytest.mark.parametrize("batch,retry_at", [(1, 1), (2, 1), (2, 2)])
def test_retried_tombstone_resets_other_absences(options, directory, api, batch, retry_at):
    opts = replace(options, visibilityKey="principal", markDeletedTables=True, maxDeletesPerRun=2)
    source = directory.databases["default"]
    source["keeper"] = collection("keeper", 921)
    source["later"] = collection("later", 922)
    earlier = ["fabric"]
    if batch == 2:
        source["second"] = collection("second", 923)
        earlier.append("second")

    def run(approved=()):
        return Engine(
            opts, Catalog(api, attempts=1), factory=directory.factory, approved=approved
        ).run()

    assert run()["status"] == "SUCCESS"
    reviewed = [api.table(name)["id"] for name in earlier]
    later = api.table("later")["id"]
    for name in earlier:
        del source[name]
    assert run()["deletion"]["candidates"] == 0
    del source["later"]  # Its first absence coincides with a retried readback.

    retried = False

    def unavailable_once(method, path, data):
        nonlocal retried
        if not retried and method == "GET" and path.startswith(f"/tables/{reviewed[retry_at - 1]}?"):
            retried = True
            raise CatalogError("HTTP_503", retryable=True)

    api.before = unavailable_once
    result = run(reviewed)
    assert result["catalogRetries"] == 1
    assert result["deletion"]["reason"] == "UNSTABLE_READS"
    assert result["deletion"]["deleted"] == retry_at
    assert result["events"] == {"SOFT_DELETED": retry_at}
    with exclusive(opts.statePath) as conn:
        assert not conn.execute("SELECT 1 FROM pending_delete").fetchone()
        assert not conn.execute("SELECT 1 FROM asset WHERE missing <> 0").fetchone()

    assert run()["deletion"]["candidates"] == 0
    remaining = [*reviewed[retry_at:], later]
    assert run(remaining)["deletion"]["deleted"] == len(remaining)
    deletes = [path.split("?")[0] for method, path in api.writes if method == "DELETE"]
    assert sorted(deletes) == sorted(f"/tables/{tid}" for tid in [*reviewed, later])
