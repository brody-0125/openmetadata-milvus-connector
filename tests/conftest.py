from __future__ import annotations

import pytest

from om_milvus.config import Options

from .fakes import Directory, MemoryCatalog, collection


@pytest.fixture
def options(tmp_path):
    return Options.parse(
        {
            "service": "samples",
            "instance": "local_test",
            "statePath": str(tmp_path / "journal.sqlite"),
            "uri": "https://milvus.example.invalid:19530",
            "authType": "none",
            "maxRetries": 0,
            "maxWorkers": 2,
        }
    )


@pytest.fixture
def raw():
    return collection()


@pytest.fixture
def directory(raw):
    return Directory({"default": {raw["collection_name"]: raw}})


@pytest.fixture
def api():
    return MemoryCatalog()
