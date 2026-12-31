import json
from copy import deepcopy
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError
from om_milvus.publication import consume
from om_milvus.state import exclusive

from .fakes import collection


@pytest.mark.parametrize(
    "gap", ["filtered", "missing", "missing_twice", "failed", "legacy", "filtered_first"]
)
def test_retarget_waits_for_former_owner_readback(options, directory, api, gap):
    def run(o=options):
        return Engine(o, Catalog(api), factory=directory.factory).run()

    db = directory.databases["default"]
    db["green"] = collection("green", 22)
    directory.aliases["default", "live"] = "fabric"
    if gap == "filtered_first":
        directory.aliases.clear()
        run()
        directory.aliases["default", "live"] = "fabric"
        assert (
            run(replace(options, tableFilterPattern={"includes": ["^fabric$"]}))["status"] == "SUCCESS"
        )
    else:
        assert run()["events"] == {"ALIAS_CREATED": 1}
    before = deepcopy(api.table())
    green = deepcopy(api.table("green"))
    if gap == "legacy":
        with exclusive(options.statePath) as conn:
            conn.execute("DROP TABLE published_alias")
    original = db["fabric"]
    if gap.startswith("missing"):
        del db["fabric"]
        if gap == "missing_twice":
            directory.aliases.clear()
            assert run()["events"] == {}
    if gap == "failed":

        def fail(method, path, data):
            if method == "PATCH" and before["id"] in path:
                raise CatalogError("UNAVAILABLE")

        api.before = fail
    directory.aliases["default", "live"] = "green"
    chosen = (
        options
        if gap.startswith("missing") or gap == "failed"
        else replace(options, tableFilterPattern={"includes": ["^green$"]})
    )
    report = run(chosen)
    assert report["status"] != "SUCCESS"
    assert "ALIAS_RETARGETED" not in report["events"]
    assert api.table() == before and api.table("green") == green
    assert api.definition()["aliases"] == ["live"]
    assert not api.definition("green")["aliases"]
    db["fabric"] = original
    api.before = lambda *_: None
    recovered = run()
    assert recovered["status"] == "SUCCESS"
    assert recovered["events"] == {
        ("ALIAS_CREATED" if gap == "filtered_first" else "ALIAS_RETARGETED"): 1
    }
    assert not api.definition()["aliases"]
    assert api.definition("green")["aliases"] == ["live"]
    assert not run()["events"]


@pytest.mark.parametrize("failure", ["POST", "PATCH", "lineage", "interrupted"])
def test_unacknowledged_alias_publication_fences_filtered_transfer(
    options, directory, api, tmp_path, failure
):
    def sync(o=options):
        return Engine(o, Catalog(api), factory=directory.factory).run()

    directory.databases["default"]["green"] = collection("green", 22)
    if failure == "PATCH":
        assert sync()["status"] == "SUCCESS"
    directory.aliases["default", "live"] = "fabric"
    configured = options
    if failure == "lineage":
        path = tmp_path / "registry.json"
        path.write_text(
            json.dumps(
                {
                    "samples.default.default.fabric": [
                        {"path": ["tone"], "upstream": "unknown.db.src.thing"}
                    ]
                }
            )
        )
        configured = replace(options, enableLineage=True, registryPath=str(path))

    def lose(method, path, result):
        if (
            path.startswith("/tables")
            and result.get("name") == "fabric"
            and method in ("POST", "PATCH")
        ):
            if failure == "interrupted":
                raise KeyboardInterrupt
            if failure == method:
                raise CatalogError("UNAVAILABLE")

    api.after = lose
    if failure == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            sync(configured)
    else:
        assert sync(configured)["status"] != "SUCCESS"
    assert api.definition()["aliases"] == ["live"]
    api.after = lambda *_: None
    directory.aliases["default", "live"] = "green"
    filtered = replace(options, tableFilterPattern={"includes": ["^green$"]})
    blocked = sync(filtered)
    assert blocked["status"] != "SUCCESS"
    assert api.definition()["aliases"] == ["live"] and not api.definition("green")["aliases"]
    assert sync()["status"] == "SUCCESS"
    assert not api.definition()["aliases"] and api.definition("green")["aliases"] == ["live"]
    assert not sync()["events"]


