from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.config import Problem
from om_milvus.engine import Engine
from om_milvus.state import Journal, exclusive

from .fakes import collection


def sync(o, directory, api, approved=()):
    rep = Engine(o, Catalog(api), factory=directory.factory, approved=approved).run()
    directory.assert_closed()
    assert not rep["openClients"]
    return rep


@pytest.fixture
def protected(options, directory, api):
    directory.databases["default"]["keeper"] = collection("keeper", cid=22)
    directory.databases["default"]["extra"] = collection("extra", cid=23)
    o = replace(options, markDeletedTables=True, maxDeletesPerRun=1, visibilityKey="catalog-reader-v2")
    assert sync(o, directory, api)["succeeded"] == 3
    return o


def deleted(api):
    return [path for method, path in api.calls if method == "DELETE"]


def test_enabled_soft_delete_requires_two_clean_runs_and_exact_explicit_approval(
    protected, directory, api
):
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    first = sync(protected, directory, api, [tid])
    assert first["deletion"]["deleted"] == 0 and not deleted(api)
    assert sync(protected, directory, api)["deletion"]["reason"] == "APPROVAL_REQUIRED"
    assert sync(protected, directory, api, ["wrong"])["deletion"]["deleted"] == 0
    assert sync(protected, directory, api, [tid, "unrelated"])["deletion"]["deleted"] == 0
    rep = sync(protected, directory, api, [tid])
    assert rep["deletion"]["deleted"] == 1 and rep["events"] == {"SOFT_DELETED": 1}
    assert deleted(api) == [f"/tables/{tid}?hardDelete=false&recursive=false"]
    assert sync(protected, directory, api, [tid])["deletion"]["deleted"] == 0
    assert len(deleted(api)) == 1 and directory.calls["has_collection"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"markDeletedTables": False},
        {"maxDeletesPerRun": 0},
        {"visibilityKey": ""},
        {"databaseFilterPattern": {"includes": [".*"]}},
        {"schemaFilterPattern": {"excludes": ["x"]}},
        {"tableFilterPattern": {"includes": [".*"]}},
    ],
)
def test_protected_scopes_never_delete(protected, directory, api, changes):
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    for _ in range(4):
        assert sync(replace(protected, **changes), directory, api, [tid])["deletion"]["deleted"] == 0
    assert not deleted(api)


def test_exceeding_a_cap_does_not_delete_a_subset(protected, directory, api):
    ids = [api.table()["id"], api.table("extra")["id"]]
    del directory.databases["default"]["fabric"]
    del directory.databases["default"]["extra"]
    sync(protected, directory, api)
    rep = sync(protected, directory, api, ids)
    assert rep["deletion"]["reason"] == "LIMIT" and rep["deletion"]["candidates"] == 2
    assert not deleted(api)


def test_empty_visibility_and_error_break_the_absence_streak(protected, directory, api):
    curr = directory.databases["default"]
    tid = api.table()["id"]
    del curr["fabric"]
    sync(protected, directory, api)
    directory.databases["default"] = {}
    rep = sync(protected, directory, api, [tid])
    assert rep["status"] != "SUCCESS"
    directory.databases["default"] = curr
    sync(protected, directory, api, [tid])
    assert not deleted(api)


def test_reappearance_restarts_count_and_a_new_role_invalidates_previous_observation(
    protected, directory, api
):
    tid = api.table()["id"]
    curr = directory.databases["default"]
    saved = curr.pop("fabric")
    sync(protected, directory, api, [tid])
    curr["fabric"] = saved
    sync(protected, directory, api, [tid])
    del curr["fabric"]
    sync(protected, directory, api, [tid])
    changed = replace(protected, visibilityKey="role-v3")
    sync(changed, directory, api, [tid])
    sync(changed, directory, api, [tid])
    assert not deleted(api)


def test_disappearance_from_listing_is_rechecked_individually(protected, directory, api):
    tid = api.table()["id"]
    curr = directory.databases["default"]
    saved = curr.pop("fabric")
    sync(protected, directory, api)

    def restore(action, db, params):
        if action == "has_collection":
            curr["fabric"] = saved

    directory.before = restore
    rep = sync(protected, directory, api, [tid])
    assert rep["issues"][0]["code"] == "REAPPEARED"
    assert not deleted(api)


def test_user_managed_table_is_not_claimed(options, directory, api):
    original = api.add(
        "tables", "samples.default.default.fabric", columns=[], extension={"other": "untouched"}
    )
    prior = deepcopy(original)
    rep = sync(options, directory, api)
    assert rep["issues"][0]["code"] == "UNMANAGED_TABLE"
    assert original == prior


def test_crash_before_verified_checkpoint_does_not_claim_success(options, directory, api, monkeypatch):
    def fail(*args):
        raise Problem("CHECKPOINT_INTERRUPTED", "state")

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "success", fail)
        failed = sync(options, directory, api)
    assert failed["status"] == "FAILED"
    created = deepcopy(api.table())
    with exclusive(options.statePath) as conn:
        assert conn.execute("SELECT count(*) FROM asset").fetchone()[0] == 0
    assert sync(options, directory, api)["status"] == "SUCCESS"
    assert api.table() == created


