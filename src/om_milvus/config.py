"""One strict option parser for the command line and CustomDatabase workflows."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, fields
from typing import Any
from urllib.parse import urlsplit

from .errors import ConfigurationError
from .errors import Problem as Problem

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,254}")
_SCOPE = re.compile(r"[a-zA-Z0-9_.-]{1,128}")


def identifier(value: Any) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ConfigurationError("INVALID_IDENTIFIER", "identity")
    return value


def service_name(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value):
        raise ConfigurationError("INVALID_SERVICE")
    return value


def endpoint(uri: str, secure: bool, *, origin_only: bool = False) -> str:
    """Separate Milvus identity from the endpoint. Catalog URLs may have a path prefix."""
    try:
        if not isinstance(uri, str) or re.search(r"[\x00-\x20\x7f\\?#]", uri):
            raise ValueError
        parts = urlsplit(uri)
        if (
            parts.scheme not in ({"https"} if secure else {"https", "http"})
            or not parts.hostname
            or "@" in parts.netloc
            or parts.port == 0
            or parts.netloc.endswith(":")
            or (origin_only and parts.path not in ("", "/"))
            or any(item in {".", ".."} for item in parts.path.split("/"))
        ):
            raise ValueError
        return parts.geturl().rstrip("/")
    except (ValueError, TypeError):
        raise ConfigurationError("INVALID_ENDPOINT_OR_TLS") from None


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise ConfigurationError("INVALID_BOOLEAN")


def _unique_filter_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def parse_filter(value: Any) -> dict[str, list[str]] | None:
    try:
        if isinstance(value, str):
            value = json.loads(value, object_pairs_hook=_unique_filter_members)
        if value is None:
            return None
        if not isinstance(value, dict) or set(value) - {"includes", "excludes"}:
            raise ValueError
        for patterns in value.values():
            if not isinstance(patterns, list):
                raise ValueError
            for pattern in patterns:
                if not isinstance(pattern, str) or len(pattern) > 512:
                    raise ValueError
                re.compile(pattern)
        return value
    except (ValueError, re.error, TypeError, RecursionError):
        raise ConfigurationError("INVALID_FILTER") from None


@dataclass(frozen=True)
class Options:
    uri: str
    service: str
    instance: str
    statePath: str
    databaseName: str = "default"
    includeAllDatabases: bool = False
    secure: bool = True
    authType: str = "token"
    serverName: str = ""
    caPemPath: str = ""
    clientPemPath: str = ""
    clientKeyPath: str = ""
    databaseFilterPattern: dict | None = None
    schemaFilterPattern: dict | None = None
    tableFilterPattern: dict | None = None
    useFqnForFiltering: bool = False
    timeout: int = 30
    maxRetries: int = 3
    maxWorkers: int = 4
    includeIndexes: bool = True
    includeScalarIndexes: bool = True
    includeJsonIndexes: bool = True
    includeFunctions: bool = True
    includeAliases: bool = True
    includePartitions: bool = True
    includePartitionDetails: bool = False
    maxPartitionsPerCollection: int = 1000
    includeAnalyzerParams: bool = True
    includeStatistics: bool = False
    includeLoadState: bool = False
    includeDescriptions: bool = False
    includeDefaultValues: bool = False
    verifyCollectionIdentity: bool = True
    maxConsistencyRetries: int = 1
    maxDefinitionBytes: int = 262144
    markDeletedTables: bool = False
    maxDeletesPerRun: int = 0
    missingSuccessfulRuns: int = 2
    visibilityKey: str = ""
    registryPath: str = ""
    enableAutomaticVectorTags: bool = False
    enableLineage: bool = False

    @classmethod
    def parse(cls, values: dict) -> Options:
        opts = {}
        known = {f.name: f for f in fields(cls)}
        if not isinstance(values, dict) or set(values) - known.keys():
            raise ConfigurationError("UNKNOWN_OPTION")
        for name, value in values.items():
            kind = known[name].type
            if kind == "bool":
                value = as_bool(value)
            elif kind == "int":
                if not re.fullmatch(r"[0-9]{1,9}", str(value)):
                    raise ConfigurationError("INVALID_NUMBER")
                value = int(value)
            elif name.endswith("FilterPattern"):
                value = parse_filter(value)
            elif not isinstance(value, str):
                raise ConfigurationError("INVALID_STRING")
            opts[name] = value
        try:
            o = cls(**opts)
        except TypeError:
            raise ConfigurationError("MISSING_OPTION") from None
        service_name(o.service)
        identifier(o.databaseName)
        if (
            not _SCOPE.fullmatch(o.instance)
            or not o.statePath.strip()
            or o.statePath == ":memory:"
            or "\x00" in o.statePath
        ):
            raise ConfigurationError("INSTANCE_AND_DURABLE_STATE_REQUIRED")
        endpoint(o.uri, o.secure, origin_only=True)
        if (o.caPemPath or o.serverName or o.clientPemPath or o.clientKeyPath) and urlsplit(
            o.uri
        ).scheme != "https":
            raise ConfigurationError("TLS_SETTINGS_REQUIRE_HTTPS")
        if bool(o.clientPemPath) != bool(o.clientKeyPath) or (o.clientPemPath and not o.caPemPath):
            raise ConfigurationError("INCOMPLETE_MTLS")
        if o.authType not in ("token", "password", "none"):
            raise ConfigurationError("INVALID_AUTH_TYPE")
        if not (
            1 <= o.timeout <= 300
            and 0 <= o.maxRetries <= 5
            and 1 <= o.maxWorkers <= 16
            and o.maxConsistencyRetries <= 1
            and o.missingSuccessfulRuns >= 2
            and o.maxDefinitionBytes >= 256
        ):
            raise ConfigurationError("OPTION_OUT_OF_RANGE")
        if not o.verifyCollectionIdentity and o.markDeletedTables:
            raise ConfigurationError("IDENTITY_REQUIRED_FOR_DELETION")
        if o.visibilityKey and not _SCOPE.fullmatch(o.visibilityKey):
            raise ConfigurationError("INVALID_VISIBILITY_KEY")
        if any(
            "\x00" in path for path in (o.registryPath, o.clientKeyPath, o.clientPemPath, o.caPemPath)
        ):
            raise ConfigurationError("INVALID_PATH")
        if o.enableLineage and not o.registryPath:
            raise ConfigurationError("LINEAGE_NEEDS_REGISTRY")
        return o

    def connection(self, db: str) -> dict:
        uri = endpoint(self.uri, self.secure, origin_only=True)
        params = {
            "uri": uri,
            "db_name": identifier(db),
            "secure": uri.startswith("https://"),
            "timeout": self.timeout,
            "dedicated": True,
            "grpc_options": {"grpc.enable_retries": 0},
        }
        if self.authType == "token":
            params["token"] = os.getenv("MILVUS_TOKEN")
            if not params["token"]:
                raise ConfigurationError("MISSING_TOKEN")
        elif self.authType == "password":
            params.update(user=os.getenv("MILVUS_USER"), password=os.getenv("MILVUS_PASSWORD"))
            if not (params["user"] and params["password"]):
                raise ConfigurationError("MISSING_USER_PASSWORD")
        for key, value in {
            "server_name": self.serverName,
            # PyMilvus uses a different trust-root argument for one-way TLS.
            ("ca_pem_path" if self.clientPemPath else "server_pem_path"): self.caPemPath,
            "client_pem_path": self.clientPemPath,
            "client_key_path": self.clientKeyPath,
        }.items():
            if value:
                params[key] = value
        return params

    @property
    def filtered(self) -> bool:
        return any(
            any((pattern or {}).values())
            for pattern in (
                self.databaseFilterPattern,
                self.schemaFilterPattern,
                self.tableFilterPattern,
            )
        )

    def allowed(self, key: str, name: str, fqn: str) -> bool:
        patterns = getattr(self, key + "FilterPattern") or {}
        target = fqn if self.useFqnForFiltering else name

        def hit(side: str) -> bool:
            return any(re.search(pat, target) for pat in patterns.get(side, []))

        return not hit("excludes") and (not patterns.get("includes") or hit("includes"))
