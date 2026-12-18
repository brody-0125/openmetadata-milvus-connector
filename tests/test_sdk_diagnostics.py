import importlib.util

import pytest

from om_milvus.state import exclusive

from .fakes import collection

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("metadata") is None, reason="Requires ingestion SDK"
)


@pytest.fixture
def adapter(tmp_path, api, directory, monkeypatch):
    from .sdk_support import config, source

    monkeypatch.setattr("pymilvus.MilvusClient", directory.factory)
    return source(config(tmp_path), api)


def test_public_source_emits_each_safe_error_and_healthy_records(adapter, directory, api, caplog):
    from metadata.ingestion.api.step import WorkflowFatalError

    from .sdk_support import collect

    directory.databases["default"].update(
        broke=collection("broke", 110), incomplete=collection("incomplete", 111)
    )

    def fail(action, db, params):
        if action == "describe_collection" and params["collection_name"] == "broke":
            raise PermissionError("CANARY_SECRET")
        if action == "list_indexes" and params["collection_name"] == "incomplete":
            raise TimeoutError("CANARY_SECRET")

    directory.before = fail
    with pytest.raises(WorkflowFatalError, match="incomplete"):
        collect(adapter, api)
    status = adapter.get_status()
    assert len(status.failures) == 2 and adapter.last_report["issueCount"] == 2
    errors = {v.name: v.error for v in status.failures}
    assert "ACCESS_DENIED" in errors["samples.default.default.broke"]
    assert "indexes/UNAVAILABLE" in errors["samples.default.default.incomplete"]
    assert adapter.last_report["status"] == "PARTIAL" and api.table()["name"] == "fabric"
    assert "CANARY_SECRET" not in str(status) + str(adapter.last_report) + caplog.text
    directory.assert_closed()


def test_warning_only_does_not_turn_success_into_failure(adapter, api, directory):
    from .sdk_support import collect

    def deny(action, db, params):
        if action == "describe_database":
            raise PermissionError("CANARY_SECRET")

    directory.before = deny
    result = collect(adapter, api)
    assert result["status"] == "SUCCESS" and result["warnings"] == 1
    status = adapter.get_status()
    assert not status.failures
    assert {"samples.default": "describe_database/DATABASE_PROPERTIES_ACCESS_DENIED"} in status.warnings
    assert "CANARY_SECRET" not in str(status.warnings)


def test_diagnostics_are_bounded(adapter, api, directory):
    from metadata.ingestion.api.step import WorkflowFatalError

    from .sdk_support import collect

    directory.databases["default"] = {f"item_{k}": collection(f"item_{k}", k + 200) for k in range(105)}

    def deny(action, db, params):
        if action == "describe_collection":
            raise PermissionError("DENIED")

    directory.before = deny
    with pytest.raises(WorkflowFatalError):
        collect(adapter, api)
    assert adapter.last_report["issueCount"] == 105
    assert len(adapter.get_status().failures) == 101
    assert adapter.get_status().failures[-1].error == "Additional failures: 5"


def test_early_public_iterator_close_releases_connections_and_lock(adapter, directory, api):
    adapter.prepare()
    stream = adapter.run()
    for request in stream:
        cls = type(request).__name__
        if cls == "CreateTableRequest":
            break
        kind = {"CreateDatabaseRequest": "databases", "CreateDatabaseSchemaRequest": "databaseSchemas"}[
            cls
        ]
        api.request(
            "POST", "/" + kind, request.model_dump(mode="json", exclude_none=True, exclude_unset=True)
        )
    stream.close()
    adapter.close()
    directory.assert_closed()
    with exclusive(adapter.options.statePath) as conn:
        assert conn.execute("SELECT count(*) FROM asset").fetchone()[0] == 0
    assert adapter.last_report is None


def test_workflow_reports_a_missing_empty_database(tmp_path, api, directory, monkeypatch):
    from metadata.ingestion.api.step import WorkflowFatalError

    from .sdk_support import collect, config, source

    monkeypatch.setattr("pymilvus.MilvusClient", directory.factory)
    cfg = config(tmp_path)
    cfg["source"]["serviceConnection"]["config"]["connectionOptions"]["includeAllDatabases"] = "true"
    directory.databases["other"] = {}
    assert collect(source(cfg, api), api)["status"] == "SUCCESS"
    del directory.databases["other"]
    cfg["source"]["sourceConfig"]["config"]["tableFilterPattern"] = {"includes": [], "excludes": []}
    reader = source(cfg, api)
    assert not reader.options.filtered
    with pytest.raises(WorkflowFatalError):
        collect(reader, api)
    assert reader.last_report["unknownDatabases"] == ["other"]
    assert reader.get_status().failures[0].name == "samples.other"
    assert not reader.last_report["deletion"]["deleted"]
