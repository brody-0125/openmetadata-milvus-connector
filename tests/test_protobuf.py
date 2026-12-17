"""The API returns Python dictionaries with protobuf repeated fields for function endpoints."""

from __future__ import annotations

import pytest
from pymilvus.grpc_gen.schema_pb2 import FunctionSchema

from om_milvus import model
from om_milvus.errors import InvalidMetadata


def test_bm25_repeated_scalar_containers(raw, options):
    schema = FunctionSchema(
        input_field_names=["caption"],
        input_field_ids=[101],
        output_field_names=["terms"],
        output_field_ids=[105],
    )
    fn = raw["functions"][0]
    for key in ("input_field_names", "input_field_ids", "output_field_names", "output_field_ids"):
        fn[key] = getattr(schema, key)
    d = model.definition(raw, "default", options)
    actual = model.functions([fn], d["fields"])[0]
    assert actual["resolved"] is True
    assert actual["inputs"] == [["caption"]] and actual["outputs"] == [["terms"]]
    assert actual["inputIds"] == ["101"] and actual["outputIds"] == ["105"]


@pytest.mark.parametrize("value", ["101", b"101", True, {}, None])
def test_scalar_is_not_a_binding_list(raw, options, value):
    raw["functions"][0]["input_field_ids"] = value
    with pytest.raises(InvalidMetadata, match="INVALID_FUNCTION_BINDING"):
        model.functions(raw["functions"], model.definition(raw, "default", options)["fields"])
