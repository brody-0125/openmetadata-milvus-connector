from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import CatalogError


@pytest.mark.parametrize("register", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        {"serviceType": "Mysql"},
        {"deleted": True},
        {"connection": None},
        {"connection": "masked"},
        {"connection": {"config": {"type": "CustomDatabase"}}},
        {"connection": {"config": {"type": "CustomDatabase", "sourcePythonClass": "other.Source"}}},
        {
            "connection": {
                "config": {"type": "Mysql", "sourcePythonClass": "om_milvus.source.MilvusSource"}
            }
        },
    ],
)
def test_reject_unverified_service_before_writes(api, options, directory, register, change):
    api.objects["services/databaseServices", "samples"].update(change)
    api.objects["metadata/types", "table"]["customProperties"] = []
    with pytest.raises(CatalogError, match="SERVICE_") as failure:
        Catalog(api).init("samples", register=register)
    assert "other.Source" not in str(failure.value)
    report = Engine(
        replace(options, includeAllDatabases=True), Catalog(api), factory=directory.factory
    ).run()
    assert report["status"] == "FAILED" and not api.writes and not directory.connections


def test_register_checks_late_conflicts_before_early_missing_fields(api):
    api.objects["metadata/types", "table"]["customProperties"] = []
    api.objects["metadata/types", "database"]["customProperties"][0]["propertyType"]["id"] = "other"
    with pytest.raises(CatalogError, match="INCOMPATIBLE_PROPERTY"):
        Catalog(api).init("samples")
    assert not api.writes


def test_created_service_is_read_back_before_property_registration(api):
    del api.objects["services/databaseServices", "samples"]
    api.objects["metadata/types", "table"]["customProperties"] = []

    def after(method, path, result):
        if method == "POST":
            api.objects["services/databaseServices", "samples"]["connection"] = None

    api.after = after
    with pytest.raises(CatalogError, match="SERVICE_OWNERSHIP"):
        Catalog(api).init("samples")
    assert api.writes == [("POST", "/services/databaseServices")]


@pytest.mark.parametrize("key", ["string", "table", "database"])
def test_type_lookup_must_identify_the_requested_metadata_type(api, key):
    api.objects["metadata/types", "table"]["customProperties"] = []
    del api.objects["services/databaseServices", "samples"]
    api.objects["metadata/types", key]["name"] = "unexpected"
    with pytest.raises(CatalogError, match="INVALID_ENTITY"):
        Catalog(api).init("samples")
    assert not api.writes


@pytest.mark.parametrize("malformed", [{}, "bad", [None], [{}], [{"name": "p", "propertyType": "x"}]])
def test_malformed_shared_definitions_abort_before_first_mutation(api, malformed):
    api.objects["metadata/types", "table"]["customProperties"] = []
    api.objects["metadata/types", "database"]["customProperties"] = malformed
    with pytest.raises(CatalogError, match="INVALID_CATALOG_PROPERTIES"):
        Catalog(api).init("samples")
    assert not api.writes
