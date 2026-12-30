from __future__ import annotations

import json

import pytest

from om_milvus.catalog import fqn
from om_milvus.config import Options, Problem, identifier


def parse(**updates):
    return Options.parse(
        {
            "service": "demo",
            "uri": "https://example.invalid",
            "statePath": "state.sqlite",
            "instance": "one",
            **updates,
        }
    )


def test_safe_defaults():
    o = parse()
    assert (o.timeout, o.maxRetries, o.maxWorkers) == (30, 3, 4)
    assert o.secure and o.verifyCollectionIdentity
    assert not any(
        (
            o.includeStatistics,
            o.includeLoadState,
            o.includePartitionDetails,
            o.includeDescriptions,
            o.includeDefaultValues,
            o.markDeletedTables,
            o.enableAutomaticVectorTags,
            o.enableLineage,
        )
    )
    assert o.maxDeletesPerRun == 0 and o.missingSuccessfulRuns >= 2


@pytest.mark.parametrize(
    "settings",
    [
        {"extra": 1},
        {"password": "not-an-option"},
        {"token": "not-an-option"},
        {"maxRetries": -1},
        {"maxRetries": 6},
        {"maxWorkers": 0},
        {"timeout": 0},
        {"timeout": "5.3"},
        {"authType": "guess"},
        {"clientPemPath": "client.pem"},
        {"clientKeyPath": "client.key"},
        {"includeStatistics": "yes"},
        {"includeIndexes": 1},
        {"maxConsistencyRetries": 2},
        {"databaseName": "a.b"},
        {"service": "service/invalid"},
        {"statePath": ":memory:"},
        {"instance": ""},
        {"uri": "http://insecure.invalid"},
        {"uri": "https://example.invalid:0"},
        {"uri": "https://user@example.invalid"},
        {"uri": "https://example.invalid?test=123"},
        {"uri": "https://example.invalid#test"},
        {"uri": "file:///tmp/local"},
        {"tableFilterPattern": {"includes": "wrong"}},
        {"tableFilterPattern": {"includes": ["["]}},
        {"schemaFilterPattern": "[]"},
        {"databaseFilterPattern": {"wrong": []}},
        {"markDeletedTables": True, "verifyCollectionIdentity": False},
        {"missingSuccessfulRuns": 1},
        {"maxDefinitionBytes": 128},
        {"enableLineage": True},
        {"visibilityKey": "not permitted"},
    ],
)
def test_reject_invalid_configuration(settings):
    with pytest.raises(Problem):
        parse(**settings)


def test_environment_credentials_and_tls(monkeypatch):
    o = parse(
        clientPemPath="client.pem",
        clientKeyPath="key.pem",
        caPemPath="ca.pem",
        serverName="db",
        maxRetries="2",
        includeStatistics="TRUE",
    )
    monkeypatch.delenv("MILVUS_TOKEN", raising=False)
    with pytest.raises(Problem, match="MISSING_TOKEN"):
        o.connection("tenant")
    monkeypatch.setenv("MILVUS_TOKEN", "synthetic-marker")
    params = o.connection("tenant")
    assert params["token"] == "synthetic-marker"
    assert params["db_name"] == "tenant" and params["dedicated"] and params["secure"]
    assert params["client_pem_path"] == "client.pem" and params["client_key_path"] == "key.pem"
    assert params["ca_pem_path"] == "ca.pem" and params["server_name"] == "db"
    assert "synthetic-marker" not in repr(o)
    assert o.maxRetries == 2 and o.includeStatistics


def test_password_mode_requires_a_complete_pair(monkeypatch):
    o = parse(authType="password")
    monkeypatch.setenv("MILVUS_USER", "fake-user")
    monkeypatch.delenv("MILVUS_PASSWORD", raising=False)
    with pytest.raises(Problem, match="MISSING_USER_PASSWORD"):
        o.connection("test")
    monkeypatch.setenv("MILVUS_PASSWORD", "synthetic-marker")
    params = o.connection("test")
    assert params["user"] == "fake-user" and params["password"] == "synthetic-marker"
    assert "token" not in params


def test_explicit_local_mode_passes_no_credentials():
    p = parse(authType="none", uri="http://127.0.0.1:19530", secure="false").connection("default")
    assert not p["secure"] and not ({"token", "user", "password"} & set(p))


def test_excludes_win_and_fqns_are_quoted():
    data = {"includes": ["^pub"], "excludes": ["private$"]}
    o = parse(tableFilterPattern=json.dumps(data))
    assert o.allowed("table", "public", "a.b.c.public")
    assert not o.allowed("table", "pub_private", "a.b.c.pub_private")
    assert not o.allowed("table", "other", "pub.b.c.other")
    o = parse(
        tableFilterPattern={"includes": [r"^demo\.prod\.default\.fabric$"]}, useFqnForFiltering=True
    )
    assert o.allowed("table", "fabric", "demo.prod.default.fabric")
    assert not o.allowed("table", "fabric", "demo.test.default.fabric")
    assert fqn("vector.v1", "catalog", "default", "items") == '"vector.v1".catalog.default.items'


@pytest.mark.parametrize("kind", ["database", "schema", "table"])
@pytest.mark.parametrize(
    "encoded",
    [
        '{"includes": ["first"], "includes": ["second"]}',
        '{"excludes": ["first"], "excludes": ["second"]}',
        '{"includes": ["same"], "includes": ["same"]}',
        r'{"includes": ["first"], "inclu\u0064es": ["second"]}',
    ],
)
def test_json_filter_rejects_duplicate_member_names(kind, encoded):
    with pytest.raises(Problem, match="^configuration/INVALID_FILTER$"):
        parse(**{kind + "FilterPattern": encoded})


@pytest.mark.parametrize("kind", ["database", "schema", "table"])
def test_json_and_mapping_filter_options_are_equivalent(kind):
    data = {"includes": ["^pub"], "excludes": ["private$"]}
    for value in (data, json.dumps(data)):
        options = parse(**{kind + "FilterPattern": value})
        assert getattr(options, kind + "FilterPattern") == data
        assert options.allowed(kind, "public", "a.b.c.public")
        assert not options.allowed(kind, "pub_private", "a.b.c.pub_private")
        assert not options.allowed(kind, "other", "a.b.c.other")
    assert getattr(parse(**{kind + "FilterPattern": "null"}), kind + "FilterPattern") is None


@pytest.mark.parametrize("value", [None, "", "1bad", "has space", "a/b", "a.b", "a" * 256])
def test_invalid_identifier(value):
    with pytest.raises(Problem, match="INVALID_IDENTIFIER"):
        identifier(value)
