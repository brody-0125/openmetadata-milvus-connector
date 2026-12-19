"""Sync source-managed descriptions without losing catalog annotations."""

from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.state import exclusive

from .fakes import dense, field


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "scenario",
    ["source-owned", "curated", "unknown", "disabled", "old-value-readback"],
)
def test_description_sync_verifies_provenance_before_checkpoint(
    options, api, directory, raw, nested, scenario
):
    source_field = dense("embedding", 302, 64)
    if nested:
        raw["fields"].append(field("tiles", 301, 22, element_type=201, struct_fields=[source_field]))
        source_field = raw["fields"][-1]["struct_fields"][0]
    else:
        raw["fields"].append(source_field)
    if scenario != "unknown":
        source_field["description"] = "Initial Milvus description"

    def catalog_column():
        outer = api.table()["columns"][-1]
        return outer["children"][0] if nested else outer

    with_descriptions = replace(options, includeDescriptions=True)
    first = Engine(with_descriptions, Catalog(api), factory=directory.factory).run()
    assert first["status"] == "SUCCESS"
    if scenario in {"curated", "unknown"}:
        catalog_column()["description"] = "Catalog annotation"
    else:
        assert catalog_column()["description"] == "Initial Milvus description"
    source_field["description"] = "Updated Milvus description"

    def after(method, path, result):
        if scenario == "old-value-readback" and method == "PATCH" and path.startswith("/tables/"):
            assert catalog_column()["description"] == "Updated Milvus description"
            catalog_column()["description"] = "Initial Milvus description"

    api.after = after
    selected = options if scenario == "disabled" else with_descriptions
    second = Engine(selected, Catalog(api), factory=directory.factory).run()
    with exclusive(options.statePath) as conn:
        checkpoint = conn.execute("SELECT run FROM asset WHERE name='fabric'").fetchone()[0]
    if scenario == "old-value-readback":
        assert second["status"] == "PARTIAL"
        assert second["issues"][0]["code"] == "TABLE_READBACK"
        assert checkpoint == first["runId"]
        assert catalog_column()["description"] == "Initial Milvus description"
    else:
        assert second["status"] == "SUCCESS"
        assert checkpoint == second["runId"]
        assert (
            catalog_column()["description"]
            == {
                "source-owned": "Updated Milvus description",
                "curated": "Catalog annotation",
                "unknown": "Catalog annotation",
                "disabled": "Initial Milvus description",
            }[scenario]
        )
