"""Assemble one internally consistent collection. No catalog or state access."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from . import model
from .config import identifier
from .continuity import retain
from .contracts import Bundle, Metadata
from .errors import IncompleteMetadata, InvalidMetadata, Problem
from .reader import Meter as Meter
from .reader import Reader

_PAYLOAD_ERRORS = (Problem, TypeError, ValueError, KeyError, AttributeError, OverflowError)
_CHANGED = frozenset({"COLLECTION_CHANGED", "INDEX_SET_CHANGED", "STALE_ALIAS"})


def names(rows: Any) -> list[str]:
    if (
        not isinstance(rows, list)
        or not all(isinstance(n, str) for n in rows)
        or len(rows) != len(set(rows))
    ):
        raise InvalidMetadata("AMBIGUOUS_LIST", "discovery")
    return sorted(identifier(n) for n in rows)


def _status(value: Any) -> str:
    label = str(value)
    return label if re.fullmatch(r"[A-Za-z0-9_. ]{1,64}", label) else "UNKNOWN"


def _aliases(reader: Reader, name: str, raw: Metadata) -> list[str]:
    if "aliases" in raw:
        return names(raw["aliases"])
    result = reader.call("list_aliases", collection_name=name)
    # PyMilvus 2.6 declares list[str] but also returns a scoped alias response.
    if isinstance(result, list):
        return names(result)
    if result.get("db_name", reader.db) != reader.db or result.get("collection_name", name) != name:
        raise IncompleteMetadata("STALE_ALIAS", "aliases")
    return names(result["aliases"])


def _verify_aliases(reader: Reader, name: str, aliases: list[str]) -> None:
    for alias in aliases:
        obj = reader.call("describe_alias", alias=alias)
        if obj.get("collection_name") != name or obj.get("db_name", reader.db) != reader.db:
            raise IncompleteMetadata("STALE_ALIAS", "aliases")


def _indexes(reader: Reader, b: Bundle, prev: Metadata, lookup: model.FieldLookup) -> None:
    o = reader.o
    name = b.data["collection"]
    before = {i["name"]: i for i in prev.get("indexes", [])}
    listed = names(reader.call("list_indexes", collection_name=name))
    out = []
    state: dict[str, Metadata] = {}
    for n in listed:
        try:
            raw = reader.call("describe_index", collection_name=name, index_name=n)
            if not raw or raw.get("index_name") != n:
                raise InvalidMetadata("INDEX_CHANGED", "indexes")
            idx = model.index(raw, lookup)
            if (idx["kind"] == "SCALAR" and not o.includeScalarIndexes) or (
                idx["kind"].startswith("JSON") and not o.includeJsonIndexes
            ):
                # A dropped index name can be reused on another field.
                old = before.get(n)
                if old and old.get("kind") == idx["kind"] and old["path"] == idx["path"]:
                    out.append(old)
                state[n] = {"status": "DISABLED"}
                continue
            out.append(idx)
            state[n] = {"status": _status(raw.get("state", "UNKNOWN"))}
            if o.includeStatistics:
                for k in ("indexed_rows", "total_rows", "pending_index_rows"):
                    if raw.get(k) is not None:
                        state[n][k] = model.integer(raw[k])
        except _PAYLOAD_ERRORS as ex:
            if n in before:
                out.append(before[n])
            state[n] = {"status": "UNKNOWN"}
            b.problem("index:" + n, ex.code if isinstance(ex, Problem) else "INVALID_RESPONSE")
    if (before or listed) and names(reader.call("list_indexes", collection_name=name)) != listed:
        raise IncompleteMetadata("INDEX_SET_CHANGED", "indexes")
    listed_names = set(listed)
    for n, i in before.items():
        if n not in listed_names and (
            (i["kind"] == "SCALAR" and not o.includeScalarIndexes)
            or (i["kind"].startswith("JSON") and not o.includeJsonIndexes)
        ):
            out.append(i)
    b.data["indexes"] = sorted(out, key=lambda i: i["name"])
    b.observed["indexStates"] = state


def _partitions(reader: Reader, b: Bundle) -> None:
    o = reader.o
    if not o.includePartitionDetails:
        return
    raw = reader.call("list_partitions", collection_name=b.data["collection"])
    if not isinstance(raw, list):
        raise InvalidMetadata("INVALID_RESPONSE", "partitions")
    parts = names(raw)
    kept = parts[: o.maxPartitionsPerCollection]
    b.data["partitionDetails"] = {
        "total": len(parts),
        "collected": len(kept),
        "omitted": len(parts) - len(kept),
        "names": kept,
    }


def _scope(b: Bundle, prev: Metadata, key: str, enabled: bool, read: Callable[[], None]) -> None:
    if key in prev:
        b.data[key] = prev[key]
    if not enabled:
        b.observed[key] = {"status": "DISABLED"}
        return
    try:
        read()
        if key not in b.observed:
            b.observed[key] = {"status": "SUCCESS" if b.data.get(key) else "EMPTY"}
    except _PAYLOAD_ERRORS as ex:
        if isinstance(ex, Problem) and ex.code in _CHANGED:
            raise
        b.problem(key, ex.code if isinstance(ex, Problem) else "INVALID_RESPONSE")


def _observe(reader: Reader, b: Bundle) -> None:
    """Keep operational estimates out of the stable definition."""
    o = reader.o
    name = b.data["collection"]
    observations: list[tuple[Literal["get_collection_stats", "get_load_state"], bool]] = [
        ("get_collection_stats", o.includeStatistics),
        ("get_load_state", o.includeLoadState),
    ]
    for action, enabled in observations:
        if not enabled:
            continue
        try:
            r = reader.call(action, collection_name=name)
            if action == "get_collection_stats":
                b.observed["statistics"] = {
                    "source": action,
                    "entityCount": model.integer(r["row_count"])
                    if r.get("row_count") is not None
                    else None,
                    "vectorCount": None,
                    "approximate": True,
                }
            else:
                b.observed["loadState"] = _status(r["state"])
        except _PAYLOAD_ERRORS as ex:
            b.problem(action, ex.code if isinstance(ex, Problem) else "INVALID_RESPONSE")


@dataclass(slots=True)
class _Description:
    raw: Metadata
    data: Metadata
    lookup: model.FieldLookup
    bindings: list[Metadata] | None
    signature: str


def _describe(reader: Reader, name: str) -> _Description:
    raw = reader.call("describe_collection", collection_name=name)
    if not isinstance(raw, dict) or raw.get("collection_name") != name:
        raise IncompleteMetadata("COLLECTION_CHANGED", "identity")
    definition = model.definition(raw, reader.db, reader.o)
    if not reader.o.includePartitions:
        definition.pop("num_partitions", None)
    lookup = model.FieldLookup(definition["fields"])
    bindings = None
    shape: Metadata = {"schema": definition}
    if reader.o.includeFunctions and "functions" in raw:
        bindings = model.functions(raw["functions"], lookup)
        shape["functions"] = bindings
    return _Description(raw, definition, lookup, bindings, model.digest(shape))


def build(reader: Reader, name: str, prev: Metadata) -> Bundle:
    o = reader.o
    description = _describe(reader, name)
    raw, d, signature = description.raw, description.data, description.signature
    if prev and prev.get("id") != d["id"]:
        raise InvalidMetadata("COLLECTION_RECREATED", "identity")
    prev = retain(prev, d, o)
    b = Bundle(d)
    b.observed["schemaHash"] = signature
    for fld in model.walk(d["fields"]):
        if fld["type"] not in (*model.SCALAR, *model.DENSE, "ARRAY_OF_STRUCT"):
            b.warnings.append("UNKNOWN_FIELD_TYPE")

    def read_functions() -> None:
        if description.bindings is None:
            if prev.get("functions"):
                raise IncompleteMetadata("NOT_EXPOSED", "functions")
            b.observed["functions"] = {"status": "NOT_EXPOSED"}
            b.warnings.append("FUNCTIONS_NOT_EXPOSED")
            return
        d["functions"] = description.bindings
        if any(not f["resolved"] for f in d["functions"]):
            b.warnings.append("UNRESOLVED_FUNCTION")

    def read_aliases() -> None:
        aliases = _aliases(reader, name, raw)
        _verify_aliases(reader, name, aliases)
        # When the first description lacks aliases, the fallback list must be confirmed separately.
        if (
            ("aliases" not in raw or not o.verifyCollectionIdentity)
            and (aliases or prev.get("aliases"))
            and _aliases(reader, name, {}) != aliases
        ):
            raise IncompleteMetadata("STALE_ALIAS", "aliases")
        d["aliases"] = aliases

    _scope(b, prev, "functions", o.includeFunctions, read_functions)
    _scope(b, prev, "indexes", o.includeIndexes, lambda: _indexes(reader, b, prev, description.lookup))
    _scope(b, prev, "aliases", o.includeAliases, read_aliases)
    _scope(
        b,
        prev,
        "partitionDetails",
        o.includePartitions and o.includePartitionDetails,
        lambda: _partitions(reader, b),
    )
    if not o.includePartitions and "num_partitions" in prev:
        d["num_partitions"] = prev["num_partitions"]

    _observe(reader, b)
    if o.verifyCollectionIdentity:
        final = _describe(reader, name)
        current = final.raw
        if final.signature != signature:
            raise IncompleteMetadata("COLLECTION_CHANGED", "identity")
        if (
            o.includeAliases
            and not b.partial
            and ("aliases" in raw or "aliases" in current)
            and ("aliases" not in current or d["aliases"] != names(current["aliases"]))
        ):
            raise IncompleteMetadata("STALE_ALIAS", "aliases")
    for scope in ("indexes", "aliases"):
        if scope in d and b.observed[scope]["status"] in ("SUCCESS", "EMPTY"):
            b.observed[scope]["hash"] = model.digest(d[scope])
    return b


def extract(reader: Reader, name: str, prev: Metadata) -> Bundle:
    for attempt in range(reader.o.maxConsistencyRetries + 1):
        try:
            return build(reader, name, prev)
        except Problem as ex:
            if ex.code not in _CHANGED or attempt >= reader.o.maxConsistencyRetries:
                raise
            with reader.meter.lock:
                reader.meter.consistency_retries += 1
    raise AssertionError("Invalid consistency retry budget")
