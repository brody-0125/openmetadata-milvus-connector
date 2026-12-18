"""Small deterministic doubles for the two protocol boundaries.

A missing operation fails the test. No network, SDK credentials or source rows are used.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections import Counter
from copy import deepcopy
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from om_milvus.catalog import PROPERTIES, http_error
from om_milvus.contracts import Metadata, ReadAction


def field(name, field_id, kind, **attributes):
    return {"name": name, "field_id": field_id, "type": kind, **attributes}


def dense(name="pattern", fid=102, dim=1536, kind="FLOAT_VECTOR"):
    return field(name, fid, kind, params={"dim": dim})


def collection(name="fabric", cid=9007199254740997):
    return {
        "collection_name": name,
        "collection_id": cid,
        "enable_dynamic_field": True,
        "auto_id": False,
        "fields": [
            field("id", 100, 5, is_primary=True),
            field("caption", 101, 21, params={"max_length": 320, "enable_analyzer": "true"}),
            dense(),
            dense("tone", 103, 768),
            dense("bits", 104, 256, "BINARY_VECTOR"),
            field("terms", 105, "SPARSE_FLOAT_VECTOR", is_function_output=True),
        ],
        "functions": [
            {
                "name": "caption_terms",
                "id": 2,
                "type": 1,
                "input_field_names": ["caption"],
                "input_field_ids": [101],
                "output_field_names": ["terms"],
                "output_field_ids": [105],
            }
        ],
        "properties": {"collection.ttl.seconds": "3600"},
    }


def indexes():
    return {
        "pattern_idx": {
            "field_name": "pattern",
            "index_name": "pattern_idx",
            "index_type": "HNSW",
            "metric_type": "IP",
            "params": {"M": 16, "efConstruction": "64"},
        },
        "tone_idx": {
            "field_name": "tone",
            "index_name": "tone_idx",
            "index_type": "IVF_FLAT",
            "metric_type": "COSINE",
            "nlist": "64",
        },
        "terms_idx": {
            "field_name": "terms",
            "index_name": "terms_idx",
            "index_type": "SPARSE_INVERTED_INDEX",
            "metric_type": "BM25",
        },
    }


class Directory:
    """Hand out DB-bound clients. The test may inject call-specific faults via before()."""

    def __init__(self, databases):
        self.databases = databases
        self.calls = Counter()
        self.detail = []
        self.connections = []
        self.aliases = {}
        self.properties = {}
        self.indexes = {}
        self.partitions = ["_default"]
        self.count = 7
        self.load_state = "NotLoad"
        self.mutex = threading.RLock()
        self.before = lambda action, db, kwargs: None

    def factory(self, **params: Any) -> Connection:
        assert params["dedicated"] is True
        assert params["timeout"] > 0
        db = params["db_name"]
        with self.mutex:
            self.calls["connect"] += 1
            self.before("connect", db, {})
            client = Connection(self, db)
            self.connections.append(client)
            return client

    def assert_closed(self):
        assert all(c.closed for c in self.connections)


class Connection:
    single_attempt_reads = True

    def __init__(self, source: Directory, db: str) -> None:
        self.source = source
        self.db = db
        self.closed = False

    def close(self) -> None:
        assert not self.closed
        self.closed = True
        with self.source.mutex:
            self.source.calls["close"] += 1
            self.source.before("close", self.db, {})

    def _call(self, action: ReadAction, **params: Any) -> Any:
        assert not self.closed
        assert params.pop("timeout") > 0
        assert params.pop("retry_times") == 0
        s = self.source
        with s.mutex:
            s.calls[action] += 1
            s.before(action, self.db, params)
            return deepcopy(self._respond(action, **params))

    def get_server_version(self, *, timeout: float, retry_times: int) -> str | Metadata:
        return self._call("get_server_version", timeout=timeout, retry_times=retry_times)

    def list_databases(self, *, timeout: float, retry_times: int) -> list[str]:
        return self._call("list_databases", timeout=timeout, retry_times=retry_times)

    def describe_database(self, *, db_name: str, timeout: float, retry_times: int) -> Metadata:
        return self._call(
            "describe_database", db_name=db_name, timeout=timeout, retry_times=retry_times
        )

    def list_collections(self, *, timeout: float, retry_times: int) -> list[str]:
        return self._call("list_collections", timeout=timeout, retry_times=retry_times)

    def describe_collection(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> Metadata:
        return self._call(
            "describe_collection",
            collection_name=collection_name,
            timeout=timeout,
            retry_times=retry_times,
        )

    def list_indexes(self, *, collection_name: str, timeout: float, retry_times: int) -> list[str]:
        return self._call(
            "list_indexes", collection_name=collection_name, timeout=timeout, retry_times=retry_times
        )

    def describe_index(
        self, *, collection_name: str, index_name: str, timeout: float, retry_times: int
    ) -> Metadata:
        return self._call(
            "describe_index",
            collection_name=collection_name,
            index_name=index_name,
            timeout=timeout,
            retry_times=retry_times,
        )

    def list_aliases(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> Metadata | list[str]:
        return self._call(
            "list_aliases", collection_name=collection_name, timeout=timeout, retry_times=retry_times
        )

    def describe_alias(self, *, alias: str, timeout: float, retry_times: int) -> Metadata:
        return self._call("describe_alias", alias=alias, timeout=timeout, retry_times=retry_times)

    def list_partitions(self, *, collection_name: str, timeout: float, retry_times: int) -> list[str]:
        return self._call(
            "list_partitions", collection_name=collection_name, timeout=timeout, retry_times=retry_times
        )

    def get_collection_stats(
        self, *, collection_name: str, timeout: float, retry_times: int
    ) -> Metadata:
        return self._call(
            "get_collection_stats",
            collection_name=collection_name,
            timeout=timeout,
            retry_times=retry_times,
        )

    def get_load_state(self, *, collection_name: str, timeout: float, retry_times: int) -> Metadata:
        return self._call(
            "get_load_state", collection_name=collection_name, timeout=timeout, retry_times=retry_times
        )

    def has_collection(self, *, collection_name: str, timeout: float, retry_times: int) -> bool:
        return self._call(
            "has_collection", collection_name=collection_name, timeout=timeout, retry_times=retry_times
        )

    def _respond(self, action, *, collection_name="", alias="", index_name="", db_name=""):
        s, db = self.source, self.db
        if action == "get_server_version":
            return "2.6.17"
        if action == "list_databases":
            return list(s.databases)
        if action == "describe_database":
            assert db_name == db
            return {"name": db, **s.properties.get(db, {})}
        if action == "list_collections":
            return list(s.databases[db])
        if action == "has_collection":
            return collection_name in s.databases[db]
        if action == "describe_alias":
            return {"db_name": db, "collection_name": s.aliases[db, alias]}
        if action == "describe_collection":
            s.detail.append((db, collection_name))
            return s.databases[db][collection_name]
        if action == "list_aliases":
            return {
                "aliases": [
                    a for (d, a), name in s.aliases.items() if d == db and name == collection_name
                ]
            }
        if action == "list_indexes":
            return list(s.indexes.get((db, collection_name), {}))
        if action == "describe_index":
            return s.indexes[db, collection_name][index_name]
        if action == "list_partitions":
            return list(s.partitions)
        if action == "get_collection_stats":
            return {"row_count": s.count}
        if action == "get_load_state":
            return {"state": s.load_state}
        raise AssertionError(f"Unexpected Milvus call {action}")


class MemoryCatalog:
    """Exercise real REST planning and readback against a narrow, in-memory catalog."""

    def __init__(self):
        self.mutex = threading.RLock()
        self.objects = {}
        self.calls = []
        self.edges = []
        self.before = lambda method, path, data: None
        self.after = lambda method, path, result: None
        self.add(
            "services/databaseServices",
            "samples",
            serviceType="CustomDatabase",
            connection={
                "config": {
                    "type": "CustomDatabase",
                    "sourcePythonClass": "om_milvus.source.MilvusSource",
                }
            },
        )
        self.add("metadata/types", "string", id="str-id")
        for entity, properties in PROPERTIES.items():
            self.add(
                "metadata/types",
                entity,
                customProperties=[
                    {"name": name, "propertyType": {"id": "str-id"}} for name in properties
                ],
            )

    def add(self, kind, fqn, **kwargs):
        assert (kind, fqn) not in self.objects
        item = {
            "id": str(uuid.uuid4()),
            "fullyQualifiedName": fqn,
            "name": fqn.rsplit(".", 1)[-1],
            "version": 0.1,
            "deleted": False,
            **kwargs,
        }
        self.objects[kind, fqn] = item
        return item

    def table(self, name="fabric", db="default"):
        return self.objects["tables", f"samples.{db}.default.{name}"]

    def definition(self, name="fabric", db="default"):
        return json.loads(self.table(name, db)["extension"]["milvusDefinition"])

    @property
    def writes(self):
        return [(m, k) for m, k in self.calls if m != "GET"]

    def request(self, method, path, data=None):
        with self.mutex:
            self.calls.append((method, path))
            self.before(method, path, data)
            result = deepcopy(self._respond(method, path, deepcopy(data)))
            self.after(method, path, result)
            return result

    def _respond(self, method, path, data):
        url = urlsplit(path)
        key = unquote(url.path.lstrip("/"))
        params = parse_qs(url.query)
        if method == "GET" and "/name/" in key:
            kind, fqn = key.split("/name/")
            item = self.objects.get((kind, fqn))
            if not item or (item.get("deleted") and params.get("include") != ["all"]):
                raise http_error(404)
            return item
        if method == "GET" and key in ("tables", "databases"):
            rows = [v for (k, n), v in self.objects.items() if k == key and not v["deleted"]]
            if params.get("database"):
                rows = [
                    v for v in rows if v["fullyQualifiedName"].startswith(params["database"][0] + ".")
                ]
            if params.get("service"):
                rows = [v for v in rows if v["service"]["name"] == params["service"][0]]
            return {"data": rows, "paging": {"total": len(rows)}}
        if method == "POST":
            if key == "services/databaseServices":
                return self.add(key, data["name"], **data)
            parent = {
                "databases": "service",
                "databaseSchemas": "database",
                "tables": "databaseSchema",
            }[key]
            fqn = data.pop(parent) + "." + data["name"]
            if (key, fqn) in self.objects:
                raise http_error(409)
            return self.add(key, fqn, service={"name": fqn.split(".")[0]}, **data)
        if key.startswith("lineage/table/") and method == "GET":
            return {"upstreamEdges": self.edges}
        if key == "lineage" and method == "PUT":
            edge = data["edge"]
            stored = {k: edge[k]["id"] for k in ("fromEntity", "toEntity")}
            if "lineageDetails" in edge:
                stored["lineageDetails"] = edge["lineageDetails"]
            self.edges.append(stored)
            return {}
        kind, uid = key.rsplit("/", 1)
        obj = next((v for (k, n), v in self.objects.items() if k == kind and v["id"] == uid), None)
        if obj is None:
            raise http_error(404)
        if method == "GET":
            return obj
        if method == "DELETE":
            assert kind == "tables" and params == {"hardDelete": ["false"], "recursive": ["false"]}
            obj["deleted"] = True
            return {}
        if method == "PUT" and kind == "metadata/types":
            obj["customProperties"].append(data)
            return obj
        if method == "PATCH":
            assert data[0]["op"] == "test" and data[0]["path"] == "/version"
            if obj["version"] != data[0]["value"]:
                raise http_error(409)
            patch = deepcopy(obj)
            for op in data[1:]:
                keys = op["path"].strip("/").split("/")
                parent = patch
                for prop in keys[:-1]:
                    parent = parent[prop]
                assert op["op"] in {"add", "replace"}
                parent[keys[-1]] = op["value"]
            patch["version"] = round(obj["version"] + 0.1, 1)
            obj.update(patch)
            return obj
        raise AssertionError((method, path))
