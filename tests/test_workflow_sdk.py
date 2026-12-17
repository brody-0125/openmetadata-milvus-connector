"""Run inside the ingestion worker with python -m unittest tests.test_workflow_sdk."""

from __future__ import annotations

import importlib.util
import json
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from om_milvus.config import Problem


@unittest.skipUnless(
    importlib.util.find_spec("metadata"), "Requires an OpenMetadata ingestion environment"
)
class SDKTests(unittest.TestCase):
    def setUp(self):
        from om_milvus.source import MilvusSource

        self.source = MilvusSource
        state = TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.settings = {
            "uri": "https://example.invalid:19530",
            "instance": "lab",
            "statePath": state.name + "/current.sqlite",
            "authType": "none",
            "timeout": "12",
        }
        self.client = Mock()
        self.metadata = SimpleNamespace(client=self.client)

    def configure(self, **pipeline):
        from metadata.generated.schema.entity.services.connections.database.customDatabaseConnection import (
            CustomDatabaseConnection,
        )
        from metadata.generated.schema.metadataIngestion.databaseServiceMetadataPipeline import (
            DatabaseServiceMetadataPipeline,
        )

        connection = CustomDatabaseConnection.model_validate(
            {
                "type": "CustomDatabase",
                "sourcePythonClass": "om_milvus.source.MilvusSource",
                "connectionOptions": self.settings,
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
        return self.source.create(cfg, self.metadata, "example")

    def test_official_filter_with_omitted_excludes(self):
        src = self.configure(tableFilterPattern={"includes": [r"^samples\."]}, useFqnForFiltering=True)
        self.assertTrue(src.options.useFqnForFiltering)
        self.assertTrue(src.options.allowed("table", "items", "samples.trial.default.items"))
        self.assertFalse(src.options.allowed("table", "items", "other.trial.default.items"))

    def test_workflow_and_cli_options_agree(self):
        self.settings["tableFilterPattern"] = json.dumps({"includes": ["^orders$"]})
        src = self.configure()
        self.assertEqual(src.options.timeout, 12)
        self.assertEqual(src.options.service, "samples")
        self.assertTrue(src.options.allowed("table", "orders", "qualified"))
        self.assertFalse(src.options.allowed("table", "other", "qualified"))
        src.close()
        self.client.close.assert_not_called()

    def test_disable_workflow_owned_deletion_and_overrides(self):
        for flag in (
            "markDeletedTables",
            "markDeletedSchemas",
            "markDeletedDatabases",
            "overrideMetadata",
        ):
            with self.subTest(flag=flag), self.assertRaises(Problem):
                self.configure(**{flag: True})

    def test_unsupported_options_raise_before_any_network_calls(self):
        self.settings["invalidSetting"] = "unexpected"
        with self.assertRaises(Problem):
            self.configure()
        self.assertFalse(self.client.mock_calls)

    def test_transport_limits_are_applied_to_each_sdk_request(self):
        from om_milvus.source import SDKTransport

        sdk = SDKTransport(self.metadata, 12)
        self.client._request.return_value = SimpleNamespace(
            status_code=200, content=b"{}", json=lambda: {}
        )
        self.assertEqual(sdk.request("GET", "/tables"), {})
        self.client._request.assert_called_once_with("GET", "/tables", timeout=12, retries=0, raw=True)
        sdk.request("PATCH", "/tables/uid", [{"op": "test", "path": "/version", "value": 0.1}])
        opts = self.client._request.call_args.kwargs
        self.assertEqual(opts["headers"]["Content-type"], "application/json-patch+json")
        self.assertEqual(opts["retries"], 0)
        self.assertEqual(json.loads(opts["data"])[0]["op"], "test")

    def test_transport_never_turns_non_success_into_an_empty_object(self):
        from om_milvus.errors import CatalogError
        from om_milvus.source import SDKTransport

        sdk = SDKTransport(self.metadata, 12)
        self.client._request.return_value = SimpleNamespace(status_code=503, content=b"private")
        with self.assertRaises(CatalogError) as captured:
            sdk.request("GET", "/tables")
        self.assertTrue(captured.exception.retryable)
        self.assertNotIn("private", str(captured.exception))

    def test_filter_sources_cannot_be_combined_silently(self):
        self.settings["tableFilterPattern"] = json.dumps({"includes": ["a"]})
        with self.assertRaisesRegex(Problem, "AMBIGUOUS_FILTER"):
            self.configure(tableFilterPattern={"includes": ["b"]})

    def test_generated_create_requests_validate(self):
        from metadata.generated.schema.api.data.createTable import CreateTableRequest

        from om_milvus.model import column, definition
        from tests.fakes import collection

        src = self.configure()
        data = definition(collection(), "default", src.options)
        request = CreateTableRequest.model_validate(
            {
                "name": "fabric",
                "databaseSchema": "samples.default.default",
                "columns": [column(f) for f in data["fields"]],
                "extension": {"milvusDefinition": json.dumps(data)},
            }
        )
        self.assertEqual(len(request.columns), 6)
        self.assertEqual(request.columns[2].dataTypeDisplay, "FLOAT_VECTOR(1536)")
