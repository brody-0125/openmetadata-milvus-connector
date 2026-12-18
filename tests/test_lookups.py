"""Equivalence and deterministic scan counts, independent of hardware speed."""

import pytest

from om_milvus import model
from om_milvus.discovery import extract
from om_milvus.errors import InvalidMetadata
from om_milvus.reader import Meter, Reader

from .fakes import indexes


class Counted(list):
    visits = 0

    def __iter__(self):
        for item in super().__iter__():
            self.visits += 1
            yield item


@pytest.mark.parametrize("width", [1, 2, 4, 8, 64, 512])
def test_one_visit_per_index_function_and_field(width):
    fields = [{"type": "FLOAT_VECTOR", "path": [f"v{i}"], "id": str(i)} for i in range(width)]
    idx = [{"path": f["path"], "type": "HNSW", "metric": "IP"} for f in fields]
    functions = [
        {"inputs": [f["path"], f["path"]], "outputs": [f["path"]], "resolved": True, "type": "BM25"}
        for f in fields
    ]
    functions.append({"resolved": False, "type": "BM25"})
    raw = {"fields": Counted(fields), "indexes": Counted(idx), "functions": Counted(functions)}
    expected = []
    for f in fields:
        path = f["path"]
        expected.append(
            {
                **f,
                "indexes": [i for i in idx if i["path"] == path],
                "functions": [
                    fn
                    for fn in functions
                    if fn["resolved"] and (path in fn["inputs"] or path in fn["outputs"])
                ],
            }
        )
    assert list(model.vectors(raw)) == expected
    assert {key: seq.visits for key, seq in raw.items()} == {
        "fields": width,
        "indexes": width,
        "functions": width + 1,
    }

    schema = Counted(fields)
    lookup = model.FieldLookup(schema)
    for field in fields:
        name = field["path"][0]
        assert lookup.resolve(name) is field
        assert model.index({"field_name": name, "index_type": "HNSW", "index_name": name}, lookup)[
            "path"
        ] == [name]
    assert schema.visits == width


def test_nested_multiple_indexes_and_ambiguous_paths_stay_scoped():
    path = ["tiles", "patch"]
    child = {"path": path, "type": "FLOAT_VECTOR", "id": "3"}
    fields = [{"path": ["tiles"], "type": "ARRAY_OF_STRUCT", "children": [child]}]
    lookup = model.FieldLookup(fields)
    other = model.FieldLookup([child, child])
    with pytest.raises(InvalidMetadata, match="UNKNOWN_FIELD_REFERENCE"):
        other.resolve("tiles[patch]")
    assert lookup.resolve("tiles.patch") is lookup.resolve("tiles[patch]") is child
    d = {
        "fields": fields,
        "indexes": [
            {"path": path, "type": "HNSW", "metric": "IP"},
            {"path": path, "type": "FLAT", "metric": "COSINE"},
        ],
    }
    assert not list(model.matching(d, metric="COSINE", algorithm="HNSW"))
    assert next(model.matching(d, metric="COSINE", algorithm="FLAT"))["indexes"] == d["indexes"]


def test_discovery_reuses_same_lookup_for_functions_and_all_indexes(monkeypatch, directory, options):
    directory.indexes["default", "fabric"] = indexes()
    created = []
    original = model.FieldLookup

    class Tracked(original):
        def __init__(self, fields):
            super().__init__(fields)
            self.references = []
            created.append(self)

        def resolve(self, name):
            self.references.append(name)
            return super().resolve(name)

    monkeypatch.setattr(model, "FieldLookup", Tracked)
    with Reader(options, "default", Meter(), directory.factory) as reader:
        bundle = extract(reader, "fabric", {})
    assert not bundle.partial
    assert len(created) == 2  # one per description, including the final identity check
    assert created[0].references == ["caption", "terms", "pattern", "terms", "tone"]
    assert created[1].references == ["caption", "terms"]
    directory.assert_closed()
