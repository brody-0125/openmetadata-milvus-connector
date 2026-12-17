from __future__ import annotations

import json
from dataclasses import replace
from enum import IntEnum

import pytest

from om_milvus import model
from om_milvus.config import Problem

from .fakes import dense, field, indexes


def with_bindings(raw, options):
    d = model.definition(raw, "default", options)
    d["indexes"] = [model.index(i, d["fields"]) for i in indexes().values()]
    d["functions"] = model.functions(raw["functions"], d["fields"])
    return d


def test_structural_ids_and_dynamic_fields_round_trip(raw, options):
    raw.update(created_timestamp=449108080851238722, enable_namespace=True)
    data = json.loads(model.compact(model.definition(raw, "default", options)))
    assert data["id"] == "9007199254740997"
    assert data["created_timestamp"] == "449108080851238722"
    assert data["enable_namespace"] is True
    assert data["dynamic"] == {"path": ["$meta"], "pathKind": "DYNAMIC"}
    assert all(f["pathKind"] == "DECLARED" for f in data["fields"])
    assert all(isinstance(f["id"], str) for f in data["fields"])
    assert data["properties"] == {"collection.ttl.seconds": "3600"}
    assert "tenants" not in data and "createdAt" not in data


@pytest.mark.parametrize("value", [None, True, -1, 1.5, "2.0", "-7", "not an id"])
def test_invalid_identity_is_never_silently_coerced(raw, options, value):
    raw["collection_id"] = value
    with pytest.raises(Problem, match="INVALID_ID"):
        model.definition(raw, "default", options)


class Code(IntEnum):
    INT64 = 5


@pytest.mark.parametrize(
    ("kind", "storage"),
    [
        (Code.INT64, "BIGINT"),
        (5, "BIGINT"),
        ("5", "BIGINT"),
        ("int64", "BIGINT"),
        ("INT8", "TINYINT"),
        ("INT16", "SMALLINT"),
        ("INT32", "INT"),
        ("FLOAT", "FLOAT"),
        ("DOUBLE", "DOUBLE"),
        ("GEOMETRY", "GEOMETRY"),
        ("TIMESTAMPTZ", "TIMESTAMPZ"),
        ("BOOL", "BOOLEAN"),
        ("STRING", "STRING"),
        ("JSON", "JSON"),
        (34567, "UNKNOWN"),
    ],
)
def test_scalar_shapes_preserve_the_original_type(raw, options, kind, storage):
    raw["fields"] = [field("value", 1, kind)]
    data = model.definition(raw, "default", options)
    f = data["fields"][0]
    col = model.column(f)
    assert col["dataType"] == storage
    if storage == "UNKNOWN":
        assert col["dataTypeDisplay"] == str(kind)


def test_string_key_defaults_and_array_capacity(raw, options):
    raw["auto_id"] = True
    raw["properties"]["allow_insert_auto_id"] = "true"
    raw["fields"] = [
        field("id", 100, "VARCHAR", is_primary=True, auto_id=True, params={"max_length": "95"}),
        field(
            "names", 101, "ARRAY", element_type=21, params={"max_capacity": "36", "max_length": "120"}
        ),
        field("optional", 102, "BOOL", nullable=True),
        field("off", 103, "BOOL", default_value={"boolData": False}),
        field("zero", 104, "INT32", default_value={"intData": 0}),
        field("blank", 105, "VARCHAR", default_value={"stringData": ""}),
        field("unknown", 106, "STRING", default_value=None),
    ]
    d = model.definition(raw, "default", replace(options, includeDefaultValues=True))
    key, arr, nullable, off, zero, blank, unknown = d["fields"]
    assert d["auto_id"] and d["properties"]["allow_insert_auto_id"] == "true"
    assert key["primary"] and key["autoId"] and key["maxLengthBytes"] == 95
    assert model.column(key)["constraint"] == "PRIMARY_KEY"
    assert model.column(key)["dataLength"] == 95
    assert arr["maxCapacity"] == 36 and model.column(arr)["arrayDataType"] == "VARCHAR"
    assert nullable["nullable"] is True
    assert off["defaultValue"] is False and zero["defaultValue"] == 0 and blank["defaultValue"] == ""
    assert "defaultValue" not in unknown
    assert "defaultValue" not in model.definition(raw, "default", options)["fields"][3]


