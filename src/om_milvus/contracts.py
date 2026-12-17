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

    def close(self) -> None: ...


ClientFactory: TypeAlias = Callable[..., MilvusClientHandle]


@dataclass(frozen=True, slots=True)
class Create:
    """One creation to be delivered synchronously to either sink."""

    kind: Literal["databases", "databaseSchemas", "tables"]
    data: Metadata


Records: TypeAlias = Generator[Create, None, Metadata | None]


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
