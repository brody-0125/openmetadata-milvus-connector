"""The ports used by the ingestion engine. No Milvus or OpenMetadata imports."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeAlias, get_args

Metadata: TypeAlias = dict[str, Any]
SOURCE_CLASS = "om_milvus.source.MilvusSource"


class CatalogTransport(Protocol):
    def request(self, method: str, path: str, data: Any = None) -> Metadata: ...


ReadAction: TypeAlias = Literal[
    "get_server_version",
    "list_databases",
    "describe_database",
    "list_collections",
    "describe_collection",
    "list_indexes",
    "describe_index",
    "list_aliases",
    "describe_alias",
    "list_partitions",
    "get_collection_stats",
    "get_load_state",
    "has_collection",
]
ALLOWED_READS = frozenset(get_args(ReadAction))


class MilvusClientHandle(Protocol):
    """Scoped to one database for its entire lifetime. Reader enforces the method allowlist."""

    def get_server_version(self, *, timeout: float, retry_times: int) -> str | Metadata: ...
    def list_databases(self, *, timeout: float, retry_times: int) -> list[str]: ...
    def describe_database(self, *, db_name: str, timeout: float, retry_times: int) -> Metadata: ...
    def list_collections(self, *, timeout: float, retry_times: int) -> list[str]: ...
    def describe_collection(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> Metadata: ...
    def list_indexes(self, *, collection_name: str, timeout: float, retry_times: int) -> list[str]: ...
    def describe_index(
        self, *, collection_name: str, index_name: str, timeout: float, retry_times: int
    ) -> Metadata: ...
    def list_aliases(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> Metadata | list[str]: ...
    def describe_alias(self, *, alias: str, timeout: float, retry_times: int) -> Metadata: ...
    def list_partitions(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> list[str]: ...
    def get_collection_stats(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> Metadata: ...
    def get_load_state(self, *, collection_name: str, timeout: float, retry_times: int) -> Metadata: ...
    def has_collection(self, *, collection_name: str, timeout: float, retry_times: int) -> bool: ...
    def close(self) -> None: ...


ClientFactory: TypeAlias = Callable[..., MilvusClientHandle]


@dataclass(frozen=True, slots=True)
class Create:
    """One creation to be delivered synchronously to either sink."""

    kind: Literal["databases", "databaseSchemas", "tables"]
    data: Metadata


Records: TypeAlias = Generator[Create, None, None]
VerifiedRecords: TypeAlias = Generator[Create, None, Metadata]


@dataclass(slots=True)
class Bundle:
    """Only data is catalog metadata. Volatile observations belong to local state."""

    data: Metadata
    observed: Metadata = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    partial: bool = False

    def problem(self, scope: str, code: str) -> None:
        self.observed[scope] = {"status": code}
        self.warnings.append(f"{scope}/{code}")
        self.partial = True
