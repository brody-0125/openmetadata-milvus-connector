from copy import deepcopy
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError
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
