"""Optional adapter for the official OpenMetadata MetadataWorkflow and metadata-rest sink."""

from __future__ import annotations

import json
from collections.abc import Iterator
from enum import Enum
from functools import cached_property
from typing import Any, TypeAlias

from metadata.generated.schema.api.data.createDatabase import CreateDatabaseRequest
from metadata.generated.schema.api.data.createDatabaseSchema import CreateDatabaseSchemaRequest
from metadata.generated.schema.api.data.createTable import CreateTableRequest
from metadata.generated.schema.metadataIngestion.workflow import Source as SourceConfig
from metadata.generated.schema.type.filterPattern import FilterPattern
from metadata.ingestion.api.models import Either, StackTraceError
from metadata.ingestion.api.step import WorkflowFatalError
from metadata.ingestion.api.steps import Source
from metadata.ingestion.ometa.client import LimitsException
from metadata.ingestion.ometa.ometa_api import OpenMetadata
from metadata.utils.filters import filter_by_database, filter_by_schema, filter_by_table
from metadata.utils.logger import ingestion_logger

from .catalog import Catalog
from .config import Options, as_bool, parse_filter
from .contracts import SOURCE_CLASS, Metadata
from .engine import Engine
from .errors import CatalogError, ConfigurationError, Problem, http_error
from .transport import decode_response, transport_error

CreateRequest: TypeAlias = CreateDatabaseRequest | CreateDatabaseSchemaRequest | CreateTableRequest
_REQUESTS: dict[str, type[CreateRequest]] = {
    "databases": CreateDatabaseRequest,
    "databaseSchemas": CreateDatabaseSchemaRequest,
    "tables": CreateTableRequest,
}


class SDKTransport:
    """Keep authentication, certificate handling and token renewal with the installed SDK."""

    def __init__(self, metadata: OpenMetadata, timeout: int) -> None:
        self.client = metadata.client
        self.timeout = timeout

    def request(self, method: str, path: str, data: Any = None) -> Metadata:
        # 2.0.5.1: high-level get/patch/put do not accept per-call retry overrides.
        # Keep this version-specific boundary small and fail closed on an incompatible SDK.
        if method not in {"GET", "PATCH", "PUT"}:
            raise CatalogError("UNSUPPORTED_WORKFLOW_WRITE")
        kwargs: Metadata = {"timeout": self.timeout, "retries": 0, "raw": True}
        if method == "PATCH":
            kwargs.update(
                data=json.dumps(data), headers={"Content-type": "application/json-patch+json"}
            )
        elif method == "PUT":
            kwargs.update(json=data)
        try:
            response = self.client._request(method, path, **kwargs)
            return decode_response(response)
        except Problem:
            raise
        except LimitsException:
            # The shared SDK caches this path. Repeated attempts cannot bypass its cooldown.
            raise CatalogError("SDK_RATE_LIMIT") from None
        except (AttributeError, TypeError):
            raise CatalogError("UNSUPPORTED_SDK_TRANSPORT") from None
        except Exception as exc:
            status = getattr(exc, "status_code", None) or getattr(
                getattr(exc, "response", None), "status_code", None
            )
            if status:
                raise http_error(status) from None
            raise transport_error(exc.__cause__ or exc) from None


def _mapping(value: object) -> Metadata:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", exclude_none=True)
    if not isinstance(value, dict):
        raise ConfigurationError("INVALID_WORKFLOW_MAPPING")
    return value


_FILTERS = {"database": filter_by_database, "schema": filter_by_schema, "table": filter_by_table}


class WorkflowOptions(Options):
    """Keep SDK filter semantics out of the optional-dependency-free CLI."""

    @cached_property
    def filters(self) -> dict[str, FilterPattern]:
        return {
            kind: FilterPattern.model_validate(getattr(self, kind + "FilterPattern") or {})
            for kind in _FILTERS
        }

    def allowed(self, key: str, name: str, fqn: str) -> bool:
        return not _FILTERS[key](self.filters[key], fqn if self.useFqnForFiltering else name)


def _discriminator(value: object) -> object:
    return value.value if isinstance(value, Enum) else value


