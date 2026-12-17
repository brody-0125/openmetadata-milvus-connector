"""Keep disabled metadata only when it still refers to the same declared field."""

from __future__ import annotations

from .config import Options
from .contracts import Metadata
from .model import walk


def compatible_paths(before: Metadata, after: Metadata) -> set[tuple[str, ...]]:
    previous = {tuple(f["path"]): f for f in walk(before.get("fields", []))}
    allowed = set()
    for fld in walk(after["fields"]):
        path = tuple(fld["path"])
        old = previous.get(path)
        if (
            old
            and (len(path) == 1 or path[:-1] in allowed)
            and all(
                old.get(key) == fld.get(key)
                for key in ("id", "type", "elementType", "dimension", "cardinality")
            )
        ):
            allowed.add(path)
    return allowed


def retain(before: Metadata, after: Metadata, o: Options) -> Metadata:
    """Filter the fallback values, without altering the prior snapshot or its digest."""
    if not before.get("fields"):
        return before
    paths = compatible_paths(before, after)
    safe = before.copy()
    if "indexes" in before:
        safe["indexes"] = [i for i in before["indexes"] if tuple(i["path"]) in paths]
    if not o.includeFunctions and "functions" in before:
        safe["functions"] = [
            fn
            for fn in before["functions"]
            if all(tuple(path) in paths for path in (*fn["inputs"], *fn["outputs"]))
        ]
    preserve = []
    if not o.includeDescriptions:
        if "description" in before:
            after["description"] = before["description"]
        preserve.append("description")
    if not o.includeDefaultValues:
        preserve.append("defaultValue")
    if not o.includeAnalyzerParams:
        preserve.extend(("enable_analyzer", "enable_match", "analyzer"))
    if preserve:
        fields = {tuple(f["path"]): f for f in walk(before["fields"])}
        for fld in walk(after["fields"]):
            path = tuple(fld["path"])
            if path in paths:
                fld.update({key: fields[path][key] for key in preserve if key in fields[path]})
    return safe