def test_connection_loss_after_creation_is_repaired_without_second_post(options, directory, api):
    def lose(method, path, result):
        if method == "POST" and path == "/tables":
            raise Problem("UNAVAILABLE", "catalog", retryable=True)

    api.after = lose
    rep = Engine(options, Catalog(api, attempts=3), factory=directory.factory).run()
    assert rep["status"] == "FAILED" and rep["catalogRetries"] == 0
    created = deepcopy(api.table())
    assert sync(options, directory, api)["status"] == "SUCCESS"
    assert api.writes.count(("POST", "/tables")) == 1
    assert api.table() == created


def test_exclusive_lock_released_after_interrupted_workflow(options, directory, api):
    engine = Engine(options, Catalog(api), factory=directory.factory, workflow=True)
    stream = engine.stream()
    assert next(stream).kind == "databases"
    rejected = sync(options, directory, api)
    assert rejected["issues"][0]["code"] == "RUN_IN_PROGRESS"
    assert not api.writes
    stream.close()
    assert sync(options, directory, api)["status"] == "SUCCESS"
    with exclusive(options.statePath) as conn:
        assert conn.execute("SELECT status FROM scope").fetchone()[0] == "SUCCESS"


def test_readback_is_required_and_stale_write_rejected(options, directory, api, raw):
    def strip(method, path, result):
        if method == "GET" and path.startswith("/tables/name/") and result:
            result["extension"] = {}

    api.after = strip
    rep = sync(options, directory, api)
    assert rep["issues"][0]["code"] == "TABLE_READBACK" and rep["partial"] == 1
    api.after = lambda *_: None
    assert sync(options, directory, api)["status"] == "SUCCESS"
    old = deepcopy(api.table())
    raw["properties"]["collection.ttl.seconds"] = "120"

    def concurrent(method, path, data):
        if method == "PATCH" and path.startswith("/tables/"):
            api.table()["description"] = "viewer edit"
            api.table()["version"] = 0.2

    api.before = concurrent
    rep = sync(options, directory, api)
    assert rep["issues"][0]["code"] == "HTTP_409"
    assert api.table()["description"] == "viewer edit"
    assert api.table()["extension"] == old["extension"]


@pytest.mark.parametrize("pattern", [{}, {"includes": [], "excludes": []}, {"includes": [".*"]}])
def test_even_explicit_empty_cli_filters_hold_deletion(protected, directory, api, pattern):
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    opts = replace(protected, tableFilterPattern=pattern)
    for _ in range(4):
        result = sync(opts, directory, api, [tid])
        assert result["deletion"]["reason"] == "SCOPE_UNCERTAIN"
    assert not deleted(api)


def test_all_preflights_share_one_reader_per_database(options, directory, api, monkeypatch):
    from .fakes import Connection

    o = replace(options, markDeletedTables=True, maxDeletesPerRun=4, visibilityKey="review")
    database = directory.databases["default"]
    for n in range(4):
        database[f"old_{n}"] = collection(f"old_{n}", cid=100 + n)
    assert sync(o, directory, api)["succeeded"] == 5
    approved = [api.table(f"old_{n}")["id"] for n in range(4)]
    for n in range(4):
        del database[f"old_{n}"]
    assert not sync(o, directory, api)["deletion"]["deleted"]
    checked = []
    original = Connection.has_collection

    def record(self, **params):
        assert not deleted(api)
        checked.append(self)
        return original(self, **params)

    monkeypatch.setattr(Connection, "has_collection", record)
    assert sync(o, directory, api, approved)["deletion"]["deleted"] == 4
    assert len(checked) == 4 and len(set(checked)) == 1
    assert checked[0].closed


def test_catalog_cooldown_does_not_count_as_a_clean_scan(protected, directory, api, monkeypatch):
    from types import SimpleNamespace

    from om_milvus.transport import decode_response

    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    assert sync(protected, directory, api)["deletion"]["deleted"] == 0

    def unavailable(method, path, data):
        assert method == "GET"
        decode_response(SimpleNamespace(status_code=503, headers={"Retry-After": "120"}))

    with monkeypatch.context() as patch:
        patch.setattr(api, "before", unavailable)
        patch.setattr("time.sleep", lambda _: None)
        catalog = Catalog(api, attempts=2)
        failed = Engine(protected, catalog, factory=directory.factory, approved=[tid]).run()
    assert failed["status"] == "FAILED"
    assert failed["catalogRetries"] == 0 and catalog.calls == 1
    assert failed["issues"][0]["code"] == "HTTP_503"
    assert sync(protected, directory, api, [tid])["deletion"]["deleted"] == 0
    assert not deleted(api)
