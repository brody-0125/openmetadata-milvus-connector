from urllib.parse import parse_qs, urlsplit

from om_milvus.catalog import Catalog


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
