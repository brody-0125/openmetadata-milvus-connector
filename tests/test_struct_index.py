"""The Milvus 2.6 index API and collection API use different spellings for the same field."""

from __future__ import annotations

import pytest

from om_milvus import model
from om_milvus.config import Problem

from .fakes import dense, field


def schema(raw, options):
    raw["fields"].append(
        field(
            "tiles",
            202,
            22,
            element_type=201,
            params={"max_capacity": 6},
            struct_fields=[field("segment", 203, 5), dense("patch", 204, 32)],
        )
    )
    return model.definition(raw, "default", options)


def nested_index(target):
    return {
        "field_name": target,
        "index_name": "patch_vector",
        "index_type": "HNSW",
        "metric_type": "MAX_SIM_COSINE",
        "M": 16,
        "efConstruction": 80,
    }


@pytest.mark.parametrize("path", ["tiles[patch]", "tiles.patch"])
def test_actual_nested_vector_index_lookup(raw, options, path):
    d = schema(raw, options)
    idx = model.index(nested_index(path), d["fields"])
    assert idx["path"] == ["tiles", "patch"]
    assert (idx["metric"], idx["baseMetric"], idx["aggregation"]) == (
        "MAX_SIM_COSINE",
        "COSINE",
        "MAX_SIM",
    )
    d["indexes"] = [idx]
    hits = list(model.matching(d, dimension=32, metric="MAX_SIM_COSINE", algorithm="HNSW"))
    assert len(hits) == 1 and hits[0]["cardinality"] == "REPEATED"
    assert not list(model.matching(d, dimension=1536, metric="MAX_SIM_COSINE"))


@pytest.mark.parametrize("path", ["tiles[unknown]", "tiles[patch]suffix", "tiles[][patch]", "tiles[0]"])
def test_ambiguous_references_do_not_bind_to_a_sibling(raw, options, path):
    d = schema(raw, options)
    with pytest.raises(Problem, match="UNKNOWN_FIELD_REFERENCE"):
        model.index(nested_index(path), d["fields"])
