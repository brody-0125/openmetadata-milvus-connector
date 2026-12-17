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
