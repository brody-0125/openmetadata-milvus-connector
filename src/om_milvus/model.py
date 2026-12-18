"""Loss-aware, allow-listed transformations. No SDK or network access here."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Any, TypeAlias

from .config import Options, identifier
from .contracts import Metadata
from .errors import InvalidMetadata, Problem
from .projection import DENSE
from .projection import SCALAR as SCALAR
from .projection import column as column

TYPES = {
    0: "NONE",
    1: "BOOL",
    2: "INT8",
    3: "INT16",
    4: "INT32",
    5: "INT64",
    10: "FLOAT",
    11: "DOUBLE",
    20: "STRING",
    21: "VARCHAR",
    22: "ARRAY",
    23: "JSON",
    24: "GEOMETRY",
    26: "TIMESTAMPTZ",
    100: "BINARY_VECTOR",
    101: "FLOAT_VECTOR",
    102: "FLOAT16_VECTOR",
    103: "BFLOAT16_VECTOR",
    104: "SPARSE_FLOAT_VECTOR",
    105: "INT8_VECTOR",
    106: "_ARRAY_OF_VECTOR",
    200: "_ARRAY_OF_STRUCT",
    201: "STRUCT",
    999: "UNKNOWN",
}
FUNCTIONS = {0: "UNKNOWN", 1: "BM25", 2: "TEXTEMBEDDING", 3: "RERANK", 4: "MINHASH"}
VECTORS = (*DENSE, "BINARY_VECTOR", "SPARSE_FLOAT_VECTOR")
_BOOL_ATTR = {
    "nullable": "nullable",
    "is_primary": "primary",
    "is_partition_key": "partitionKey",
    "is_clustering_key": "clusteringKey",
    "auto_id": "autoId",
    "is_function_output": "functionOutput",
}
_INDEX_KEYS = (
    "M",
    "efConstruction",
    "nlist",
    "m",
    "nbits",
    "n_trees",
    "drop_ratio_build",
    "inverted_index_algo",
    "json_path",
    "json_cast_type",
    "json_cast_function",
    "json_path_ops",
    "with_raw_data",
    "indexoffsetcache.enabled",
    "refine",
    "refine_type",
    "intermediate_graph_degree",
    "graph_degree",
    "sq_type",
)
_PROPERTIES = (
    "collection.ttl.seconds",
    "ttl_seconds",
    "timezone",
    "mmap.enabled",
    "partitionkey.isolation",
    "partition_key_isolation",
    "allow_insert_auto_id",
    "database.replica.number",
    "database.resource_groups",
    "database.force.deny.writing",
    "database.force.deny.reading",
    "database.timezone",
)
_ID = re.compile(r"[0-9]+")
_ATOM = re.compile(r"[\w. :/+@-]{1,180}")
_SENSITIVE = re.compile(
    r"(?i)\b(?:authorization|bearer|access[_ -]?key|api[_ -]?key|password|secret|token|private key)\b"
)


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(compact(value).encode()).hexdigest()


def decimal_id(value: object) -> str:
    if type(value) not in (int, str) or not _ID.fullmatch(str(value)):
        raise InvalidMetadata("MISSING_OR_INVALID_ID", "identity")
    return str(int(str(value)))


def enum_name(value: object, table: dict[int, str] = TYPES) -> str:
    if type(value) is bool or value is None:
        raise InvalidMetadata("MISSING_ENUM", "normalize")
    v = str(getattr(value, "name", value)).split(".")[-1].upper()
    if v.isdigit():
        return table.get(int(v), v)
    if not re.fullmatch(r"[A-Z0-9_]{1,96}", v):
        raise InvalidMetadata("INVALID_ENUM", "normalize")
    return v


def props(d: dict | None) -> dict:
    if d is not None and not isinstance(d, dict):
        raise InvalidMetadata("INVALID_PROPERTIES", "schema")
    return {
        k: v
        for k, v in (d or {}).items()
        if k in _PROPERTIES and (type(v) in (int, bool, float) or plain_text(v))
    }


def integer(x: Any) -> int:
    if not _ID.fullmatch(str(x)):
        raise InvalidMetadata("INVALID_NUMBER", "normalize")
    return int(x)


def boolean(x: object) -> bool | None:
    if str(x).lower() in ("true", "false"):
        return str(x).lower() == "true"
    return None


def plain_text(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 2048
        and not _SENSITIVE.search(value)
        and "<" not in value
        and ">" not in value
    )


def _value(default: Any) -> bool | int | float | str | None:
    if isinstance(default, dict):
        items = [
            v
            for k, v in default.items()
            if k
            in (
                "boolData",
                "intData",
                "longData",
                "floatData",
                "doubleData",
                "stringData",
                "bool_data",
                "int_data",
                "long_data",
                "float_data",
                "double_data",
                "string_data",
            )
        ]
        if len(items) != 1:
            return None
        default = items[0]
    if hasattr(default, "WhichOneof"):
        key = default.WhichOneof("data")
        return getattr(default, key) if key else None
    return default if type(default) in (bool, str, float, int) else None


def safe_atom(value: Any) -> bool:
    return plain_text(value) and bool(_ATOM.fullmatch(value))


def analyzer(raw: object) -> Metadata:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}

    def short(k: object) -> bool:
        return isinstance(k, str) and bool(_ATOM.fullmatch(k)) and not _SENSITIVE.search(k)

    out = {
        k: raw[k]
        for k in ("type", "tokenizer", "by_field", "default", "default_analyzer", "analyzer")
        if short(raw.get(k))
    }
    for k in ("mapping", "analyzers", "alias"):
        if isinstance(raw.get(k), dict):
            vals = {
                a: b if short(b) else b.get("type") if isinstance(b, dict) else None
                for a, b in raw[k].items()
                if short(a)
            }
            out[k] = {a: b for a, b in vals.items() if short(b)}
    return out


def _field(f: dict, parent: list[str], repeated: bool, o: Options) -> dict:
    if not isinstance(f, dict) or not isinstance(f.get("params", {}), dict):
        raise InvalidMetadata("INVALID_FIELD", "schema")
    name = identifier(f.get("name"))
    params = f.get("params", {})
    raw_kind = f.get("type", f.get("data_type"))
    children = f.get("fields") or f.get("struct_fields") or f.get("struct_array_fields") or []
    kind = (
        enum_name(raw_kind)
        if raw_kind is not None
        else "ARRAY_OF_STRUCT"
        if children
        else enum_name(None)
    )
    element = f.get("element_type", params.get("element_type"))
    el = enum_name(element) if element is not None else None
    item: Metadata = {
        "name": name,
        "id": decimal_id(f.get("field_id", f.get("id"))),
        "path": [*parent, name],
        "type": kind,
        "pathKind": "DECLARED",
    }
    for k, out in _BOOL_ATTR.items():
        if k in f:
            item[out] = boolean(f[k])
    if el:
        item["elementType"] = el
    if o.includeDescriptions and plain_text(f.get("description")):
        item["description"] = f["description"]
    if o.includeDefaultValues:
        value = _value(f.get("default_value"))
        if value is not None and (not isinstance(value, str) or value == "" or plain_text(value)):
            item["defaultValue"] = value
    for k, attr in [("max_length", "maxLengthBytes"), ("max_capacity", "maxCapacity")]:
        if k in params:
            item[attr] = integer(params[k])
    if kind == "VARCHAR" and o.includeAnalyzerParams:
        for key in ("enable_analyzer", "enable_match"):
            if key in params:
                item[key] = boolean(params[key])
        if "analyzer_params" in params:
            item["analyzer"] = analyzer(params["analyzer_params"])
    if children:
        array = kind in ("_ARRAY_OF_STRUCT", "ARRAY_OF_STRUCT", "ARRAY") or "struct_array_fields" in f
        item["type"] = "ARRAY_OF_STRUCT" if array else "STRUCT"
        item["children"] = _fields(children, item["path"], repeated or array, o)
        if array:
            # Some SDKs encode repeated values as vectors or scalar arrays on each child.
            # Move capacity to the struct where the public schema records it.
            item["elementType"] = "STRUCT"
            for child in item["children"]:
                if "maxCapacity" not in child:
                    continue
                cap = child.pop("maxCapacity")
                if item.setdefault("maxCapacity", cap) != cap:
                    raise InvalidMetadata("CONFLICTING_STRUCT_CAPACITY", "schema")
                if child["type"] == "ARRAY" and "elementType" in child:
                    child["type"] = child.pop("elementType")
    elif kind in ("_ARRAY_OF_STRUCT", "ARRAY_OF_STRUCT", "STRUCT") or (
        kind == "ARRAY" and el == "STRUCT"
    ):
        raise InvalidMetadata("EMPTY_OR_INVALID_FIELDS", "schema")
    if kind in ("ARRAY", "_ARRAY_OF_VECTOR", "ARRAY_OF_VECTOR") and el in VECTORS:
        if repeated:
            item.pop("elementType", None)
        else:
            item["containerType"] = "ARRAY"
        kind = el
        item["type"] = el
        repeated = True
    if kind in VECTORS:
        item["cardinality"] = "REPEATED" if repeated else "SINGLE"
        if kind != "SPARSE_FLOAT_VECTOR":
            dim = integer(params.get("dim", f.get("dim")))
            if dim < 1 or (kind == "BINARY_VECTOR" and dim % 8):
                raise InvalidMetadata("INVALID_VECTOR_DIMENSION", "schema")
            item.update(dimension=dim, unit="BIT" if kind == "BINARY_VECTOR" else "ELEMENT")
    return item


def _fields(values: object, parent: list[str], rep: bool, o: Options) -> list[Metadata]:
    by_id: dict[str, Metadata] = {}
    names = set()
    if not isinstance(values, list) or not values:
        raise InvalidMetadata("EMPTY_OR_INVALID_FIELDS", "schema")
    for f in values:
        v = _field(f, parent, rep, o)
        prev = by_id.get(v["id"])
        if prev == v:
            continue
        if prev or v["name"] in names:
            raise InvalidMetadata("CONFLICTING_FIELD_PATH", "schema")
        by_id[v["id"]] = v
        names.add(v["name"])
    return list(by_id.values())


def walk(fields: list[Metadata]) -> Iterator[Metadata]:
    for f in fields:
        yield f
        yield from walk(f.get("children", []))


def definition(raw: dict, db: str, o: Options) -> dict:
    if not isinstance(raw.get("fields"), list):
        raise InvalidMetadata("EMPTY_OR_INVALID_FIELDS", "schema")
    fields = raw["fields"].copy()
    for key in ("struct_fields", "struct_array_fields"):
        extra = raw.get(key, [])
        if not isinstance(extra, list) or not all(isinstance(f, dict) for f in extra):
            raise InvalidMetadata("INVALID_STRUCT_FIELDS", "schema")
        fields.extend({"type": "ARRAY_OF_STRUCT", **f} for f in extra)
    d = {
        "format": 1,
        "instance": o.instance,
        "database": identifier(db),
        "collection": identifier(raw["collection_name"]),
        "id": decimal_id(raw.get("collection_id")),
        "fields": _fields(fields, [], False, o),
        "properties": props(raw.get("properties")),
    }
    if o.includeDescriptions and plain_text(raw.get("description")):
        d["description"] = raw["description"]
    for key in (
        "auto_id",
        "enable_dynamic_field",
        "enable_namespace",
        "num_shards",
        "num_partitions",
        "consistency_level",
        "consistency_level_name",
        "created_timestamp",
        "update_timestamp",
    ):
        if key in raw and type(raw[key]) in (bool, str, int):
            d[key] = decimal_id(raw[key]) if key.endswith("timestamp") else raw[key]
    if d.get("enable_dynamic_field"):
        d["dynamic"] = {"path": ["$meta"], "pathKind": "DYNAMIC"}
    return d


FieldPath: TypeAlias = tuple[str, ...]


class FieldLookup:
    """One schema snapshot. Duplicate paths never resolve to an arbitrary field."""

    def __init__(self, fields: list[Metadata]) -> None:
        self._by_path: dict[FieldPath, Metadata | None] = {}
        for field in walk(fields):
            key = tuple(field["path"])
            self._by_path[key] = None if key in self._by_path else field

    def resolve(self, name: object) -> Metadata:
        if isinstance(name, str):
            # Milvus 2.6 reports some nested indexes as tiles[patch].
            # Never interpret arbitrary JSON paths as declared field paths.
            match = re.fullmatch(r"([A-Za-z_]\w*)\[([A-Za-z_]\w*)\]", name, re.ASCII)
            key = match.groups() if match else tuple(name.split("."))
            field = self._by_path.get(key)
            if field is not None:
                return field
        raise InvalidMetadata("UNKNOWN_FIELD_REFERENCE", "normalize")


def functions(raw: list[Metadata], fields: list[Metadata] | FieldLookup) -> list[Metadata]:
    lookup = fields if isinstance(fields, FieldLookup) else FieldLookup(fields)
    result = []
    if not isinstance(raw, list):
        raise InvalidMetadata("INVALID_FUNCTIONS", "functions")
    for f in raw:
        if not isinstance(f, dict):
            raise InvalidMetadata("INVALID_FUNCTIONS", "functions")
        item: Metadata = {
            "name": identifier(f["name"]),
            "type": enum_name(f["type"], FUNCTIONS),
            "resolved": True,
        }
        if f.get("id") is not None:
            item["id"] = decimal_id(f["id"])
        for role in ("input", "output"):
            names = f.get(role + "_field_names", [])
            raw_ids = f.get(role + "_field_ids", [])
            # PyMilvus exposes protobuf repeated scalar containers on both tested server branches.
            if any(
                not isinstance(v, Sequence) or isinstance(v, (str, bytes, bytearray))
                for v in (names, raw_ids)
            ) or not all(isinstance(n, str) for n in names):
                raise InvalidMetadata("INVALID_FUNCTION_BINDING", "functions")
            ids = [decimal_id(n) for n in raw_ids]
            item[role + "Ids"] = ids
            if len(ids) != len(names) or not names:
                item["resolved"] = False
            item[role + "s"] = []
            for idx, name in enumerate(names):
                path = [identifier(p) for p in name.split(".")]
                item[role + "s"].append(path)
                try:
                    field = lookup.resolve(name)
                    if idx >= len(ids) or field["id"] != ids[idx]:
                        item["resolved"] = False
                except Problem:
                    item["resolved"] = False
        for key in ("model", "provider"):
            val = (f.get("params") or {}).get(key)
            if safe_atom(val):
                item[key] = val
        result.append(item)
    return sorted(result, key=lambda f: (f["name"], f.get("id", "")))


def index(raw: Metadata, fields: list[Metadata] | FieldLookup) -> Metadata:
    lookup = fields if isinstance(fields, FieldLookup) else FieldLookup(fields)
    opts = raw.get("params") or {}
    if isinstance(opts, str):
        opts = json.loads(opts)
    opts = {**opts, **raw}
    field = lookup.resolve(opts.get("field_name"))
    kind = enum_name(opts["index_type"], {})
    item = {
        "name": identifier(opts["index_name"]),
        "path": field["path"],
        "type": kind,
        "kind": "VECTOR" if field["type"] in VECTORS else "SCALAR",
    }
    if field["type"] == "JSON":
        item["kind"] = (
            "JSON_FLAT"
            if kind == "JSON_FLAT" or opts.get("json_cast_type", "").upper() == "JSON"
            else "JSON_PATH"
        )
    if opts.get("metric_type"):
        metric = enum_name(opts["metric_type"], {})
        item["metric"] = metric
        item["baseMetric"] = metric.removeprefix("MAX_SIM_")
        if metric.startswith("MAX_SIM_"):
            item["aggregation"] = "MAX_SIM"
    params = {}
    for k in _INDEX_KEYS:
        v = opts.get(k)
        if v is None or type(v) not in (bool, int, float, str):
            continue
        if k in (
            "M",
            "efConstruction",
            "nlist",
            "m",
            "nbits",
            "n_trees",
            "graph_degree",
            "intermediate_graph_degree",
        ):
            v = integer(v)
        if k == "drop_ratio_build":
            v = float(v)
        if isinstance(v, str) and not plain_text(v):
            continue
        params[k] = v
    item["params"] = params
    return item


def vectors(d: Metadata) -> Iterator[Metadata]:
    indexes: dict[FieldPath, list[Metadata]] = defaultdict(list)
    bindings: dict[FieldPath, list[Metadata]] = defaultdict(list)
    for idx in d.get("indexes", []):
        indexes[tuple(idx["path"])].append(idx)
    for fn in d.get("functions", []):
        if fn["resolved"]:
            # One appearance per function even when both roles reference the same path.
            paths = {tuple(p) for role in ("inputs", "outputs") for p in fn[role]}
            for path in paths:
                bindings[path].append(fn)
    for fld in walk(d["fields"]):
        if fld["type"] in VECTORS:
            key = tuple(fld["path"])
            yield {**fld, "indexes": indexes.get(key, []), "functions": bindings.get(key, [])}


def matching(
    d: Metadata,
    *,
    dimension: int | None = None,
    vector_type: str | None = None,
    metric: str | None = None,
    algorithm: str | None = None,
    function: str | None = None,
) -> Iterator[Metadata]:
    """A field must satisfy every filter. Metric and algorithm must even share an index."""
    for f in vectors(d):
        if dimension is not None and f.get("dimension") != dimension:
            continue
        if vector_type and vector_type.upper() != f["type"]:
            continue
        if function and not any(fn["type"] == function.upper() for fn in f["functions"]):
            continue
        if (metric or algorithm) and not any(
            (not metric or i.get("metric") == metric.upper())
            and (not algorithm or i["type"] == algorithm.upper())
            for i in f["indexes"]
        ):
            continue
        yield f


def summary(d: dict) -> str:
    lines = []
    for f in vectors(d):
        dimension = f" {f['dimension']} {f['unit']}" if "dimension" in f else ""
        terms = [f"{'.'.join(f['path'])} {f['type']}{dimension}"]
        for idx in f["indexes"]:
            terms.append(idx["type"])
            if idx.get("metric"):
                terms.append(idx["metric"])
        for fn in f["functions"]:
            if fn["type"] not in terms:
                terms.append(fn["type"])
        lines.append(" ".join(terms))
    return " | ".join(lines) or "No declared vector fields"