@pytest.mark.parametrize("size", [2, 3])
@pytest.mark.parametrize(("workflow", "workers"), [(False, 1), (False, 2), (True, 1)])
def test_alias_rotation_preserves_one_owner_and_replays_once(
    options, directory, api, size, workflow, workers
):
    opts = replace(options, maxWorkers=workers)
    names = ["fabric", "green", "blue"][:size]
    aliases = ["live", "next", "preview"][:size]
    for i, name in enumerate(names):
        directory.databases["default"][name] = collection(name, 100 + i)
        directory.aliases["default", aliases[i]] = name
    directory.aliases["default", "unchanged"] = "fabric"

    def run():
        engine = Engine(opts, Catalog(api), factory=directory.factory, workflow=workflow)
        return consume(engine.stream(), engine.catalog.create) if workflow else engine.run()

    assert run()["events"] == {"ALIAS_CREATED": size + 1}
    api.table()["description"] = "Curated"
    api.table()["extension"]["other"] = "keep"
    ids = [api.table(name)["id"] for name in names]
    for i, alias in enumerate(aliases):
        directory.aliases["default", alias] = names[(i + 1) % size]
    observations = []

    def observe(method, path, result):
        if method == "PATCH":
            observations.append([a for n in names for a in api.definition(n)["aliases"]])

    api.after = observe
    result = run()
    assert result["status"] == "SUCCESS", result["issues"]
    assert result["succeeded"] == size
    assert result["events"] == {"ALIAS_RETARGETED": size}
    assert observations and all(
        len(row) == len(set(row)) and "unchanged" in row for row in observations
    )
    assert [api.table(name)["id"] for name in names] == ids
    assert api.table()["description"] == "Curated" and api.table()["extension"]["other"] == "keep"
    for i, name in enumerate(names):
        assert aliases[i - 1] in api.definition(name)["aliases"]
    writes = api.writes.copy()
    assert not run()["events"] and api.writes == writes
    directory.assert_closed()


@pytest.mark.parametrize(
    "fault",
    ["filtered", "missing", "recreated", "unknown", "readback", "interrupt", "released", "drift"],
)
def test_alias_rotation_does_not_release_an_unverified_claim(options, directory, api, fault):
    opts = replace(options, visibilityKey="principal", markDeletedTables=True, maxDeletesPerRun=2)

    def run(o=opts):
        return Engine(o, Catalog(api), factory=directory.factory).run()

    db = directory.databases["default"]
    db["green"] = collection("green", 22)
    directory.aliases.update({("default", "live"): "fabric", ("default", "next"): "green"})
    assert run()["status"] == "SUCCESS"
    directory.aliases.update({("default", "live"): "green", ("default", "next"): "fabric"})
    before = api.writes.copy()
    green = db["green"]
    original_id = api.table("green")["id"]
    if fault == "missing":
        del db["green"]
    if fault == "recreated":
        api.table("green")["id"] = "different-table"
    calls = 0

    def change(method, path, result):
        nonlocal calls
        if method == "GET" and path.startswith("/tables/name/") and result.get("name") == "green":
            calls += 1
            if fault == "unknown":
                definition = json.loads(result["extension"]["milvusDefinition"])
                del definition["aliases"]
                result["extension"]["milvusDefinition"] = json.dumps(definition)
            if fault == "drift" and calls == 2:
                directory.aliases["default", "new"] = "green"
        if len(api.writes) > len(before):
            if method == "PATCH" and (
                fault == "interrupt" or (fault == "released" and len(api.writes) == len(before) + 2)
            ):
                raise KeyboardInterrupt
            if fault == "readback" and method == "GET" and path.startswith("/tables/name/"):
                raise CatalogError("UNAVAILABLE")

    api.after = change
    if fault in {"interrupt", "released"}:
        with pytest.raises(KeyboardInterrupt):
            run()
    else:
        check = (
            replace(opts, tableFilterPattern={"includes": ["^fabric$"]})
            if fault == "filtered"
            else opts
        )
        result = run(check)
        assert result["status"] != "SUCCESS"
        assert result["events"] == {} and not result["deletion"]["deleted"]
    if fault in {"readback", "interrupt", "released"}:
        assert len(api.writes) == len(before) + (2 if fault == "released" else 1)
        with exclusive(opts.statePath) as conn:
            assert conn.execute("SELECT count(*) FROM published_alias").fetchone()[0] == 2
    else:
        assert api.writes == before
    assert "live" not in api.definition("green")["aliases"]
    assert "next" not in api.definition("fabric")["aliases"]
    api.after = lambda *_: None
    db["green"] = green
    api.table("green")["id"] = original_id
    directory.aliases.pop(("default", "new"), None)
    recovered = run()
    assert recovered["status"] == "SUCCESS", recovered["issues"]
    assert recovered["events"] == {"ALIAS_RETARGETED": 2}
    assert not run()["events"]


def test_alias_rotation_with_a_new_destination(options, directory, api):
    def run():
        return Engine(options, Catalog(api), factory=directory.factory).run()

    directory.aliases["default", "live"] = "fabric"
    assert run()["events"] == {"ALIAS_CREATED": 1}
    directory.databases["default"]["green"] = collection("green", 22)
    directory.aliases.update({("default", "live"): "green", ("default", "next"): "fabric"})
    result = run()
    assert result["status"] == "SUCCESS", result["issues"]
    assert result["events"] == {"ALIAS_RETARGETED": 1, "ALIAS_CREATED": 1}
    assert api.definition()["aliases"] == ["next"]
    assert api.definition("green")["aliases"] == ["live"]
    assert not run()["events"]
