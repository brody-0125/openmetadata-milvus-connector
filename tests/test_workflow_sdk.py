"""Run with pytest inside a compatible OpenMetadata ingestion worker."""

from __future__ import annotations

import importlib.util
import json
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest

from om_milvus.errors import CatalogError, ConfigurationError
from om_milvus.model import definition
from om_milvus.projection import column

from .fakes import collection

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("metadata") is None, reason="Requires ingestion SDK"
)


@pytest.fixture
def metadata():
    from metadata.ingestion.ometa.client import REST

    return SimpleNamespace(client=create_autospec(REST, instance=True, spec_set=True))


@pytest.fixture
def connection_options(tmp_path):
    return {
        "uri": "https://example.invalid:19530",
        "instance": "lab",
        "statePath": str(tmp_path / "current.sqlite"),
        "authType": "none",
        "timeout": "12",
    }


@pytest.fixture
def configure(connection_options, metadata):
    from metadata.generated.schema.entity.services.connections.database.customDatabaseConnection import (
        CustomDatabaseConnection,
    )
    from metadata.generated.schema.metadataIngestion.databaseServiceMetadataPipeline import (
        DatabaseServiceMetadataPipeline,
    )

    from om_milvus.source import MilvusSource

    def build(**pipeline):
        connection = CustomDatabaseConnection.model_validate(
            {
                "type": "CustomDatabase",
                "sourcePythonClass": "om_milvus.source.MilvusSource",
                "connectionOptions": connection_options,
            }
        )
        settings = DatabaseServiceMetadataPipeline.model_validate(
            {
                "type": "DatabaseMetadata",
                "includeCustomProperties": True,
                "markDeletedTables": False,
                "markDeletedSchemas": False,
                "markDeletedDatabases": False,
                **pipeline,
            }
        )
        cfg = {
            "serviceName": "samples",
            "serviceConnection": {"config": connection.model_dump()},
            "sourceConfig": {"config": settings.model_dump()},
        }
        return MilvusSource.create(cfg, metadata, "example")

    return build


def test_official_filter_with_omitted_excludes(configure):
    src = configure(tableFilterPattern={"includes": [r"^samples\."]}, useFqnForFiltering=True)
    assert src.options.useFqnForFiltering
    assert src.options.allowed("table", "items", "samples.trial.default.items")
    assert not src.options.allowed("table", "items", "other.trial.default.items")


def test_workflow_and_cli_options_agree(connection_options, configure, metadata):
    connection_options["tableFilterPattern"] = json.dumps({"includes": ["^orders$"]})
    src = configure()
    assert src.options.timeout == 12 and src.options.service == "samples"
    assert src.options.allowed("table", "orders", "qualified")
    assert not src.options.allowed("table", "other", "qualified")
    src.close()
    assert not metadata.client.mock_calls


@pytest.mark.parametrize(
    "flag", ["markDeletedTables", "markDeletedSchemas", "markDeletedDatabases", "overrideMetadata"]
)
def test_disable_workflow_owned_deletion_and_overrides(configure, flag):
    with pytest.raises(ConfigurationError, match="WORKFLOW_DELETION_OR_OVERRIDE_DISABLED"):
        configure(**{flag: True})


def test_unsupported_options_raise_before_any_network_calls(connection_options, configure, metadata):
    connection_options["invalidSetting"] = "unexpected"
    with pytest.raises(ConfigurationError, match="UNKNOWN_OPTION"):
        configure()
    assert not metadata.client.mock_calls


@pytest.mark.parametrize("kind", ["database", "schema", "table"])
def test_workflow_rejects_duplicate_json_filter_before_access(
    kind, connection_options, configure, metadata
):
    connection_options[kind + "FilterPattern"] = '{"excludes":["first"],"excludes":["second"]}'
    with pytest.raises(ConfigurationError, match="^configuration/INVALID_FILTER$"):
        configure()
    assert not metadata.client.mock_calls


