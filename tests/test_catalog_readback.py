from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from om_milvus.catalog import DEFINITION, Catalog, previous
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError
from om_milvus.model import compact
from om_milvus.publication import consume
from om_milvus.state import exclusive
from om_milvus.transport import decode_response

from .fakes import Connection, dense, field


@pytest.mark.parametrize(
    "version, valid",
    [(1, True), (True, False), (1.0, False), ("1", False), (99, False), (False, False), (None, False)],
)
def test_sync_and_recovery_require_integer_format(options, api, directory, version, valid):
    def run():
        return Engine(options, Catalog(api), factory=directory.factory).run()

    first = run()
    assert first["status"] == "SUCCESS"
    stored = compact({**api.definition(), "format": version})
    api.table()["extension"][DEFINITION] = stored
    api.calls.clear()

    result = run()
    with exclusive(options.statePath) as conn:
        checkpoint = conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()[0]
    assert not api.writes
    assert api.table()["extension"][DEFINITION] == stored
    # Recovery reads only the extension of a soft-deleted table.
    row = {"deleted": True, "extension": {DEFINITION: stored}}
    if valid:
        assert result["status"] == "SUCCESS" and checkpoint == result["runId"]
        assert (
            previous(row, options.instance, "default", "fabric", allow_deleted=True) == api.definition()
        )
    else:
        assert result["status"] == "FAILED" and checkpoint == first["runId"]
        assert result["issues"][0]["code"] == "UNMANAGED_TABLE"
        with pytest.raises(CatalogError, match="ownership/UNMANAGED_TABLE"):
            previous(row, options.instance, "default", "fabric", allow_deleted=True)


@pytest.mark.parametrize(
    ("field", "pair"),
    [
        ('"format":1', '"format":2,"format":1'),
        ('"format":1', '"format":1,"format":2'),
        ('"dimension":1536', r'"dimension":1024,"dimen\u0073ion":1536'),
        ('"dimension":1536', '"dimension":1536,"dimension":1536'),
    ],
)
def test_duplicate_definition_preserves_checkpoint_until_corrected(
    options, api, directory, field, pair
):
    def run():
        return Engine(options, Catalog(api), factory=directory.factory).run()

    first = run()
    assert first["status"] == "SUCCESS"
    ext = api.table()["extension"]
    original = ext[DEFINITION]
    assert original.count(field) == 1
    ext[DEFINITION] = damaged = original.replace(field, pair)
    api.calls.clear()

    failed = run()
    assert failed["status"] == "FAILED"
    assert failed["issues"][0]["code"] == "UNMANAGED_TABLE"
    assert not api.writes
    assert api.table()["extension"][DEFINITION] == damaged
    with exclusive(options.statePath) as conn:
        assert conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()[0] == first["runId"]

    tombstone = {"deleted": True, "extension": {DEFINITION: damaged}}
    with pytest.raises(CatalogError, match="ownership/UNMANAGED_TABLE"):
        previous(tombstone, options.instance, "default", "fabric", allow_deleted=True)

    ext[DEFINITION] = original
    retry = run()
    assert retry["status"] == "SUCCESS"
    assert not api.writes
    with exclusive(options.statePath) as conn:
        assert conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()[0] == retry["runId"]


