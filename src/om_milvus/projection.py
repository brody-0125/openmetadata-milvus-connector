"""Project normalized fields to OpenMetadata columns without transferring annotations across identities."""

from __future__ import annotations

from .contracts import Metadata
from .errors import IncompleteMetadata

SCALAR = {
    "BOOL": "BOOLEAN",
    "INT8": "TINYINT",
    "INT16": "SMALLINT",
    "INT32": "INT",
    "INT64": "BIGINT",
    "FLOAT": "FLOAT",
    "DOUBLE": "DOUBLE",
    "STRING": "STRING",
    "VARCHAR": "VARCHAR",
    "ARRAY": "ARRAY",
    "JSON": "JSON",
    "GEOMETRY": "GEOMETRY",
    "TIMESTAMPTZ": "TIMESTAMPZ",
    "STRUCT": "STRUCT",
    "BINARY_VECTOR": "VARBINARY",
    "SPARSE_FLOAT_VECTOR": "UNKNOWN",
}
DENSE = ("FLOAT_VECTOR", "FLOAT16_VECTOR", "BFLOAT16_VECTOR", "INT8_VECTOR")


def column(f: dict) -> dict:
    k = f["type"]
    c = {"name": f["name"], "dataType": SCALAR.get(k, "UNKNOWN"), "dataTypeDisplay": k}
    if "description" in f:
        c["description"] = f["description"]
    if f.get("primary"):
        c["constraint"] = "PRIMARY_KEY"
    if "dimension" in f:
        c["dataTypeDisplay"] += f"({f['dimension']})"
    if k in DENSE:
        c.update(dataType="ARRAY", arrayDataType="TINYINT" if k == "INT8_VECTOR" else "FLOAT")
    if k == "ARRAY":
        c.update(arrayDataType=SCALAR.get(f.get("elementType", ""), "UNKNOWN"))
    if k == "ARRAY_OF_STRUCT":
        c.update(dataType="ARRAY", arrayDataType="STRUCT")
    if "children" in f:
        c["children"] = [column(ch) for ch in f["children"]]
    if k == "VARCHAR" and "maxLengthBytes" in f:
        c["dataLength"] = f["maxLengthBytes"]
    if k == "BINARY_VECTOR":
        c["dataLength"] = f["dimension"] // 8
    return c


def complete_paths(columns: object, fields: object) -> bool:
    """Require one stored column per prior field, including nested siblings."""
    if not isinstance(columns, list) or not isinstance(fields, list) or len(columns) != len(fields):
        return False
    previous: dict[str, Metadata] = {}
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get("name"), str):
            return False
        previous[field["name"]] = field
    if len(previous) != len(fields):
        return False
    for current in columns:
        if not isinstance(current, dict) or not isinstance(current.get("name"), str):
            return False
        original = previous.pop(current["name"], None)
        if original is None:
            return False
        children = current.get("children")
        if not complete_paths([] if children is None else children, original.get("children", [])):
            return False
    return not previous


def columns_equal(
    stored: list[Metadata], desired: list[Metadata], *, descriptions: bool = False
) -> bool:
    if len(stored) != len(desired):
        return False
    for actual, expected in zip(stored, desired, strict=True):
        if descriptions and (actual.get("description") or "") != (expected.get("description") or ""):
            return False
        for key in ("name", "dataType", "arrayDataType", "constraint", "dataLength"):
            if expected.get(key) != actual.get(key) and not (
                key == "dataLength" and key not in expected
            ):
                return False
        if (actual.get("dataTypeDisplay") or "").casefold() != expected.get(
            "dataTypeDisplay", ""
        ).casefold():
            return False
        if not columns_equal(
            actual.get("children") or [], expected.get("children") or [], descriptions=descriptions
        ):
            return False
    return True


_PRESERVE = (
    "description",
    "displayName",
    "tags",
    "customMetrics",
    "extension",
    "glossaryTerms",
    "owners",
)


def _references(items: list[Metadata]) -> set[tuple[str, str]]:
    """Ignore server enrichment and list order while retaining stable identities."""
    result: set[tuple[str, str]] = set()
    for item in items:
        for key in ("tagFQN", "id", "fullyQualifiedName", "name"):
            if item.get(key):
                result.add((key, str(item[key])))
                break
        else:
            raise IncompleteMetadata("ANNOTATION_READBACK", "catalog")
    return result


def _same_extension_value(actual: object, expected: object) -> bool:
    """Compare JSON values without treating booleans as the numbers 0 and 1."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same_extension_value(actual[key], value) for key, value in expected.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _same_extension_value(a, e) for a, e in zip(actual, expected, strict=True)
        )
    return actual == expected


def annotations_preserved(actual: Metadata, expected: Metadata) -> bool:
    for key in ("description", "displayName"):
        if expected.get(key) and expected[key] != actual.get(key):
            return False
    for key in ("tags", "owners", "glossaryTerms", "customMetrics"):
        if expected.get(key) and not _references(expected[key]).issubset(
            _references(actual.get(key) or [])
        ):
            return False
    if any(
        not _same_extension_value((actual.get("extension") or {}).get(k), v)
        for k, v in (expected.get("extension") or {}).items()
    ):
        return False
    # Structural equality, including sibling order, is checked before this comparison.
    return all(
        annotations_preserved(a, e)
        for a, e in zip(actual.get("children") or [], expected.get("children") or [], strict=True)
    )


def _curated(column: Metadata, original: Metadata) -> bool:
    """An ingested description alone is not evidence of a manual edit."""
    manual = column.get("description")
    return bool(
        (manual and manual != original.get("description")) or any(column.get(k) for k in _PRESERVE[1:])
    )


def _guard_removed(
    stored: dict[str, Metadata], originals: dict[str, Metadata], current: set[str]
) -> None:
    for name in stored.keys() - current:
        prior = stored[name]
        original = originals.get(name, {})
        if _curated(prior, original):
            raise IncompleteMetadata("CURATED_FIELD_CONFLICT", "ownership")
        _guard_removed(
            {c["name"]: c for c in prior.get("children") or []},
            {f["name"]: f for f in original.get("children") or []},
            set(),
        )


def merge_columns(
    old: list[Metadata],
    desired: list[Metadata],
    before: list[Metadata],
    after: list[Metadata],
    *,
    parent_changed: bool = False,
) -> list[Metadata]:
    """Match siblings by name and field ID at every depth, including struct ancestors."""
    stored = {c["name"]: c for c in old}
    originals = {f["name"]: f for f in before}
    _guard_removed(stored, originals, {f["name"] for f in after})
    result = []
    for col, fld in zip(desired, after, strict=True):
        name = col["name"]
        prior = stored.get(name, {})
        src = originals.get(name, {})
        changed = parent_changed or src.get("id") != fld["id"]
        if changed and _curated(prior, src):
            raise IncompleteMetadata("CURATED_FIELD_CONFLICT", "ownership")
        merged = col.copy()
        if not changed:
            merged.update({k: prior[k] for k in _PRESERVE if k in prior})
            previous_description = src.get("description")
            incoming_description = col.get("description")
            if (
                previous_description
                and incoming_description
                and prior.get("description") == previous_description
            ):
                merged["description"] = incoming_description
        if prior.get("children") and not col.get("children"):
            _guard_removed(
                {c["name"]: c for c in prior["children"]},
                {f["name"]: f for f in src.get("children", [])},
                set(),
            )
        if "children" in col:
            merged["children"] = merge_columns(
                prior.get("children") or [],
                col["children"],
                src.get("children", []),
                fld["children"],
                parent_changed=changed,
            )
        result.append(merged)
    return result
