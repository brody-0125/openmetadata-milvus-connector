"""OpenMetadata entity operations, synchronous creation records and verified writes."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from functools import partial
from typing import Any
from urllib.parse import quote

from .config import service_name, unique_json_members
from .contracts import SOURCE_CLASS, CatalogTransport, Create, Metadata, Records, VerifiedRecords
from .errors import CatalogError, IncompleteMetadata, Problem
from .errors import http_error as http_error
from .model import compact, summary
from .projection import annotations_preserved, column, columns_equal, complete_paths, merge_columns
from .retry import read_with_retry
from .transport import HTTP as HTTP

DEFINITION = "milvusDefinition"
VECTORS = "milvusVectors"
PROPERTIES = {
    "table": {
        DEFINITION: "Milvus schema, indexes, aliases and function bindings by field path (JSON).",
        VECTORS: "Milvus vector paths, element types, dimensions, index types and metrics.",
    },
    "database": {"milvusDatabase": "Milvus database properties explicitly exposed by the SDK (JSON)."},
}


def fqn(*parts: str) -> str:
    try:
        from metadata.utils.fqn import quote_name
    except ImportError:

        def quote_name(n: str) -> str:
            return f'"{n}"' if "." in n else n

    return ".".join(quote_name(p) for p in parts)


class Catalog:
    def __init__(self, transport: CatalogTransport, attempts: int = 0) -> None:
        self.transport = transport
        self.attempts = attempts
        self.calls = 0
        self.retries = 0
        self.lock = threading.Lock()

    def request(
        self, method: str, path: str, data: Any = None, *, missing: bool = False
    ) -> Metadata | None:
        def send() -> Metadata | None:
            with self.lock:
                self.calls += 1
            try:
                response = self.transport.request(method, path, data)
                if method == "GET" and (not isinstance(response, dict) or not response):
                    raise CatalogError("BAD_RESPONSE", "lookup")
                return response
            except Problem as ex:
                if missing and ex.code == "HTTP_404":
                    return None
                raise

        def retried() -> None:
            with self.lock:
                self.retries += 1

        if method == "GET":
            return read_with_retry(send, self.attempts, retried)
        return send()

    def bind_worker(self, cleanup: ExitStack) -> None:
        if isinstance(self.transport, HTTP):
            self.transport.bind_worker(cleanup)

    def get(self, kind: str, key: str, fields: str = "") -> Metadata | None:
        query = "?fields=" + fields if fields else ""
        row = self.request("GET", f"/{kind}/name/{quote(key, safe='')}{query}", missing=True)
        if row is not None and (
            not isinstance(row.get("id"), str)
            or not row["id"]
            or row.get("deleted")
            or (kind == "metadata/types" and row.get("name") != key)
            or (
                kind in {"databases", "databaseSchemas", "tables", "pipelines"}
                and row.get("fullyQualifiedName") != key
            )
        ):
            raise CatalogError("INVALID_ENTITY", "lookup")
        return row

    def _service(self, service: str) -> str | None:
        key = quote(fqn(service), safe="")
        row = self.request(
            "GET", f"/services/databaseServices/name/{key}?fields=connection&include=all", missing=True
        )
        if row is None:
            return None
        if (
            row.get("serviceType") != "CustomDatabase"
            or row.get("deleted")
            or row.get("name") != service
            or not isinstance(row.get("id"), str)
            or not row["id"]
        ):
            raise CatalogError("SERVICE_NOT_READY", "bootstrap")
        connection = row.get("connection")
        cfg = connection.get("config") if isinstance(connection, dict) else None
        if (
            not isinstance(cfg, dict)
            or cfg.get("type") != "CustomDatabase"
            or cfg.get("sourcePythonClass") != SOURCE_CLASS
        ):
            raise CatalogError("SERVICE_OWNERSHIP_UNVERIFIED", "bootstrap")
        return str(row["id"])

    def _missing_properties(self, string_id: str) -> list[tuple[str, Metadata]]:
        missing = []
        for entity, properties in PROPERTIES.items():
            obj = self.get("metadata/types", entity, "customProperties")
            if not obj or not obj.get("id"):
                raise CatalogError("MISSING_CATALOG_TYPE", "bootstrap")
            known = obj.get("customProperties")
            if known is None:
                known = []
            if not isinstance(known, list) or any(
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str)
                or not item["name"]
                or not isinstance(item.get("propertyType"), dict)
                or not isinstance(item["propertyType"].get("id"), str)
                or not item["propertyType"]["id"]
                for item in known
            ):
                raise CatalogError("INVALID_CATALOG_PROPERTIES", "bootstrap")
            for key, desc in properties.items():
                existing = [p for p in known if p.get("name") == key]
                if not existing:
                    missing.append(
                        (
                            obj["id"],
                            {
                                "name": key,
                                "description": desc,
                                "propertyType": {"id": string_id, "type": "type"},
                            },
                        )
                    )
                elif (
                    len(existing) != 1 or (existing[0].get("propertyType") or {}).get("id") != string_id
                ):
                    raise CatalogError("MISSING_OR_INCOMPATIBLE_PROPERTY", "bootstrap")
        return missing

    def init(self, service: str, *, register: bool = True) -> str:
        """Preflight ownership and all shared definitions before any mutation."""
        service_name(service)
        owner = self._service(service)
        if owner is None and not register:
            raise CatalogError("SERVICE_NOT_READY", "bootstrap")
        string = self.get("metadata/types", "string")
        if not string or not string.get("id"):
            raise CatalogError("MISSING_CATALOG_TYPE", "bootstrap")
        missing = self._missing_properties(string["id"])
        if missing and not register:
            raise CatalogError("MISSING_OR_INCOMPATIBLE_PROPERTY", "bootstrap")
        if owner is None:
            self.request(
                "POST",
                "/services/databaseServices",
                {
                    "name": service,
                    "serviceType": "CustomDatabase",
                    "connection": {
                        "config": {"type": "CustomDatabase", "sourcePythonClass": SOURCE_CLASS}
                    },
                },
            )
            owner = self._service(service)
            if owner is None:
                raise CatalogError("SERVICE_NOT_READY", "bootstrap")
        for entity_id, prop in missing:
            self.request("PUT", "/metadata/types/" + entity_id, prop)
        if missing and self._missing_properties(string["id"]):
            raise CatalogError("MISSING_OR_INCOMPATIBLE_PROPERTY", "bootstrap")
        return owner

    def create(self, record: Create) -> None:
        self.request("POST", "/" + record.kind, record.data)

    def patch(self, kind: str, old: Metadata, changes: list[Metadata]) -> None:
        if changes:
            # Server-side JSON Patch tests reject writes against a stale observed version.
            guard = [{"op": "test", "path": "/version", "value": old["version"]}]
            self.request("PATCH", f"/{kind}/{old['id']}", guard + changes)

    def read(self, table: str) -> Metadata | None:
        # Explicitly detect a soft-deleted name before a sink could restore it through upsert.
        path = "/tables/name/" + quote(table, safe="") + "?fields=extension,tags,owners&include=all"
        row = self.request("GET", path, missing=True)
        if row is not None and (
            not isinstance(row.get("id"), str)
            or not row["id"]
            or row.get("fullyQualifiedName") != table
            or (
                not row.get("deleted")
                and (
                    not isinstance(row.get("columns"), list)
                    or (not row["columns"] and DEFINITION in (row.get("extension") or {}))
                    or row.get("version") is None
                )
            )
        ):
            raise CatalogError("INVALID_ENTITY", "lookup")
        return row

    def parents(self, service: str, db: str, properties: Metadata | None) -> Records:
        key = fqn(service, db)
        row = self.get("databases", key, "extension")
        prop = compact(properties) if properties is not None else None
        if not row:
            doc: Metadata = {"name": db, "service": fqn(service)}
            if prop is not None:
                doc["extension"] = {"milvusDatabase": prop}
            yield Create("databases", doc)
        elif prop is not None and (row.get("extension") or {}).get("milvusDatabase") != prop:
            self.patch("databases", row, extension_ops(row, {"milvusDatabase": prop}))
        actual = self.get("databases", key, "extension")
        if (
            not actual
            or actual.get("deleted")
            or (prop is not None and (actual.get("extension") or {}).get("milvusDatabase") != prop)
        ):
            raise CatalogError("DATABASE_READBACK", "catalog")
        schema = fqn(service, db, "default")
        if not self.get("databaseSchemas", schema):
            yield Create("databaseSchemas", {"name": "default", "database": key})
            if not self.get("databaseSchemas", schema):
                raise CatalogError("SCHEMA_READBACK", "catalog")

    def write(
        self,
        service: str,
        definition: Metadata,
        old: Metadata | None,
        *,
        tags: list[Metadata] | None = None,
    ) -> VerifiedRecords:
        table = fqn(service, definition["database"], "default", definition["collection"])
        ext = {DEFINITION: compact(definition), VECTORS: summary(definition)}
        cols = [column(f) for f in definition["fields"]]
        expected = cols
        preserved: Metadata = {}
        if old is None:
            doc = {
                "databaseSchema": fqn(service, definition["database"], "default"),
                "name": definition["collection"],
                "columns": cols,
                "extension": ext,
            }
            if definition.get("description"):
                doc["description"] = definition["description"]
                preserved["description"] = definition["description"]
            if tags:
                doc["tags"] = tags
            yield Create("tables", doc)
        else:
            changes = extension_ops(old, ext)
            before = previous(
                old, definition["instance"], definition["database"], definition["collection"]
            )
            merged = merge_columns(old["columns"], cols, before["fields"], definition["fields"])
            expected = merged
            preserved = {**old, "extension": {**(old.get("extension") or {}), **ext}}
            if tags is not None:
                preserved["tags"] = tags
            if not columns_equal(old["columns"], merged, descriptions=True):
                changes.append({"op": "replace", "path": "/columns", "value": merged})
            if tags is not None and tag_names(tags) != tag_names(old.get("tags", [])):
                changes.append({"op": "add", "path": "/tags", "value": tags})
            if not changes:
                return old
            self.patch("tables", old, changes)
        actual = self.read(table)
        if (
            not actual
            or actual.get("deleted")
            or not columns_equal(actual["columns"], expected)
            or not annotations_preserved(actual, preserved)
            or not all(
                annotations_preserved(a, e) for a, e in zip(actual["columns"], expected, strict=True)
            )
            or any((actual.get("extension") or {}).get(k) != v for k, v in ext.items())
            or (old and old["id"] != actual["id"])
            or (tags is not None and tag_names(actual.get("tags", [])) != tag_names(tags))
        ):
            raise IncompleteMetadata("TABLE_READBACK", "catalog")
        return actual

    def _pages(
        self, base: str, *, include: Callable[[Metadata], bool] | None = None
    ) -> Iterator[Metadata]:
        seen: set[str] = set()
        received = expected = 0
        path = base
        while True:
            page = self.request("GET", path)
            if not isinstance(page, dict) or not isinstance(page.get("data"), list):
                raise CatalogError("INVALID_PAGE")
            rows = page["data"]
            if not all(isinstance(row, dict) for row in rows):
                raise CatalogError("INVALID_PAGE")
            paging = page.get("paging", {})
            if not isinstance(paging, dict):
                raise CatalogError("INVALID_PAGE")
            after = paging.get("after")
            if after is not None and not isinstance(after, str):
                raise CatalogError("INVALID_PAGE")
            if after and after in seen:
                raise CatalogError("PAGING_CYCLE")
            total = paging.get("total")
            if total is not None:
                if type(total) is not int or total < 0:
                    raise CatalogError("INVALID_PAGE")
                expected = max(expected, total)
            received += len(rows)
            if not after and received < expected:
                raise CatalogError("INCOMPLETE_PAGE")
            # A limited search can stop mid-page. Validate all rows and continuation before yielding.
            if include is not None:
                # Count raw rows for pagination, then check scope across this page before lookahead.
                rows = [row for row in rows if include(row)]
            yield from rows
            if not after:
                return
            seen.add(after)
            path = base + "&after=" + quote(after, safe="")

    def scan(self, service: str) -> Iterator[Metadata]:
        """OpenMetadata 2.0.5 does not scope /tables by service. Page per database."""
        service_name(service)
        for db in self._pages(
            "/databases?limit=100&service=" + quote(fqn(service), safe=""),
            include=partial(_routable_database, service=service),
        ):
            key = db["fullyQualifiedName"]
            yield from self._pages(
                "/tables?limit=100&fields=extension&database=" + quote(key, safe=""),
                include=partial(_in_database, service=service, database=key),
            )


def _in_service(entity: Metadata, service: str) -> bool:
    deleted = entity.get("deleted")
    if deleted is not None and not isinstance(deleted, bool):
        raise CatalogError("INVALID_PAGE")
    owner = entity.get("service")
    if deleted or owner is None:
        return False
    if not isinstance(owner, dict):
        raise CatalogError("INVALID_PAGE")
    name = owner.get("name")
    if name is not None and not isinstance(name, str):
        raise CatalogError("INVALID_PAGE")
    return name == service


def _routable_database(db: Metadata, service: str) -> bool:
    if not _in_service(db, service):
        return False
    key = db.get("fullyQualifiedName")
    if not isinstance(key, str) or not key.strip():
        raise CatalogError("INVALID_PAGE")
    return True


def _in_database(table: Metadata, service: str, database: str) -> bool:
    if not _in_service(table, service):
        return False
    key = table.get("fullyQualifiedName")
    if key is None:
        return False
    if not isinstance(key, str):
        raise CatalogError("INVALID_PAGE")
    return key.startswith(database + ".")


def extension_ops(old: Metadata, desired: Metadata) -> list[Metadata]:
    prev = old.get("extension") or {}
    if not prev:
        return [{"op": "add", "path": "/extension", "value": desired}]
    return [
        {"op": "add", "path": "/extension/" + k, "value": v}
        for k, v in desired.items()
        if prev.get(k) != v
    ]


def supported_format(definition: object) -> bool:
    """The JSON version must be integer 1, not true or 1.0."""
    return (
        isinstance(definition, dict)
        and type(definition.get("format")) is int
        and definition["format"] == 1
    )


def previous(
    old: Metadata | None, instance: str, db: str, name: str, *, allow_deleted: bool = False
) -> Metadata:
    if old is None:
        return {}
    if old.get("deleted") and not allow_deleted:
        raise CatalogError("SOFT_DELETED", "ownership")
    try:
        prev = json.loads(old["extension"][DEFINITION], object_pairs_hook=unique_json_members)
        if not supported_format(prev):
            raise ValueError
        if (prev["instance"], prev["database"], prev["collection"]) != (instance, db, name):
            raise ValueError
        if (
            not isinstance(prev.get("fields"), list)
            or not prev["fields"]
            or not isinstance(prev.get("id"), str)
        ):
            raise ValueError
        # Deletion recovery reads the identity and extension only, never replaces columns.
        if not allow_deleted and not complete_paths(old.get("columns"), prev["fields"]):
            raise IncompleteMetadata("INCOMPLETE_CATALOG_COLUMNS", "catalog")
        return prev
    except (ValueError, TypeError, KeyError):
        raise CatalogError("UNMANAGED_TABLE", "ownership") from None


def tag_names(tags: list[Metadata] | None) -> list[str]:
    return sorted(t["tagFQN"] for t in (tags or []))
