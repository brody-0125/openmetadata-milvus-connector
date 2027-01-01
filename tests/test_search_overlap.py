import json
from urllib.parse import parse_qs, urlsplit

import pytest

from om_milvus import cli
from om_milvus.catalog import DEFINITION


def row(key, suffix="v"):
    return {
        "id": key,
        "service": {"name": "samples"},
        "fullyQualifiedName": f"samples.default.default.{key}",
        "extension": {
            DEFINITION: json.dumps(
                {
                    "format": 1,
                    "instance": "test",
                    "fields": [{"path": [suffix], "type": "FLOAT_VECTOR", "dimension": 8}],
                }
            )
        },
    }


@pytest.mark.parametrize("repeat", [None, "identical", "changed"])
def test_search_window_is_not_shifted_by_overlapping_table_ids(
    repeat, monkeypatch, config_path, capsys
):
    class Pages:
        closed = False

        def request(self, method, path, data=None):
            query = parse_qs(urlsplit(path).query)
            assert method == "GET"
            if path.startswith("/databases"):
                return {
                    "data": [{"service": {"name": "samples"}, "fullyQualifiedName": "samples.default"}]
                }
            if "after" not in query:
                return {"data": [row("a")], "paging": {"after": "advance", "total": 2}}
            data = [row("b")]
            if repeat is not None:
                data.insert(0, row("a", "different" if repeat == "changed" else "v"))
            return {"data": data, "paging": {"total": 2}}

        def close(self):
            self.closed = True

    api = Pages()
    monkeypatch.setattr(cli, "HTTP", lambda *args, **kwargs: api)
    for offset in (0, 1):
        rc = cli.main([*config_path, "search", "--limit", "1", "--offset", str(offset)])
        result = capsys.readouterr()
        assert api.closed
        if repeat is not None:
            assert rc == 2 and not result.out
            assert json.loads(result.err) == {"error": "UNSTABLE_SEARCH_PAGE", "stage": "catalog"}
        else:
            assert rc == 0 and not result.err
            page = json.loads(result.out)
            assert len(page["matches"]) == 1
            assert page["matches"][0]["table"].endswith(".a" if offset == 0 else ".b")
            assert page["nextOffset"] == (1 if offset == 0 else None)


@pytest.fixture
def config_path(tmp_path, options):
    from dataclasses import asdict

    import yaml

    conf = tmp_path / "connector.yaml"
    conf.write_text(
        yaml.safe_dump(
            {
                "connector": {**asdict(options), "instance": "test"},
                "catalog": {"url": "https://example.invalid/api/v1"},
            }
        ),
        encoding="utf-8",
    )
    return ["--config", str(conf)]


def test_seen_index_detects_nonadjacent_repeat_and_removes_temp_files(tmp_path, monkeypatch):
    import tempfile

    from om_milvus.errors import CatalogError
    from om_milvus.search_window import unique_tables

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    rows = ({"id": key, "fullyQualifiedName": f"s.db.schema.{key}"} for key in ("a", "b", "a"))
    with pytest.raises(CatalogError, match="UNSTABLE_SEARCH_PAGE"), unique_tables(rows) as stream:
        assert [next(stream)["id"], next(stream)["id"]] == ["a", "b"]
        assert len(list(tmp_path.iterdir())) == 1
        next(stream)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("field", ["service", "fullyQualifiedName"])
@pytest.mark.parametrize("position", [0, 2])
@pytest.mark.parametrize("value", [None, 42, [], False])
def test_search_validates_table_scope_before_lookahead(
    field, position, value, monkeypatch, config_path, capsys
):
    rows = [row("a"), row("c")]
    rows.insert(position, {**row("b"), field: value})

    class Pages:
        closed = False

        def request(self, method, path, data=None):
            assert method == "GET"
            if path.startswith("/databases"):
                return {
                    "data": [{"service": {"name": "samples"}, "fullyQualifiedName": "samples.default"}]
                }
            return {"data": rows, "paging": {"total": len(rows)}}

        def close(self):
            self.closed = True

    for offset in (0, 1):
        api = Pages()
        monkeypatch.setattr(cli, "HTTP", lambda *args, api=api, **kwargs: api)
        rc = cli.main([*config_path, "search", "--limit", "1", "--offset", str(offset)])
        result = capsys.readouterr()
        assert api.closed
        if value is not None:
            assert rc == 2 and not result.out
            assert json.loads(result.err) == {"error": "INVALID_PAGE", "stage": "catalog"}
        else:
            assert rc == 0 and not result.err
            page = json.loads(result.out)
            assert [m["table"] for m in page["matches"]] == [
                "samples.default.default.a" if offset == 0 else "samples.default.default.c"
            ]
            assert page["nextOffset"] == (1 if offset == 0 else None)


@pytest.mark.parametrize("limit", ["1", "10"])
@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"fullyQualifiedName": None},
        {"fullyQualifiedName": 42},
        {"fullyQualifiedName": ""},
        {"fullyQualifiedName": " \t"},
        {"service": [], "fullyQualifiedName": "samples.other"},
        {"service": {"name": 42}, "fullyQualifiedName": "samples.other"},
    ],
)
def test_search_checks_database_names_before_the_first_table_request(
    limit, position, fields, monkeypatch, config_path, capsys
):
    owner = {"name": "samples"}
    databases = [{"service": owner, "fullyQualifiedName": "samples.default"}]
    databases.insert(position, {"service": owner, **fields})
    calls = []

    class Pages:
        closed = False

        def request(self, method, path, data=None):
            calls.append((method, urlsplit(path).path))
            if path.startswith("/databases"):
                return {"data": databases}
            return {"data": [row("a"), row("b")]}

        def close(self):
            self.closed = True

    api = Pages()
    monkeypatch.setattr(cli, "HTTP", lambda *args, **kwargs: api)
    rc = cli.main([*config_path, "search", "--limit", limit])
    result = capsys.readouterr()
    assert rc == 2 and not result.out
    assert json.loads(result.err) == {"error": "INVALID_PAGE", "stage": "catalog"}
    assert calls == [("GET", "/databases")]
    assert api.closed


@pytest.mark.parametrize("resource", ["databases", "tables"])
@pytest.mark.parametrize("limit", ["1", "10"])
@pytest.mark.parametrize("deleted", ["false", 0, [], {}])
def test_search_rejects_invalid_deleted_flags_before_using_the_page(
    resource, limit, deleted, monkeypatch, config_path, capsys
):
    database = {"service": {"name": "samples"}, "fullyQualifiedName": "samples.default"}
    calls = []

    class Pages:
        closed = False

        def request(self, method, path, data=None):
            endpoint = urlsplit(path).path
            calls.append((method, endpoint))
            if endpoint == "/databases":
                bad = dict(database, fullyQualifiedName="samples.other", deleted=deleted)
                return {"data": [database, bad] if resource == "databases" else [database]}
            rows = [row("a"), row("b")]
            if resource == "tables":
                rows.append(dict(row("c"), deleted=deleted))
            return {"data": rows}

        def close(self):
            self.closed = True

    api = Pages()
    monkeypatch.setattr(cli, "HTTP", lambda *args, **kwargs: api)
    rc = cli.main([*config_path, "search", "--limit", limit])
    result = capsys.readouterr()
    assert rc == 2 and not result.out
    assert json.loads(result.err) == {"error": "INVALID_PAGE", "stage": "catalog"}
    expected = [("GET", "/databases")]
    if resource == "tables":
        expected.append(("GET", "/tables"))
    assert calls == expected
    assert api.closed