@pytest.mark.parametrize(
    "lost", ["description", "tags", "owners", "displayName", "extension", "table_tags", None]
)
def test_preserved_annotations_checked_before_checkpoint(options, api, directory, raw, lost):
    raw["fields"].append(
        field("tiles", 301, 22, element_type=201, struct_fields=[dense("patch", 302, 64)])
    )
    first = Engine(options, Catalog(api), factory=directory.factory).run()
    assert first["status"] == "SUCCESS"
    api.table()["tags"] = [{"tagFQN": "Manual.Table"}]
    current = api.table()["columns"][-1]["children"][0]
    current.update(
        description="Curated",
        displayName="Reviewed",
        owners=[{"id": "user"}],
        extension={"reviewed": True},
        tags=[{"tagFQN": "Manual.A"}, {"tagFQN": "Manual.B"}],
    )
    raw["fields"].append(field("added", 303, 5))

    def after(method, path, result):
        if method == "PATCH" and path.startswith("/tables/"):
            saved = api.table()["columns"][-2]["children"][0]
            assert saved["description"] == "Curated"
            saved["tags"].reverse()
            saved["tags"][0]["href"] = "server-generated"
            saved["owners"][0]["name"] = "Enriched"
            if lost == "table_tags":
                api.table().pop("tags")
            elif lost:
                saved.pop(lost)

    api.after = after
    report = Engine(options, Catalog(api), factory=directory.factory).run()
    with exclusive(options.statePath) as conn:
        checkpoint = conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()[0]
    if lost is None:
        assert report["status"] == "SUCCESS" and checkpoint == report["runId"]
    else:
        assert report["status"] == "PARTIAL" and report["issues"][0]["code"] == "TABLE_READBACK"
        assert checkpoint == first["runId"] and not report["deletion"]["deleted"]


@pytest.mark.parametrize("location", ["table", "child"])
@pytest.mark.parametrize(
    "before, returned, preserved",
    [
        (True, 1, False),
        (0, False, False),
        ({"flags": [False]}, {"flags": [0.0]}, False),
        ([{"value": 1}], [{"value": True}], False),
        ([True, False], [False, True], False),
        ({"n": 1, "flags": [True]}, {"flags": [True], "n": 1.0}, True),
    ],
)
def test_extension_readback_respects_json_types(
    options, api, directory, raw, location, before, returned, preserved
):
    raw["fields"].append(
        field("tiles", 301, 22, element_type=201, struct_fields=[dense("patch", 302, 64)])
    )
    first = Engine(options, Catalog(api), factory=directory.factory).run()
    assert first["status"] == "SUCCESS"

    def extension():
        table = api.table()
        if location == "table":
            return table["extension"]
        tiles = next(column for column in table["columns"] if column["name"] == "tiles")
        return tiles["children"][0].setdefault("extension", {})

    extension()["reviewed"] = before
    raw["fields"].append(field("added", 303, 5))

    def after(method, path, result):
        if method == "PATCH" and path.startswith("/tables/"):
            extension().update(reviewed=returned, enriched="server")

    api.after = after
    report = Engine(options, Catalog(api), factory=directory.factory).run()
    assert extension()["enriched"] == "server"
    with exclusive(options.statePath) as conn:
        checkpoint = conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()[0]
    if preserved:
        assert report["status"] == "SUCCESS" and checkpoint == report["runId"]
    else:
        assert report["status"] == "PARTIAL" and report["issues"][0]["code"] == "TABLE_READBACK"
        assert checkpoint == first["runId"] and not report["deletion"]["deleted"]