def test_transport_limits_are_applied_to_each_sdk_request(metadata):
    from om_milvus.source import SDKTransport

    sdk = SDKTransport(metadata, 12)
    metadata.client._request.return_value = SimpleNamespace(
        status_code=200, content=b"{}", json=lambda: {}
    )
    assert sdk.request("GET", "/tables") == {}
    metadata.client._request.assert_called_once_with("GET", "/tables", timeout=12, retries=0, raw=True)
    sdk.request("PATCH", "/tables/uid", [{"op": "test", "path": "/version", "value": 0.1}])
    opts = metadata.client._request.call_args.kwargs
    assert opts["headers"]["Content-type"] == "application/json-patch+json"
    assert opts["retries"] == 0 and json.loads(opts["data"])[0]["op"] == "test"


def test_transport_never_turns_non_success_into_an_empty_object(metadata):
    from om_milvus.source import SDKTransport

    sdk = SDKTransport(metadata, 12)
    metadata.client._request.return_value = SimpleNamespace(status_code=503, content=b"private")
    with pytest.raises(CatalogError) as captured:
        sdk.request("GET", "/tables")
    assert captured.value.retryable and "private" not in str(captured.value)


def test_filter_sources_cannot_be_combined_silently(configure, connection_options):
    connection_options["tableFilterPattern"] = json.dumps({"includes": ["a"]})
    with pytest.raises(ConfigurationError, match="AMBIGUOUS_FILTER"):
        configure(tableFilterPattern={"includes": ["b"]})


def test_generated_create_requests_validate(configure):
    from metadata.generated.schema.api.data.createTable import CreateTableRequest

    data = definition(collection(), "default", configure().options)
    request = CreateTableRequest.model_validate(
        {
            "name": "fabric",
            "databaseSchema": "samples.default.default",
            "columns": [column(f) for f in data["fields"]],
            "extension": {"milvusDefinition": json.dumps(data)},
        }
    )
    assert len(request.columns) == 6
    assert request.columns[2].dataTypeDisplay == "FLOAT_VECTOR(1536)"


@pytest.fixture
def unavailable_sdk(monkeypatch):
    from unittest.mock import Mock

    from metadata.ingestion.ometa.client import REST, ClientConfig
    from requests import Response

    from om_milvus.catalog import Catalog
    from om_milvus.source import SDKTransport

    client = REST(ClientConfig(base_url="https://catalog.example.invalid/api"))

    def respond(status, delay):
        response = Response()
        response.status_code = status
        response.url = "https://catalog.example.invalid/api/v1/tables"
        response.headers["Retry-After"] = delay
        response._content = b"private detail"
        request = Mock(return_value=response)
        monkeypatch.setattr(client._session, "request", request)
        return Catalog(SDKTransport(SimpleNamespace(client=client), 12), attempts=3), request

    try:
        yield respond
    finally:
        client._session.close()


@pytest.mark.parametrize("method", ["GET", "PUT", "PATCH"])
def test_real_sdk_limit_and_cached_cooldown_never_replay_requests(method, unavailable_sdk):
    catalog, request = unavailable_sdk(429, "60")
    for _ in range(2):
        with pytest.raises(CatalogError, match="SDK_RATE_LIMIT") as exc:
            catalog.request(method, "/tables")
        assert not exc.value.retryable and "private" not in str(exc.value)
    assert request.call_count == 1
    assert catalog.retries == 0


@pytest.mark.parametrize("delay", ["120", "Fri, 01 Jan 2100 00:00:00 GMT"])
def test_real_sdk_defers_503_with_retry_after(unavailable_sdk, delay):
    catalog, request = unavailable_sdk(503, delay)
    with pytest.raises(CatalogError, match="HTTP_503") as err:
        catalog.request("GET", "/tables")
    assert not err.value.retryable and "private" not in str(err.value)
    assert request.call_count == catalog.calls == 1
    assert catalog.retries == 0
