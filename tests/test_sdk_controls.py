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