def workflow_options(config_dict: SourceConfig | Metadata) -> Options:
    cfg = _mapping(config_dict)
    connection = _mapping(_mapping(cfg.get("serviceConnection")).get("config"))
    options = dict(_mapping(connection.get("connectionOptions")))
    run = _mapping(_mapping(cfg.get("sourceConfig")).get("config"))
    # SDK dispatchers can omit the outer routing key. Inner identity is always required.
    routing = _discriminator(cfg.get("type", "customDatabase"))
    if not isinstance(routing, str) or routing.casefold() != "customdatabase":
        raise ConfigurationError("INVALID_WORKFLOW_SOURCE")
    if _discriminator(connection.get("type")) != "CustomDatabase":
        raise ConfigurationError("INVALID_WORKFLOW_CONNECTION")
    if connection.get("sourcePythonClass") != SOURCE_CLASS:
        raise ConfigurationError("INVALID_WORKFLOW_CLASS")
    if _discriminator(run.get("type")) != "DatabaseMetadata":
        raise ConfigurationError("INVALID_WORKFLOW_PIPELINE")
    if not as_bool(run.get("includeTables", True)):
        raise ConfigurationError("MILVUS_REQUIRES_INCLUDE_TABLES")
    if not as_bool(run.get("includeCustomProperties", False)):
        raise ConfigurationError("MILVUS_REQUIRES_INCLUDE_CUSTOM_PROPERTIES")
    if not as_bool(run.get("includeTags", True)):
        options["enableAutomaticVectorTags"] = False
    for key in ("databaseFilterPattern", "schemaFilterPattern", "tableFilterPattern"):
        configured = parse_filter(options.get(key))
        if not configured or not any(configured.values()):
            options.pop(key, None)
        # The generated SDK model serializes an omitted side as null.
        for location in (run, connection):
            if location.get(key) is None:
                continue
            supplied = parse_filter({k: v for k, v in _mapping(location[key]).items() if v is not None})
            if not supplied or not any(supplied.values()):
                continue
            if key in options:
                raise ConfigurationError("AMBIGUOUS_FILTER")
            options[key] = supplied
    if run.get("useFqnForFiltering") is not None:
        flag = as_bool(run["useFqnForFiltering"])
        if "useFqnForFiltering" in options and as_bool(options["useFqnForFiltering"]) != flag:
            raise ConfigurationError("AMBIGUOUS_FQN_FILTER")
        options["useFqnForFiltering"] = flag
    if not cfg.get("serviceName") or (
        "service" in options and options["service"] != cfg["serviceName"]
    ):
        raise ConfigurationError("SERVICE_MISMATCH")
    options["service"] = cfg["serviceName"]
    parsed = WorkflowOptions.parse(options)
    if parsed.markDeletedTables or any(
        as_bool(run[k])
        for k in ("markDeletedTables", "markDeletedSchemas", "markDeletedDatabases", "overrideMetadata")
        if run.get(k) is not None
    ):
        raise ConfigurationError("WORKFLOW_DELETION_OR_OVERRIDE_DISABLED")
    return parsed


class MilvusSource(Source):
    """Configure sourcePythonClass as om_milvus.source.MilvusSource."""

    options: Options
    last_report: Metadata | None

    @classmethod
    def create(
        cls,
        config_dict: SourceConfig | Metadata,
        metadata: OpenMetadata,
        pipeline_name: str | None = None,
        **kwargs: Any,
    ) -> MilvusSource:
        source = cls()
        source.metadata = metadata
        source.options = workflow_options(config_dict)
        source.last_report = None
        return source

    def _engine(self) -> Engine:
        return Engine(
            self.options,
            Catalog(SDKTransport(self.metadata, self.options.timeout), self.options.maxRetries),
            workflow=True,
        )

    def prepare(self) -> None:
        self._engine().catalog.init(self.options.service, register=False)

    def test_connection(self) -> None:
        self._engine().check()

    def _diagnostics(self, report: Metadata) -> Iterator[Either[CreateRequest]]:
        for warning in report["warningDetails"]:
            self.status.warning(warning["fqn"], f"{warning['stage']}/{warning['code']}")
        omitted = report["warnings"] - len(report["warningDetails"])
        if omitted:
            self.status.warning(report["service"], f"Additional warnings: {omitted}")
        for issue in report["issues"]:
            key = issue.get("fqn", report["service"])
            codes = issue["code"]
            reason = ", ".join(codes) if isinstance(codes, list) else codes
            yield Either(
                right=None,
                left=StackTraceError(
                    name=key, error=f"{key} [{issue['stage']}] {reason}", stackTrace=None
                ),
            )
        omitted = report["issueCount"] - len(report["issues"])
        if omitted:
            yield Either(
                right=None,
                left=StackTraceError(
                    name=report["service"], error=f"Additional failures: {omitted}", stackTrace=None
                ),
            )

    def _iter(self) -> Iterator[Either[CreateRequest]]:
        stream = self._engine().stream()
        try:
            while True:
                try:
                    record = next(stream)
                except StopIteration as done:
                    self.last_report = done.value
                    break
                try:
                    request = _REQUESTS[record.kind].model_validate(record.data)
                except Exception:
                    raise WorkflowFatalError(
                        "Milvus metadata is incompatible with this SDK schema"
                    ) from None
                yield Either(left=None, right=request)
        finally:
            stream.close()
        if self.last_report is None:
            raise WorkflowFatalError("Milvus ingestion ended without a run report")
        yield from self._diagnostics(self.last_report)
        ingestion_logger().debug(
            "Milvus run %s finished with %d issues and %d warnings",
            self.last_report["runId"],
            self.last_report["issueCount"],
            self.last_report["warnings"],
        )
        if self.last_report["status"] != "SUCCESS":
            issues: list[Metadata] = self.last_report["issues"]
            code = issues[0].get("code", "PARTIAL") if issues else "PARTIAL"
            raise WorkflowFatalError(f"Milvus ingestion incomplete ({code})")

    def close(self) -> None:
        """The iterator owns Milvus connections. The workflow owns metadata.client."""
