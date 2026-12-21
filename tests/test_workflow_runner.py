from __future__ import annotations

import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def runner(monkeypatch):
    workflow = Mock()
    workflow.source = SimpleNamespace(
        last_report={"status": "SUCCESS", "succeeded": 1, "runId": "fixture"}
    )
    create = Mock(return_value=workflow)
    sdk = ModuleType("metadata.workflow.metadata")
    sdk.MetadataWorkflow = SimpleNamespace(create=create)
    monkeypatch.setitem(sys.modules, "metadata.workflow.metadata", sdk)
    main = runpy.run_path(str(EXAMPLES / "run_workflow.py"))["main"]
    return main, create, workflow


@pytest.mark.parametrize(
    ("sink", "field"),
    [
        (None, "metadata-rest"),
        ({"type": "other", "config": {}}, "metadata-rest"),
        ({"type": "metadata-rest", "config": []}, "sink.config"),
        ({"type": "metadata-rest", "config": {}}, "enable_async_pipeline"),
        (
            {"type": "metadata-rest", "config": {"enable_async_pipeline": True}},
            "enable_async_pipeline",
        ),
        (
            {"type": "metadata-rest", "config": {"enable_async_pipeline": "false"}},
            "enable_async_pipeline",
        ),
        *[
            (
                {
                    "type": "metadata-rest",
                    "config": {"enable_async_pipeline": False, "bulk_sink_batch_size": batch},
                },
                "bulk_sink_batch_size",
            )
            for batch in (None, 10, True, 1.0, "1")
        ],
    ],
)
def test_rejects_unsupported_sink_before_sdk(runner, monkeypatch, tmp_path, sink, field):
    main, create, _ = runner
    monkeypatch.setenv("OM_JWT", "dummy-token")
    config = tmp_path / "workflow.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "sink": sink,
                "workflowConfig": {
                    "openMetadataServerConfig": {"securityConfig": {"jwtToken": "dummy-marker"}}
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=field) as failure:
        main(config)
    assert "dummy-marker" not in str(failure.value)
    create.assert_not_called()


def test_checked_in_example_reaches_sdk_unchanged_except_token(runner, monkeypatch):
    main, create, workflow = runner
    config = EXAMPLES / "workflow.yaml"
    expected = yaml.safe_load(config.read_text(encoding="utf-8"))
    expected["workflowConfig"]["openMetadataServerConfig"]["securityConfig"]["jwtToken"] = (
        "fixture-token"
    )
    monkeypatch.setenv("OM_JWT", "fixture-token")
    main(config)
    create.assert_called_once_with(expected)
    workflow.execute.assert_called_once_with()
    workflow.raise_from_status.assert_called_once_with()
    workflow.stop.assert_called_once_with()
