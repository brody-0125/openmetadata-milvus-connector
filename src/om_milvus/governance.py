"""Optional local model declarations, owned tags and explicit upstream edges."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .catalog import Catalog
from .config import Options, unique_json_members
from .continuity import compatible_paths
from .contracts import Bundle, Metadata
from .errors import CatalogError, ConfigurationError, IncompleteMetadata
from .model import compact, plain_text, safe_atom, vectors

REGISTRY_BYTES = 4 * 1024 * 1024
REGISTRY_ITEMS = 10_000
_FQN_PART = r'(?:[^".]+|"[^"]*\.[^"]*")'


def _registry_fqn(value: object) -> bool:
    # Count each quote toward the atom limit without changing the catalog lookup key.
    if not isinstance(value, str) or not safe_atom(value.replace('"', ".")):
        return False
    return '"' not in value or re.fullmatch(rf"{_FQN_PART}(?:\.{_FQN_PART})*", value) is not None


def registry(path: str) -> dict[str, list[Metadata]]:
    if not path:
        return {}
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(REGISTRY_BYTES + 1)
        if len(raw) > REGISTRY_BYTES:
            raise ConfigurationError("REGISTRY_LIMIT")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_json_members)
        if not isinstance(data, dict):
            raise ValueError
        if (
            len(data) > REGISTRY_ITEMS
            or sum(len(items) for items in data.values() if isinstance(items, list)) > REGISTRY_ITEMS
        ):
            raise ConfigurationError("REGISTRY_LIMIT")
        for key, items in data.items():
            if not isinstance(key, str) or not isinstance(items, list):
                raise ValueError
            for r in items:
                if not isinstance(r, dict) or set(r) - {
                    "path",
                    "provider",
                    "model",
                    "version",
                    "dimension",
                    "upstream",
                    "pipeline",
                    "fieldId",
                }:
                    raise ValueError
                if (
                    not isinstance(r["path"], list)
                    or not r["path"]
                    or not all(plain_text(p) for p in r["path"])
                ):
                    raise ValueError
                if "fieldId" in r and (
                    not isinstance(r["fieldId"], str)
                    or not r["fieldId"].isascii()
                    or not r["fieldId"].isdigit()
                ):
                    raise ValueError
                if "dimension" in r and (type(r["dimension"]) is not int or r["dimension"] <= 0):
                    raise ValueError
                for k in ("provider", "model", "version"):
                    if k in r and not safe_atom(r[k]):
                        raise ValueError
                for k in ("upstream", "pipeline"):
                    if k in r and not _registry_fqn(r[k]):
                        raise ValueError
                if "model" not in r and "upstream" not in r:
                    raise ValueError
                if "pipeline" in r and "upstream" not in r:
                    raise ValueError
        return data
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ConfigurationError("INVALID_REGISTRY") from None


def enrich(
    bundle: Bundle, prev: Metadata, table: str, o: Options, entries: dict[str, list[Metadata]]
) -> None:
    d = bundle.data
    vecs = {tuple(f["path"]): f for f in vectors(d)}
    if not o.registryPath and prev.get("declarations"):
        compatible = compatible_paths(prev, d)
        d["declarations"] = [
            r
            for r in prev["declarations"]
            if tuple(r["path"]) in compatible
            and tuple(r["path"]) in vecs
            and vecs[tuple(r["path"])]["id"] == r.get("fieldId")
        ]
    if o.registryPath:
        d["declarations"] = []
        declared = {tuple(r["path"]) for r in prev.get("declarations", [])}
        stable = compatible_paths(prev, d)
        for r in entries.get(table, []):
            v = vecs.get(tuple(r["path"]))
            if (
                not v
                or ("dimension" in r and r["dimension"] != v.get("dimension"))
                or ("fieldId" in r and r["fieldId"] != v["id"])
            ):
                bundle.warnings.append("MODEL_DIMENSION_OR_PATH_CONFLICT")
                continue
            path = tuple(r["path"])
            if path in declared and path not in stable and not r.get("fieldId"):
                raise IncompleteMetadata("REGISTRY_REBIND_REQUIRED", "registry")
            if any(
                (r.get(k) and fn.get(k) and r[k] != fn[k])
                for fn in v["functions"]
                if v["path"] in fn["outputs"]
                for k in ("model", "provider")
            ):
                bundle.warnings.append("MODEL_DECLARATION_CONFLICT")
                continue
            d["declarations"].append({**r, "origin": "registry", "fieldId": v["id"]})
    if len(compact(d).encode()) > o.maxDefinitionBytes:
        parts = d.get("partitionDetails")
        if parts:
            parts.update(names=[], collected=0, omitted=parts["total"])
            bundle.warnings.append("PARTITIONS_OMITTED")
        if len(compact(d).encode()) > o.maxDefinitionBytes:
            raise IncompleteMetadata("DEFINITION_LIMIT", "schema")


def tag_labels(old: Metadata | None, bundle: Bundle, o: Options) -> list[Metadata] | None:
    if not o.enableAutomaticVectorTags:
        return None
    items = [
        t
        for t in ((old or {}).get("tags") or [])
        if not (
            t.get("labelType") == "Automated"
            and t.get("source", "Classification") == "Classification"
            and t["tagFQN"].startswith("MilvusVector.")
        )
    ]
    names = {t["tagFQN"] for t in items}
    for k in sorted({f["type"] for f in vectors(bundle.data)}):
        name = "MilvusVector." + k
        if name not in names:
            items.append(
                {
                    "tagFQN": name,
                    "source": "Classification",
                    "labelType": "Automated",
                    "state": "Confirmed",
                }
            )
    return items


def _upstream_edges(catalog: Catalog, target: str) -> dict[str, str | None]:
    path = "/lineage/table/" + target + "?upstreamDepth=1&downstreamDepth=0"
    result = catalog.request("GET", path)
    if not result or not isinstance(result.get("upstreamEdges"), list):
        raise CatalogError("LINEAGE_READBACK", "lineage")
    found: dict[str, str | None] = {}
    for edge in result["upstreamEdges"]:
        if edge["toEntity"] != target:
            continue
        key = edge["fromEntity"]
        value = ((edge.get("lineageDetails") or {}).get("pipeline") or {}).get("id")
        if key in found and value != found[key]:
            raise IncompleteMetadata("LINEAGE_PIPELINE_CONFLICT", "lineage")
        found[key] = value
    return found


def _resolve_edges(catalog: Catalog, target: str, bundle: Bundle) -> dict[str, str | None]:
    tables: dict[str, str] = {}
    pipelines: dict[str, str] = {}
    expected: dict[str, str | None] = {}
    for declaration in bundle.data.get("declarations", []):
        upstream = declaration.get("upstream")
        if not upstream:
            continue
        if upstream not in tables:
            source = catalog.get("tables", upstream)
            if not source or source["id"] == target:
                raise CatalogError("UPSTREAM_NOT_RESOLVED", "lineage")
            tables[upstream] = source["id"]
        key = tables[upstream]
        pipeline = declaration.get("pipeline")
        if pipeline and pipeline not in pipelines:
            item = catalog.get("pipelines", pipeline)
            if not item:
                raise CatalogError("PIPELINE_NOT_RESOLVED", "lineage")
            pipelines[pipeline] = item["id"]
        value = pipelines[pipeline] if pipeline else None
        if expected.get(key) and value and value != expected[key]:
            raise IncompleteMetadata("LINEAGE_PIPELINE_CONFLICT", "lineage")
        expected[key] = value or expected.get(key)
    return expected


def lineage(catalog: Catalog, entity: Metadata, bundle: Bundle, o: Options) -> None:
    if not o.enableLineage:
        return
    target = entity["id"]
    expected = _resolve_edges(catalog, target, bundle)
    if not expected:
        return
    existing = _upstream_edges(catalog, target)
    missing = []
    for key, pipeline in expected.items():
        if key not in existing:
            missing.append(key)
        elif pipeline and pipeline != existing[key]:
            raise IncompleteMetadata("LINEAGE_PIPELINE_CONFLICT", "lineage")
    for key in missing:
        edge: Metadata = {
            "fromEntity": {"id": key, "type": "table"},
            "toEntity": {"id": target, "type": "table"},
        }
        if expected[key]:
            edge["lineageDetails"] = {"pipeline": {"type": "pipeline", "id": expected[key]}}
        catalog.request("PUT", "/lineage", {"edge": edge})
    if missing:
        actual = _upstream_edges(catalog, target)
        for key, pipeline in expected.items():
            if key not in actual or (pipeline and actual[key] != pipeline):
                raise CatalogError("LINEAGE_READBACK", "lineage")
