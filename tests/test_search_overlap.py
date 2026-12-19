import json
from urllib.parse import parse_qs, urlsplit

import pytest

from om_milvus import cli
from om_milvus.catalog import DEFINITION


@pytest.mark.parametrize("repeat", [None, "identical", "changed"])
def test_search_window_is_not_shifted_by_overlapping_table_ids(
    repeat, monkeypatch, config_path, capsys
):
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