@pytest.mark.parametrize(
    ("kind", "element"),
    [
        ("FLOAT_VECTOR", "FLOAT"),
        ("FLOAT16_VECTOR", "FLOAT"),
        ("BFLOAT16_VECTOR", "FLOAT"),
        ("INT8_VECTOR", "TINYINT"),
    ],
)
def test_dense_vectors_preserve_dimensions_without_claiming_a_text_length(raw, options, kind, element):
    raw["fields"] = [dense(dim=128, kind=kind)]
    item = model.definition(raw, "default", options)["fields"][0]
    assert item["dimension"] == 128 and item["unit"] == "ELEMENT"
    col = model.column(item)
    assert col["arrayDataType"] == element and "dataLength" not in col
    assert col["dataTypeDisplay"] == kind + "(128)"


def test_binary_and_sparse_units(raw, options):
    d = model.definition(raw, "default", options)
    binary, sparse = d["fields"][-2:]
    assert binary["dimension"] == 256 and binary["unit"] == "BIT"
    assert model.column(binary)["dataLength"] == 32
    assert model.column(binary)["dataTypeDisplay"] == "BINARY_VECTOR(256)"
    assert "dimension" not in sparse and "unit" not in sparse
    assert model.column(sparse)["dataType"] == "UNKNOWN"
    assert not list(model.matching(d, function="BM25"))


@pytest.mark.parametrize("dim", [0, 1, 255, -1, None, 3.5, True])
def test_binary_dimension_must_be_positive_in_bits(raw, options, dim):
    raw["fields"] = [dense(kind="BINARY_VECTOR", dim=dim)]
    with pytest.raises(Problem):
        model.definition(raw, "default", options)


def test_nested_arrays_are_path_scoped_and_no_duplicate_columns(raw, options):
    row = field(
        "pieces",
        107,
        "ARRAY_OF_STRUCT",
        params={"max_capacity": "20"},
        fields=[field("pattern", 108, 106, element_type=101, params={"dim": 64})],
    )
    raw["fields"].append(row)
    a = model.definition(raw, "default", options)
    raw["struct_fields"] = [row]
    b = model.definition(raw, "default", options)
    raw["fields"].pop()
    c = model.definition(raw, "default", options)
    assert model.digest(a) == model.digest(b) == model.digest(c)
    v = {tuple(x["path"]): x for x in model.vectors(c)}
    assert v["pattern",]["cardinality"] == "SINGLE"
    assert v["pieces", "pattern"]["cardinality"] == "REPEATED"
    assert v["pieces", "pattern"]["dimension"] == 64
    assert c["fields"][-1]["maxCapacity"] == 20
    col = model.column(c["fields"][-1])
    assert col["arrayDataType"] == "STRUCT" and col["children"][0]["name"] == "pattern"


@pytest.mark.parametrize("duplicate", [dense("new", 102, 3), dense("pattern", 170, 3)])
def test_conflicting_field_id_or_name_blocks_publication(raw, options, duplicate):
    raw["fields"].append(duplicate)
    with pytest.raises(Problem, match="CONFLICTING_FIELD_PATH"):
        model.definition(raw, "default", options)


def test_index_forms_are_stable_and_metric_semantics_are_explicit(raw, options):
    d = with_bindings(raw, options)
    hnsw, ivf, terms = d["indexes"]
    assert hnsw["params"] == {"M": 16, "efConstruction": 64}
    assert ivf["params"] == {"nlist": 64}
    assert terms["metric"] == "BM25"
    assert model.index({**indexes()["tone_idx"], "nlist": 64}, d["fields"]) == ivf
    idx = model.index({**indexes()["tone_idx"], "metric_type": "MAX_SIM_COSINE"}, d["fields"])
    assert idx["baseMetric"] == "COSINE" and idx["aggregation"] == "MAX_SIM"
    assert idx["metric"] != ivf["metric"]
    scalar = model.index(
        {"index_name": "caption_idx", "field_name": "caption", "index_type": "AUTOINDEX"}, d["fields"]
    )
    assert scalar["kind"] == "SCALAR" and scalar["type"] == "AUTOINDEX"
    assert "metric" not in scalar and scalar["params"] == {}


