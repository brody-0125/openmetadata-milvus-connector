"""Test the factory boundary independently of SDK routing."""

import importlib.util
from unittest.mock import Mock

import pytest

from om_milvus.errors import ConfigurationError

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("metadata") is None, reason="Requires ingestion SDK"
)


@pytest.fixture
def example(tmp_path):
    from metadata.ingestion.api.parser import parse_workflow_config_gracefully

    from .sdk_support import config

    return parse_workflow_config_gracefully(config(tmp_path)).source


def test_accept_generated_model_and_serialized_source(example):
    from om_milvus.source import MilvusSource

    metadata = Mock()
    without_route = example.model_dump()
    without_route.pop("type")
    for raw in (example, example.model_dump(), example.model_dump(mode="json"), without_route):
        src = MilvusSource.create(raw, metadata)
        assert src.options.service == "samples"
        assert src.last_report is None
        src.close()
    assert not metadata.mock_calls


@pytest.mark.parametrize(
    ("group", "field", "wrong", "code"),
    [
        (None, "type", "mysql", "SOURCE"),
        ("serviceConnection", "type", "Mysql", "CONNECTION"),
        ("serviceConnection", "sourcePythonClass", "another.vendor.Source", "CLASS"),
        ("sourceConfig", "type", "DatabaseProfiler", "PIPELINE"),
    ],
)
@pytest.mark.parametrize("mode", ["python", "json"])
def test_reject_wrong_or_missing_discriminator_before_io(example, group, field, wrong, code, mode):
    from om_milvus.source import MilvusSource

    metadata = Mock()
    raw = example.model_dump(mode=mode)
    target = raw[group]["config"] if group else raw
    for value in (wrong, None, ""):
        target[field] = value
        with pytest.raises(ConfigurationError, match="INVALID_WORKFLOW_" + code):
            MilvusSource.create(raw, metadata)
    if group:
        target.pop(field)
        with pytest.raises(ConfigurationError, match="INVALID_WORKFLOW_" + code):
            MilvusSource.create(raw, metadata)
    assert not metadata.mock_calls
