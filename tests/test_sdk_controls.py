import importlib.util

import pytest

from om_milvus.errors import CatalogError, ConfigurationError

from .fakes import field

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("metadata") is None, reason="Requires ingestion SDK"
)


@pytest.fixture
def workflow(tmp_path, directory, monkeypatch):
    from .sdk_support import config

    monkeypatch.setattr("pymilvus.MilvusClient", directory.factory)
    return config(tmp_path)


@pytest.mark.parametrize(
    ("flag", "value", "code"),
    [
        ("includeTables", False, "REQUIRES_INCLUDE_TABLES"),
        ("includeCustomProperties", False, "REQUIRES_INCLUDE_CUSTOM_PROPERTIES"),
        ("includeCustomProperties", None, "REQUIRES_INCLUDE_CUSTOM_PROPERTIES"),
    ],
)
def test_required_scopes_rejected_before_io(workflow, directory, api, flag, value, code):
    from .sdk_support import source

    cfg = workflow["source"]["sourceConfig"]["config"]
    if value is None:
        cfg.pop(flag)
    else:
        cfg[flag] = value
    with pytest.raises(ConfigurationError, match=code):
        source(workflow, api)
    assert not api.calls and not directory.connections


@pytest.mark.parametrize("enabled", [True, False, None])
def test_tag_controls_on_create_and_update(workflow, directory, api, enabled):
    from .sdk_support import collect, source

    cfg = workflow["source"]["sourceConfig"]["config"]
    if enabled is None:
        cfg.pop("includeTags")
        cfg.pop("includeTables")
    else:
        cfg["includeTags"] = enabled
    assert collect(source(workflow, api), api)["status"] == "SUCCESS"
    assert len(api.table().get("tags", [])) == (0 if enabled is False else 3)
    manual = [{"tagFQN": "Manual.Owner", "labelType": "Manual"}]
    api.table()["tags"] = manual
    cfg["includeTags"] = False
    directory.databases["default"]["fabric"]["fields"].append(field("added", 109, 5))
    assert collect(source(workflow, api), api)["status"] == "SUCCESS"
    assert api.table()["tags"] == manual
    assert api.table()["columns"][-1]["name"] == "added"
    directory.assert_closed()


def test_workflow_prepare_checks_ownership(workflow, api):
    from .sdk_support import source

    api.objects["services/databaseServices", "samples"]["connection"] = None
    with pytest.raises(CatalogError, match="SERVICE_OWNERSHIP"):
        source(workflow, api).prepare()
    assert not api.writes


@pytest.mark.parametrize("kind", ["table", "schema", "database"])
@pytest.mark.parametrize(
    "pattern",
    [
        {"includes": ["loom_"]},
        {"includes": ["^loom_A$"]},
        {"excludes": ["^loom_B$"]},
        {"includes": ["loom_"], "excludes": ["loom_b"]},
    ],
)
def test_sdk_filter_semantics(workflow, api, kind, pattern):
    from metadata.generated.schema.type.filterPattern import FilterPattern
    from metadata.utils import filters

    from .sdk_support import source

    cfg = workflow["source"]["sourceConfig"]["config"]
    cfg[kind + "FilterPattern"] = pattern
    opts = source(workflow, api).options
    for name in ["archive_loom_A", "LOOM_A", "loom_A", "loom_b", "other"]:
        fqn = f"samples.default.default.{name}"
        assert opts.allowed(kind, name, fqn) is not getattr(filters, "filter_by_" + kind)(
            FilterPattern.model_validate(pattern), name
        )


def test_dotted_service_fqn_and_conflicting_filters(workflow, api):
    from om_milvus.catalog import fqn

    from .sdk_support import source

    raw = workflow["source"]
    raw["serviceName"] = "samples.v1"
    raw["sourceConfig"]["config"].update(
        useFqnForFiltering=True,
        tableFilterPattern={"includes": [r'^"samples\.v1"\.default\.default\.LOOM_']},
    )
    opts = source(workflow, api).options
    assert opts.allowed("table", "loom_a", fqn("samples.v1", "default", "default", "loom_a"))
    raw["serviceConnection"]["config"]["connectionOptions"]["useFqnForFiltering"] = "false"
    with pytest.raises(ConfigurationError, match="AMBIGUOUS_FQN_FILTER"):
        source(workflow, api)


def test_exclusions_prevent_any_detail_read(workflow, directory, api):
    from .fakes import collection
    from .sdk_support import collect, source

    db = directory.databases["default"]
    for idx, key in enumerate(["archive_loom_A", "LOOM_A", "loom_B"]):
        db[key] = collection(key, 300 + idx)
    workflow["source"]["sourceConfig"]["config"]["tableFilterPattern"] = {
        "includes": ["loom_"],
        "excludes": ["^LOOM_B$"],
    }
    report = collect(source(workflow, api), api)
    assert report["excluded"] == 3 and report["succeeded"] == 1
    assert set(directory.detail) == {("default", "LOOM_A")}


@pytest.mark.parametrize("empty_in", ["pipeline", "options"])
def test_empty_pattern_can_coexist_with_one_active_pattern(workflow, api, empty_in):
    import json

    from .sdk_support import source

    empty, active = {"includes": [], "excludes": []}, {"includes": ["^loom_"]}
    cfg = workflow["source"]
    cfg["sourceConfig"]["config"]["tableFilterPattern"] = empty if empty_in == "pipeline" else active
    cfg["serviceConnection"]["config"]["connectionOptions"]["tableFilterPattern"] = json.dumps(
        active if empty_in == "pipeline" else empty
    )
    opts = source(workflow, api).options
    assert opts.filtered and opts.allowed("table", "LOOM_A", "x")
    assert not opts.allowed("table", "fabric", "x")