def test_json_path_and_flat_indexes_on_one_field_are_distinct(raw, options):
    raw["fields"].append(field("attrs", 120, "JSON"))
    fields = model.definition(raw, "default", options)["fields"]
    first = {
        "field_name": "attrs",
        "index_name": "cost",
        "index_type": "INVERTED",
        "json_path": 'attrs["cost"]',
        "json_cast_type": "double",
        "json_cast_function": "STRING_TO_DOUBLE",
    }
    second = {
        **first,
        "index_name": "label",
        "json_path": 'attrs["label"]',
        "json_cast_type": "varchar",
    }
    flat = {
        "field_name": "attrs",
        "index_name": "all_attrs",
        "index_type": "INVERTED",
        "json_cast_type": "JSON",
    }
    a, b, c = [model.index(i, fields) for i in (first, second, flat)]
    assert a["kind"] == b["kind"] == "JSON_PATH" and c["kind"] == "JSON_FLAT"
    assert a["params"]["json_cast_function"] == "STRING_TO_DOUBLE"
    assert a["params"]["json_path"] != b["params"]["json_path"]
    assert a["path"] == b["path"] == c["path"] == ["attrs"]
    assert not any(f["name"] == "cost" for f in fields)


def test_search_conjunction_is_field_and_index_local(raw, options):
    d = with_bindings(raw, options)

    def paths(**filters):
        return [f["path"] for f in model.matching(d, **filters)]

    assert paths(dimension=1536, metric="ip", algorithm="HNSW") == [["pattern"]]
    assert paths(dimension=768, metric="COSINE") == [["tone"]]
    assert paths(dimension=1536, metric="COSINE") == []
    assert paths(dimension=768, metric="IP") == []
    assert paths(function="BM25", metric="BM25", vector_type="SPARSE_FLOAT_VECTOR") == [["terms"]]
    assert paths(function="BM25", dimension=1536) == []
    d["indexes"].append({"name": "extra", "type": "FLAT", "path": ["pattern"], "metric": "L2"})
    assert paths(algorithm="HNSW", metric="L2") == []


def test_unknown_function_codes_and_mismatched_ids_do_not_create_bindings(raw, options):
    fn = raw["functions"][0]
    fn["type"] = 6767
    fn["output_field_ids"] = [102]
    d = with_bindings(raw, options)
    assert d["functions"][0]["type"] == "6767"
    assert d["functions"][0]["resolved"] is False
    assert not list(model.matching(d, function="6767"))


def test_function_inputs_preserve_order(raw, options):
    fn = raw["functions"][0]
    fn.update(input_field_names=["caption", "pattern"], input_field_ids=[101, 102])
    before = with_bindings(raw, options)
    fn.update(input_field_names=["pattern", "caption"], input_field_ids=[102, 101])
    after = with_bindings(raw, options)
    assert model.digest(before) != model.digest(after)
    assert after["functions"][0]["inputs"] == [["pattern"], ["caption"]]


def test_description_analyzer_and_function_parameters_are_allow_listed(raw, options):
    marker = "CANARY_UNTRUSTED_OPTION"
    raw["description"] = marker
    raw["properties"]["opaque"] = marker
    raw["fields"][1]["params"]["analyzer_params"] = json.dumps(
        {
            "by_field": "lang",
            "analyzers": {"kr": {"type": "korean"}, "en": "english"},
            "arbitrary": marker,
            "secret": marker,
        }
    )
    raw["functions"][0]["params"] = {"api_key": marker, "provider": "sample", "model": "local"}
    d = with_bindings(raw, options)
    assert marker not in model.compact(d)
    assert d["fields"][1]["analyzer"] == {
        "by_field": "lang",
        "analyzers": {"kr": "korean", "en": "english"},
    }
    assert d["functions"][0]["provider"] == "sample"
    assert d["functions"][0]["outputs"] == [["terms"]]
    assert d["functions"][0]["resolved"]
    raw["description"] = "Authorization: Bearer " + marker
    assert "description" not in model.definition(
        raw, "default", replace(options, includeDescriptions=True)
    )