@pytest.mark.parametrize("kind", ["tables", "databaseSchemas", "databases"])
@pytest.mark.parametrize("fault", ["no_body", "no_id", "wrong_name"])
def test_malformed_get_cannot_trigger_creation(options, api, directory, kind, fault):
    assert Engine(options, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    api.calls.clear()

    def damage(method, path, result):
        if method == "GET" and path.startswith(f"/{kind}/name/"):
            if fault == "no_body":
                result.clear()
                result.update(decode_response(SimpleNamespace(status_code=204, content=b"")))
            if fault == "no_id":
                del result["id"]
            if fault == "wrong_name":
                result["fullyQualifiedName"] = "unrelated"

    api.after = damage
    report = Engine(options, Catalog(api), factory=directory.factory).run()
    assert report["status"] != "SUCCESS"
    assert report["issues"][0]["code"] in {"BAD_RESPONSE", "INVALID_ENTITY"}
    assert not api.writes


@pytest.mark.parametrize("damage", ["drop", "nested", "duplicate", "nested_duplicate"])
def test_incomplete_column_lookup_cannot_replace_curated_metadata(options, directory, api, raw, damage):
    raw["fields"].append(
        field(
            "tiles",
            301,
            22,
            element_type=201,
            struct_fields=[dense("patch", 302, 64), field("seq", 303, 5)],
        )
    )

    def run():
        return Engine(options, Catalog(api), factory=directory.factory).run()

    first = run()
    assert first["status"] == "SUCCESS"
    api.table()["columns"][0]["description"] = "manual"
    api.table()["columns"][-1]["children"][0]["description"] = "manual nested"
    api.calls.clear()

    def damage_once(method, path, result):
        if method == "GET" and path.startswith("/tables/name/"):
            columns = result["columns"]
            if damage.startswith("nested"):
                columns = columns[-1]["children"]
            if damage.endswith("duplicate"):
                columns[0] = columns[1]
            else:
                columns.pop(0)
            api.after = lambda *_: None

    api.after = damage_once
    report = run()
    assert not api.writes and report["status"] != "SUCCESS"
    assert report["issues"][0]["code"] == "INCOMPLETE_CATALOG_COLUMNS"
    with exclusive(options.statePath) as conn:
        assert conn.execute("SELECT run FROM asset").fetchone()[0] == first["runId"]
    assert api.table()["columns"][0]["description"] == "manual"
    assert api.table()["columns"][-1]["children"][0]["description"] == "manual nested"
    assert run()["status"] == "SUCCESS"


@pytest.mark.parametrize("malformed", [None, {}, [], {"name": "other", "database.replica.number": 99}])
def test_invalid_database_identity_never_wipes_properties(
    options, directory, api, monkeypatch, malformed
):
    o = replace(options, visibilityKey="visibility", markDeletedTables=True)
    directory.properties["default"] = {"database.replica.number": 2}

    def sync():
        return Engine(o, Catalog(api), factory=directory.factory).run()

    assert sync()["status"] == "SUCCESS"
    prior = deepcopy(api.objects["databases", "samples.default"])
    monkeypatch.setattr(Connection, "describe_database", lambda *a, **kw: malformed)
    report = sync()
    assert report["warningCodes"] == {"DATABASE_PROPERTIES_INVALID_IDENTITY": 1}
    assert report["deletion"]["reason"] == "UNSTABLE_READS"
    assert api.objects["databases", "samples.default"] == prior


def test_retry_after_does_not_trigger_immediate_catalog_retry():
    from om_milvus.errors import CatalogError

    resp = SimpleNamespace(status_code=429, headers={"Retry-After": "120"})
    with pytest.raises(CatalogError, match="HTTP_429") as err:
        decode_response(resp)
    assert not err.value.retryable


@pytest.mark.parametrize("workflow", [False, True])
@pytest.mark.parametrize("stored", [None, "", "Changed", "Loom index"])
def test_table_description_checked_on_create(options, api, directory, raw, workflow, stored):
    raw["description"] = "Loom index"
    opts = replace(options, includeDescriptions=True)

    def after(method, path, result):
        if method == "POST" and path == "/tables":
            assert api.table()["description"] == "Loom index"
            if stored is None:
                api.table().pop("description")
            else:
                api.table()["description"] = stored

    api.after = after
    engine = Engine(opts, Catalog(api), factory=directory.factory, workflow=workflow)
    report = consume(engine.stream(), engine.catalog.create) if workflow else engine.run()
    with exclusive(opts.statePath) as conn:
        row = conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()
    assert api.writes.count(("POST", "/tables")) == 1
    if stored == "Loom index":
        assert report["status"] == "SUCCESS"
        assert row[0] == report["runId"]
    else:
        assert report["status"] == "PARTIAL"
        assert report["issues"][0]["code"] == "TABLE_READBACK"
        assert row is None
