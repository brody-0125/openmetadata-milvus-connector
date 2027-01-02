from __future__ import annotations

import json
from dataclasses import asdict

import pytest
import yaml

from om_milvus import cli
from om_milvus.catalog import Catalog
from om_milvus.engine import Engine

from .fakes import indexes


@pytest.fixture
def config(tmp_path, options):
    file = tmp_path / "sample.yaml"
    file.write_text(
        yaml.safe_dump(
            {"connector": asdict(options), "catalog": {"url": "https://example.invalid/api/v1"}}
        ),
        encoding="utf-8",
    )
    return ["--config", str(file)]


def test_bad_configuration_reports_only_a_stable_error(tmp_path, capsys):
    file = tmp_path / "bad.yaml"
    file.write_text('connector:\n  unrecognized: "SYNTHETIC_CANARY"', encoding="utf-8")
    assert cli.main(["--config", str(file), "check"]) == 2
    captured = capsys.readouterr()
    assert not captured.out and "SYNTHETIC_CANARY" not in captured.err
    assert json.loads(captured.err)["error"] == "UNKNOWN_OPTION"


def test_check_needs_no_catalog_or_credentials(monkeypatch, options, directory, config, capsys):
    monkeypatch.delenv("OM_JWT", raising=False)
    monkeypatch.setattr(cli, "Engine", lambda o, c: Engine(o, c, factory=directory.factory))
    assert cli.main([*config, "check"]) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0]["detail"] == "OK"
    directory.assert_closed()


