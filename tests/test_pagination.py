from urllib.parse import parse_qs, urlsplit

import pytest

from om_milvus.catalog import Catalog
from om_milvus.errors import CatalogError


def test_nested_pages_round_trip_escaped_cursors_and_isolate_databases():
    cursor = "next +/&=?"
    calls = []

    class Pages:
        def request(self, method, path, data=None):
            parts = urlsplit(path)
            params = parse_qs(parts.query)
            assert method == "GET" and params["limit"] == ["100"]
            calls.append(path)
            last = "after" in params
            if last:
                assert params["after"] == [cursor]
            if parts.path == "/databases":
                assert params["service"] == ["samples"]
                name = "samples.db1" if last else "samples.db0"
            else:
                assert parts.path == "/tables" and params["fields"] == ["extension"]
                name = params["database"][0] + (".default.b" if last else ".default.a")
            row = {"service": {"name": "samples"}, "fullyQualifiedName": name}
            outside = dict(row, service={"name": "other"})
            return {
                "data": [row, outside, dict(row, deleted=True)],
                "paging": {} if last else {"after": cursor},
            }

    results = [t["fullyQualifiedName"] for t in Catalog(Pages()).scan("samples")]
    assert results == [f"samples.db{i}.default.{n}" for i in (0, 1) for n in "ab"]
    assert len(calls) == 6 and len(set(calls)) == 6


@pytest.mark.parametrize(
    ("paging", "code"),
    [
        ({"after": "same"}, "PAGING_CYCLE"),
        ({}, "INCOMPLETE_PAGE"),
        ({"after": None, "total": 4}, "INCOMPLETE_PAGE"),
        ({"total": -1}, "INVALID_PAGE"),
        ({"after": 9}, "INVALID_PAGE"),
        (None, "INVALID_PAGE"),
    ],
)
def test_bad_continuation_blocks_even_the_first_result_of_a_page(paging, code):
    class Pages:
        def request(self, method, path, data=None):
            if path.startswith("/databases"):
                return {"data": [{"service": {"name": "samples"}, "fullyQualifiedName": "samples.db"}]}
            state = paging if "after=" in path else {"after": "same", "total": 3}
            return {
                "data": [
                    {"service": {"name": "samples"}, "fullyQualifiedName": "samples.db.default.a"}
                ],
                "paging": state,
            }

    stream = Catalog(Pages()).scan("samples")
    assert next(stream)["fullyQualifiedName"] == "samples.db.default.a"
    with pytest.raises(CatalogError, match=code):
        next(stream)


@pytest.mark.parametrize("bad_row", [None, 1, "not-an-entity", []])
@pytest.mark.parametrize("resource", ["databases", "tables"])
def test_nonobject_page_rows_are_rejected_before_any_result(resource, bad_row):
    class Pages:
        def request(self, method, path, data=None):
            assert method == "GET"
            if path.startswith("/databases"):
                row = {"service": {"name": "samples"}, "fullyQualifiedName": "samples.db"}
            else:
                row = {
                    "service": {"name": "samples"},
                    "fullyQualifiedName": "samples.db.default.a",
                }
            return {"data": [row, bad_row] if path.startswith(f"/{resource}") else [row]}

    stream = Catalog(Pages()).scan("samples")
    with pytest.raises(CatalogError, match="INVALID_PAGE"):
        next(stream)


def test_empty_catalog_page_returns_no_results():
    class Pages:
        def request(self, method, path, data=None):
            return {"data": [], "paging": {"total": 0}}

    assert list(Catalog(Pages()).scan("samples")) == []


def test_database_scope_precedes_name_validation_and_preserves_raw_page_counts():
    key = 'samples."sales.us +/&"'
    owner = {"name": "samples"}
    calls = []

    class Pages:
        def request(self, method, path, data=None):
            parts = urlsplit(path)
            assert method == "GET"
            calls.append(parts.path)
            if parts.path == "/databases":
                return {
                    "data": [
                        {"service": owner, "deleted": True},
                        {"name": "unscoped"},
                        {"service": None},
                        {"service": {"name": "other"}},
                        {"service": owner, "fullyQualifiedName": key},
                    ],
                    "paging": {"total": 5},
                }
            assert parse_qs(parts.query)["database"] == [key]
            return {"data": [{"service": owner, "fullyQualifiedName": key + ".default.a"}]}

    assert [t["fullyQualifiedName"] for t in Catalog(Pages()).scan("samples")] == [key + ".default.a"]
    assert calls == ["/databases", "/tables"]
