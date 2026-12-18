"""Exercise the installed ingestion SDK with substitutes at the two service boundaries."""

from json import loads
from pathlib import Path
from types import SimpleNamespace

import yaml
from metadata.ingestion.api.parser import parse_workflow_config_gracefully

from om_milvus.source import MilvusSource


def config(tmp_path):
    cfg = yaml.safe_load(
        (Path(__file__).parents[1] / "examples/workflow.yaml").read_text(encoding="utf-8")
    )
    src = cfg["source"]
    src["serviceName"] = "samples"
    opts = src["serviceConnection"]["config"]["connectionOptions"]
    opts.update(
        statePath=str(tmp_path / "sdk.sqlite"),
        authType="none",
        maxRetries="0",
        enableAutomaticVectorTags="true",
    )
    src["sourceConfig"]["config"].pop("tableFilterPattern")
    return cfg


class SDKClient:
    def __init__(self, api):
        self.api = api

    def _request(self, method, path, *, timeout, retries, raw, data=None, headers=None, json=None):
        assert timeout > 0 and retries == 0 and raw is True
        if data is not None:
            assert method == "PATCH" and headers["Content-type"] == "application/json-patch+json"
            data = loads(data)
        result = self.api.request(method, path, data if data is not None else json)
        return SimpleNamespace(status_code=200, content=b"{}", json=lambda: result)


def source(cfg, api):
    parsed = parse_workflow_config_gracefully(cfg)
    return MilvusSource.create(parsed.source.model_dump(), SimpleNamespace(client=SDKClient(api)))


def collect(src, api):
    paths = {
        "CreateDatabaseRequest": "databases",
        "CreateDatabaseSchemaRequest": "databaseSchemas",
        "CreateTableRequest": "tables",
    }
    src.prepare()
    try:
        for request in src.run():
            if request is None:
                continue
            body = request.model_dump(mode="json", exclude_none=True, exclude_unset=True)
            api.request("POST", "/" + paths[type(request).__name__], body)
    finally:
        src.close()
    return src.last_report