def test_cli_search_hits_only_the_correct_field(options, directory, api, monkeypatch, config, capsys):
    directory.indexes["default", "fabric"] = indexes()
    assert Engine(options, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    api.close = lambda: None
    monkeypatch.setattr(cli, "HTTP", lambda *a, **kw: api)
    args = [*config, "search", "--dimension", "1536", "--metric"]
    assert cli.main([*args, "COSINE"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == []
    assert cli.main([*args, "IP"]) == 0
    matches = json.loads(capsys.readouterr().out)["matches"]
    assert len(matches) == 1 and matches[0]["field"] == ["pattern"]
    assert matches[0]["table"] == "samples.default.default.fabric"
    assert cli.main([*args, "ip"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == matches
    assert cli.main([*args, "unknown"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == []


def _fake_vector_catalog(monkeypatch, definitions):
    class Transport:
        def close(self):
            pass

    class SearchCatalog:
        def scan(self, service):
            for index, definition in enumerate(definitions):
                yield {
                    "fullyQualifiedName": f"{service}.default.default.table{index}",
                    "extension": {"milvusDefinition": definition} if definition is not None else {},
                }

    monkeypatch.setattr(cli, "HTTP", lambda *args, **kwargs: Transport())
    monkeypatch.setattr(cli, "Catalog", lambda *args, **kwargs: SearchCatalog())


def _vector_definition(instance, version=1):
    return json.dumps(
        {
            "format": version,
            "instance": instance,
            "fields": [{"path": ["embedding"], "type": "FLOAT_VECTOR", "dimension": 8}],
        }
    )


@pytest.mark.parametrize(
    "definition",
    [
        "{broken",
        "[]",
        "",
        _vector_definition("placeholder", 99),
        _vector_definition("placeholder", True),
        _vector_definition("placeholder", 1.0),
        _vector_definition("placeholder", "1"),
        _vector_definition("placeholder", False),
        _vector_definition("placeholder", None),
        _vector_definition("placeholder").replace('"format": 1', '"format": 2, "format": 1'),
        _vector_definition("placeholder").replace('"dimension": 8', '"dimension": 8, "dimension": 4'),
        _vector_definition("placeholder").replace('"dimension": 8', r'"dimension": 4, "dimen\u0073ion": 8'),
        _vector_definition("placeholder").replace('"dimension": 8', '"dimension": 8, "dimension": 8'),
    ],
)
def test_search_rejects_invalid_definition_without_partial_output(
    definition, options, config, monkeypatch, capsys
):
    invalid = definition.replace("placeholder", options.instance)
    _fake_vector_catalog(monkeypatch, [_vector_definition(options.instance), invalid])

    assert cli.main([*config, "search"]) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "invalid", [{}, "", None, False, 1, [None], [{}], [{"type": []}], [{"type": " "}]]
)
def test_search_rejects_invalid_field_trees_before_lookahead(
    invalid, nested, options, config, monkeypatch, capsys
):
    local = json.loads(_vector_definition(options.instance))
    if nested:
        local["fields"].extend(
            [
                {"path": ["second"], "type": "FLOAT_VECTOR"},
                {"type": "ARRAY_OF_STRUCT", "path": ["items"], "children": invalid},
            ]
        )
    else:
        local["fields"] = invalid
    _fake_vector_catalog(monkeypatch, [json.dumps(local)])
    assert cli.main([*config, "search", "--limit", "1"]) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}


def test_search_validates_only_visited_local_field_trees(options, config, monkeypatch, capsys):
    foreign = {"format": 1, "instance": "other", "fields": {}}
    local = json.loads(_vector_definition(options.instance))
    local["fields"].extend(
        [
            {"type": "INT64", "path": ["id"]},
            {
                "type": "STRUCT",
                "path": ["items"],
                "children": [{"type": "FLOAT_VECTOR", "path": ["items", "feature"]}],
            },
        ]
    )
    _fake_vector_catalog(monkeypatch, [json.dumps(foreign), json.dumps(local), "{not visited"])
    assert cli.main([*config, "search", "--limit", "1"]) == 0
    page = json.loads(capsys.readouterr().out)
    assert [item["field"] for item in page["matches"]] == [["embedding"]]
    assert page["nextOffset"] == 1


def test_search_does_not_bind_a_string_index_path_to_a_nested_field(
    options, config, monkeypatch, capsys
):
    definition = {
        "format": 1,
        "instance": options.instance,
        "fields": [
            {"path": ["ab"], "type": "FLOAT_VECTOR", "dimension": 64},
            {
                "type": "ARRAY_OF_STRUCT",
                "children": [{"path": ["a", "b"], "type": "FLOAT_VECTOR", "dimension": 32}],
            },
        ],
        "indexes": [
            {"path": ["ab"], "type": "HNSW", "metric": "IP"},
            {"path": ["a", "b"], "type": "HNSW", "metric": "MAX_SIM_COSINE"},
        ],
    }
    args = [*config, "search", "--algorithm", "HNSW", "--dimension"]
    _fake_vector_catalog(monkeypatch, [json.dumps(definition)])
    for dimension, metric, expected in [
        ("32", "IP", []),
        ("64", "IP", [["ab"]]),
        ("32", "MAX_SIM_COSINE", [["a", "b"]]),
    ]:
        assert cli.main([*args, dimension, "--metric", metric]) == 0
        assert [m["field"] for m in json.loads(capsys.readouterr().out)["matches"]] == expected

    definition["indexes"][0]["path"] = "ab"
    _fake_vector_catalog(monkeypatch, [json.dumps(definition)])
    assert cli.main([*args, "32", "--metric", "IP"]) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}


@pytest.mark.parametrize("target", ["field", "index", "inputs", "outputs"])
@pytest.mark.parametrize("path", ["ab", {"a": 1, "b": 2}, None, 42, [], [""], ["  "], ["a", 1]])
def test_search_rejects_invalid_paths_without_partial_results(
    options, config, monkeypatch, capsys, target, path
):
    good = _vector_definition(options.instance)
    bad = json.loads(good)
    if target == "field":
        bad["fields"][0]["path"] = path
    elif target == "index":
        bad["indexes"] = [{"path": path, "type": "HNSW"}]
    else:
        fn = {"resolved": True, "type": "BM25", "inputs": [["text"]], "outputs": [["embedding"]]}
        fn[target] = [path]
        bad["functions"] = [fn]
    _fake_vector_catalog(monkeypatch, [good, json.dumps(bad)])
    assert cli.main([*config, "search"]) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}


@pytest.mark.parametrize("dimension", [True, False])
@pytest.mark.parametrize("filters", [[], ["--dimension", "1"]])
def test_search_rejects_boolean_dimensions_before_matching(
    options, config, monkeypatch, capsys, dimension, filters
):
    first = json.loads(_vector_definition(options.instance))
    first["fields"][0]["dimension"] = 1
    child = {"path": ["group", "v"], "type": "FLOAT_VECTOR", "dimension": dimension}
    second = {
        "format": 1,
        "instance": options.instance,
        "fields": [{"path": ["group"], "type": "ARRAY_OF_STRUCT", "children": [child]}],
    }
    _fake_vector_catalog(monkeypatch, [json.dumps(first), json.dumps(second)])
    args = [*config, "search", "--limit", "1", *filters]
    assert cli.main(args) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}

    second["instance"] = "other"
    _fake_vector_catalog(monkeypatch, [json.dumps(first), json.dumps(second)])
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["nextOffset"] is None
    assert [item["table"] for item in result["matches"]] == ["samples.default.default.table0"]


def test_search_checks_the_entire_current_definition_before_returning_a_page(
    options, config, monkeypatch, capsys
):
    local = json.loads(_vector_definition(options.instance))
    local["fields"].extend(
        [
            {"path": ["second"], "type": "FLOAT_VECTOR"},
            {"path": "SYNTHETIC_CANARY", "type": "FLOAT_VECTOR"},
        ]
    )
    _fake_vector_catalog(monkeypatch, [json.dumps(local)])
    assert cli.main([*config, "search", "--limit", "1"]) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}


def test_search_only_checks_paths_it_can_bind(options, config, monkeypatch, capsys):
    foreign = json.loads(_vector_definition("other"))
    foreign["indexes"] = [{"path": "ab"}]
    local = json.loads(_vector_definition(options.instance))
    local["functions"] = [{"resolved": False, "type": "BM25"}]
    _fake_vector_catalog(monkeypatch, [json.dumps(foreign), json.dumps(local)])
    assert cli.main([*config, "search"]) == 0
    assert [m["field"] for m in json.loads(capsys.readouterr().out)["matches"]] == [["embedding"]]


def test_search_skips_absent_and_other_instance_definitions(options, config, monkeypatch, capsys):
    _fake_vector_catalog(
        monkeypatch, [None, _vector_definition("other"), _vector_definition(options.instance)]
    )

    assert cli.main([*config, "search"]) == 0
    observed = capsys.readouterr()
    assert not observed.err
    result = json.loads(observed.out)
    assert [match["table"] for match in result["matches"]] == ["samples.default.default.table2"]
    assert result["matches"][0]["dimension"] == 8


def test_cli_distinguishes_run_failure_from_config_failure(directory, api, monkeypatch, config, capsys):
    def deny(action, db, kwargs):
        raise PermissionError("permission denied CANARY")

    directory.before = deny
    api.close = lambda: None
    monkeypatch.setattr(cli, "HTTP", lambda *a, **kw: api)
    monkeypatch.setattr(cli, "Engine", lambda o, c, **kw: Engine(o, c, factory=directory.factory, **kw))
    assert cli.main([*config, "sync"]) == 1
    out = capsys.readouterr().out
    assert json.loads(out)["status"] == "FAILED" and "CANARY" not in out


def test_cli_search_window_is_continuable(options, directory, api, monkeypatch, config, capsys):
    assert Engine(options, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    api.close = lambda: None
    monkeypatch.setattr(cli, "HTTP", lambda *a, **kw: api)
    args = [*config, "search", "--limit", "2"]
    assert cli.main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert len(first["matches"]) == 2 and first["nextOffset"] == 2
    assert cli.main([*args, "--offset", "2"]) == 0
    last = json.loads(capsys.readouterr().out)
    assert last["nextOffset"] is None
    assert len({tuple(v["field"]) for v in first["matches"] + last["matches"]}) == 4
    assert cli.main([*config, "search", "--limit", "10001"]) == 2


def test_review_file_is_complete_and_cannot_approve_or_overwrite(
    tmp_path, directory, api, monkeypatch, config, capsys
):
    from .fakes import collection

    api.close = lambda: None
    monkeypatch.setattr(cli, "HTTP", lambda *a, **kw: api)
    monkeypatch.setattr(cli, "Engine", lambda o, c, **kw: Engine(o, c, factory=directory.factory, **kw))
    cfg = tmp_path / "sample.yaml"
    content = yaml.safe_load(cfg.read_text())
    content["connector"].update(markDeletedTables=True, visibilityKey="fixture", maxDeletesPerRun=1)
    cfg.write_text(yaml.safe_dump(content))
    for i in range(2):
        directory.databases["default"][f"gone_{i}"] = collection(f"gone_{i}", i + 11)
    assert cli.main([*config, "sync"]) == 0
    for i in range(2):
        del directory.databases["default"][f"gone_{i}"]
    assert cli.main([*config, "sync"]) == 0
    capsys.readouterr()
    path = tmp_path / "review.jsonl"
    args = [*config, "sync", "--candidate-report", str(path)]
    assert cli.main(args) == 0
    plan = json.loads(capsys.readouterr().out)["deletion"]
    assert plan["truncated"] and len(plan["tables"]) == 1
    assert [json.loads(line)["id"] for line in path.read_text().splitlines()] == [
        api.table(f"gone_{i}")["id"] for i in range(2)
    ]
    assert cli.main(args) == 2
    assert cli.main([*args, "--approve-table-id", "not-authorized"]) == 2
    assert not any(m == "DELETE" for m, _ in api.writes)


@pytest.mark.parametrize("suffix", ["catalog: {}\n", "  timeout: 20\n"])
def test_duplicate_configuration_key_fails_before_source_access(suffix, monkeypatch, config, capsys):
    path = cli.Path(config[1])
    if suffix.startswith(" "):
        value = path.read_text()
        path.write_text(value.replace("  timeout: 30\n", "  timeout: 30\n" + suffix))
    else:
        path.write_text(path.read_text() + suffix)
    accesses = []
    monkeypatch.setattr(cli, "Engine", lambda *args: accesses.append(args))
    assert cli.main([*config, "check"]) == 2
    assert not accesses
    assert json.loads(capsys.readouterr().err)["error"] == "DUPLICATE_CONFIGURATION_KEY"


@pytest.mark.parametrize("kind", ["database", "schema", "table"])
def test_duplicate_json_filter_fails_before_source_access(kind, monkeypatch, config, capsys):
    path = cli.Path(config[1])
    cfg = yaml.safe_load(path.read_text())
    cfg["connector"][kind + "FilterPattern"] = '{"includes":["SYNTHETIC_CANARY"],"includes":["items"]}'
    path.write_text(yaml.safe_dump(cfg))
    accesses = []
    monkeypatch.setattr(cli, "Engine", lambda *args: accesses.append(args))
    assert cli.main([*config, "check"]) == 2
    observed = capsys.readouterr()
    assert not accesses and not observed.out
    assert json.loads(observed.err)["error"] == "INVALID_FILTER"
    assert "SYNTHETIC_CANARY" not in observed.err


def test_configuration_preserves_explicit_yaml_merge_override(config):
    path = cli.Path(config[1])
    body = path.read_text().replace("  timeout: 30\n", "  <<: {timeout: 10}\n  timeout: 20\n")
    path.write_text(body)
    options, _ = cli.load(path)
    assert options.timeout == 20


@pytest.mark.parametrize("dimension", ["0", "-1"])
def test_cli_rejects_nonpositive_search_dimension_before_catalog_access(
    dimension, monkeypatch, config, capsys
):
    accesses = []
    monkeypatch.setattr(cli, "HTTP", lambda *args, **kwargs: accesses.append((args, kwargs)))
    assert cli.main([*config, "search", "--dimension", dimension]) == 2
    assert not accesses
    assert json.loads(capsys.readouterr().err)["error"] == "INVALID_SEARCH_DIMENSION"


@pytest.mark.parametrize(
    "filters",
    [
        *[
            [flag, value]
            for flag in ("--vector-type", "--metric", "--algorithm", "--function")
            for value in ("", " \t ")
        ],
        ["--metric="],
        ["--dimension", "1536", "--metric", ""],
    ],
)
def test_cli_rejects_blank_search_filters_before_catalog_access(filters, monkeypatch, config, capsys):
    def unexpected_http(*args, **kwargs):
        pytest.fail("Blank filters must fail before constructing the transport")

    monkeypatch.setattr(cli, "HTTP", unexpected_http)
    assert cli.main([*config, "search", *filters]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {"error": "INVALID_SEARCH_FILTER", "stage": "configuration"}


def _function_definition(instance, **flag):
    definition = json.loads(_vector_definition(instance))
    definition["functions"] = [
        {"type": "TEXTEMBEDDING", "inputs": [["text"]], "outputs": [["embedding"]], **flag}
    ]
    return json.dumps(definition)


@pytest.mark.parametrize(
    "flag",
    [
        {},
        {"resolved": "false"},
        {"resolved": ""},
        {"resolved": 1},
        {"resolved": 0},
        {"resolved": None},
        {"resolved": [False]},
    ],
)
@pytest.mark.parametrize("invalid_first", [True, False])
def test_search_requires_boolean_function_resolution(
    flag, invalid_first, options, config, monkeypatch, capsys
):
    rows = [_function_definition(options.instance, resolved=True)]
    rows.insert(0 if invalid_first else 1, _function_definition(options.instance, **flag))
    _fake_vector_catalog(monkeypatch, rows)
    assert cli.main([*config, "search", "--function", "TEXTEMBEDDING", "--limit", "1"]) == 2
    observed = capsys.readouterr()
    assert not observed.out
    assert json.loads(observed.err) == {"error": "INVALID_SEARCH_DEFINITION", "stage": "search"}


def test_search_counts_only_resolved_local_bindings(options, config, monkeypatch, capsys):
    rows = [
        _function_definition("other", resolved="false"),
        _function_definition(options.instance, resolved=False),
        _function_definition(options.instance, resolved=True),
    ]
    _fake_vector_catalog(monkeypatch, rows)
    assert cli.main([*config, "search", "--function", "TEXTEMBEDDING", "--limit", "1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [m["table"] for m in result["matches"]] == ["samples.default.default.table2"]
    assert result["nextOffset"] is None
