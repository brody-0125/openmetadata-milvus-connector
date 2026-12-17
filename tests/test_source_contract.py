"""The SDK may omit attributes, return a new shape or report an ambiguous status."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from om_milvus import model
from om_milvus.catalog import Catalog
from om_milvus.config import Problem
from om_milvus.discovery import Meter, Reader, extract
from om_milvus.engine import Engine
from om_milvus.state import exclusive

from .fakes import collection, field, indexes


def observe(o, directory, previous=None):
    with Reader(o, "default", Meter(), directory.factory) as reader:
        return extract(reader, "fabric", previous or {})


def test_consistent_embedded_aliases_avoid_redundant_list_calls(options, raw, directory):
    raw["aliases"] = ["current"]
    directory.aliases["default", "current"] = "fabric"
    note = observe(options, directory)
    assert note.data["aliases"] == ["current"]
    assert directory.calls["list_aliases"] == 0
    assert not note.partial


def test_absent_supported_functions_are_distinct_from_an_explicit_empty_list(options, raw, directory):
    del raw["functions"]
    a = observe(options, directory)
    assert a.observed["functions"]["status"] in {"NOT_EXPOSED", "UNSUPPORTED"}
    assert "functions" not in a.data
    raw["functions"] = []
    b = observe(options, directory)
    assert b.observed["functions"]["status"] == "EMPTY" and b.data["functions"] == []


def test_metadata_policy_does_not_infer_negative_values_from_missing_flags(raw, options):
    raw["fields"] += [field("optional", 150, "INT32", nullable=False), field("future", 151, "INT32")]
    known, missing = model.definition(raw, "default", options)["fields"][-2:]
    assert known["nullable"] is False
    assert missing.get("nullable") is None


def test_missing_source_details_survive_a_non_authoritative_response(options, raw, directory, api):
    assert Engine(options, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    baseline = deepcopy(api.table())
    del raw["functions"]
    rep = Engine(options, Catalog(api), factory=directory.factory).run()
    assert rep["status"] == "PARTIAL" and api.table() == baseline


@pytest.mark.parametrize("invalid", [None, "", {}, False])
def test_malformed_function_detail_never_clears_valid_bindings(options, directory, api, raw, invalid):
    assert Engine(options, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    before = deepcopy(api.table())
    raw["functions"] = invalid
    report = Engine(options, Catalog(api), factory=directory.factory).run()
    assert report["status"] != "SUCCESS"
    assert api.table() == before


def test_no_replacement_of_missing_row_counts_with_zero(options, directory):
    directory.count = None
    bundle = observe(replace(options, includeStatistics=True), directory)
    stats = bundle.observed["statistics"]
    assert stats["entityCount"] is None and stats["vectorCount"] is None and stats["approximate"]
    directory.count = "0"
    bundle = observe(replace(options, includeStatistics=True), directory)
    assert bundle.observed["statistics"]["entityCount"] == 0


def test_an_unknown_attribute_does_not_suppress_other_collections(options, directory, api, raw):
    raw["fields"][0]["params"] = "unsupported_layout"
    directory.databases["default"]["other"] = collection("other", 42)
    result = Engine(options, Catalog(api), factory=directory.factory).run()
    assert result["status"] == "PARTIAL"
    assert result["succeeded"] == 1 and result["issues"][0]["name"] == "fabric"
    assert api.table("other")["name"] == "other"


def test_raw_timestamp_and_isolation_settings_are_preserved_without_calendar_inference(options, raw):
    raw.update(
        update_timestamp=446201780005544111,
        enable_namespace=True,
        num_shards=2,
        consistency_level=2,
        consistency_level_name="Bounded",
    )
    raw["properties"].update(
        {"mmap.enabled": "true", "timezone": "Asia/Seoul", "partitionkey.isolation": "true"}
    )
    d = model.definition(raw, "default", options)
    assert d["update_timestamp"] == "446201780005544111" and "updatedAt" not in d
    assert (
        d["num_shards"] == 2
        and d["consistency_level_name"] == "Bounded"
        and d["consistency_level"] == 2
    )
    assert (
        d["properties"]["partitionkey.isolation"] == "true"
        and d["properties"]["timezone"] == "Asia/Seoul"
    )


def test_unknown_enum_codes_do_not_block_independent_fields(raw, options):
    raw["fields"].append(field("unseen", 140, 71002))
    d = model.definition(raw, "default", options)
    assert model.column(d["fields"][-1])["dataTypeDisplay"] == "71002"
    assert list(model.matching(d, dimension=1536))[0]["path"] == ["pattern"]


def test_classifier_does_not_treat_a_missing_method_as_an_empty_result(options, directory):
    def unsupported(action, db, kwargs):
        if action == "list_indexes":
            raise NotImplementedError("not supported")

    directory.before = unsupported
    b = observe(options, directory, {"id": "9007199254740997", "indexes": [{"name": "kept"}]})
    assert b.partial and b.observed["indexes"]["status"] == "UNSUPPORTED"
    assert b.data["indexes"] == [{"name": "kept"}]


def test_configured_partition_limit_does_not_guess_tenant_cardinality(options, directory):
    directory.partitions = ["a", "b"]
    b = observe(replace(options, includePartitionDetails=True, maxPartitionsPerCollection=0), directory)
    assert b.data["partitionDetails"] == {"total": 2, "omitted": 2, "collected": 0, "names": []}
    assert "tenants" not in b.data


def test_nested_storage_and_function_settings_follow_the_allow_list(options, raw):
    raw["fields"][1]["params"]["analyzer_params"] = {
        "by_field": "lang",
        "default_analyzer": "common",
        "mapping": {"kr": "korean"},
        "filters": [{"custom": "CANARY"}],
    }
    raw["functions"][0]["params"] = {"model": "declared", "api_key": "CANARY"}
    d = model.definition(raw, "default", options)
    fn = model.functions(raw["functions"], d["fields"])
    assert "CANARY" not in model.compact([d, fn])
    assert d["fields"][1]["analyzer"] == {
        "by_field": "lang",
        "default_analyzer": "common",
        "mapping": {"kr": "korean"},
    }
    assert fn[0]["model"] == "declared" and fn[0]["resolved"]


def test_the_journal_contains_no_raw_definitions_or_values(options, raw, directory, api):
    raw["description"] = "safe description reserved for catalog display"
    raw["fields"][1]["default_value"] = {"stringData": "private synthetic phrase"}
    o = replace(options, includeDescriptions=True, includeDefaultValues=True)
    report = Engine(o, Catalog(api), factory=directory.factory).run()
    assert report["status"] == "SUCCESS"
    assert api.definition()["description"] == raw["description"]
    with exclusive(o.statePath) as conn:
        observed = conn.execute("SELECT observed FROM asset").fetchone()[0]
    assert "private synthetic phrase" not in observed and raw["description"] not in observed
    assert "observedAt" in json.loads(observed)


def test_unrecognized_function_output_does_not_generate_dependency(options, raw):
    fn = raw["functions"][0]
    fn["output_field_names"] = ["not_a_field"]
    d = model.definition(raw, "default", options)
    d["functions"] = model.functions(raw["functions"], d["fields"])
    assert d["functions"][0]["resolved"] is False
    assert not list(model.matching(d, function="BM25"))


def test_index_changes_during_discovery_have_bounded_retries(options, directory):
    directory.indexes["default", "fabric"] = indexes()

    def rotate(action, db, params):
        if action == "list_indexes":
            directory.indexes[db, "fabric"] = indexes() if directory.calls[action] % 2 else {}

    directory.before = rotate
    with pytest.raises(Problem, match="INDEX_SET_CHANGED"):
        observe(options, directory)
    assert directory.calls["list_indexes"] == 4
