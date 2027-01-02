from __future__ import annotations

import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from om_milvus.errors import ConfigurationError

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


@pytest.mark.parametrize(
    ("key", "first", "second"),
    [
        ("      tableFilterPattern", "{includes: ['^fabric$']}", "{includes: ['.*']}"),
        ("    bulk_sink_batch_size", "4", "1"),
        ("        timeout", '"1"', '"30"'),
        ("  serviceName", "first", "second"),
    ],
)
@pytest.mark.parametrize("order", ["forward", "reverse", "identical"])
def test_duplicate_workflow_keys_fail_before_token_or_sdk(
    runner, monkeypatch, tmp_path, key, first, second, order
):
    main, create, _ = runner
    monkeypatch.delenv("OM_JWT", raising=False)
    # Insert a second key in the raw document. A dict would discard the earlier value.
    original = (EXAMPLES / "workflow.yaml").read_text(encoding="utf-8")
    start = original.index(key + ":")
    end = original.index("\n", start)
    if key.strip() == "tableFilterPattern":
        end = original.index("\n      useFqnForFiltering:", start)
    if order == "reverse":
        first, second = second, first
    elif order == "identical":
        first = second
    path = tmp_path / "workflow.yaml"
    pair = f"{key}: {first}\n{key}: {second}"
    path.write_text(original[:start] + pair + original[end:], encoding="utf-8")
    with pytest.raises(ConfigurationError, match="^configuration/DUPLICATE_CONFIGURATION_KEY$"):
        main(path)
    create.assert_not_called()


def test_workflow_accepts_explicit_override_of_merged_default(runner, monkeypatch, tmp_path):
    main, create, _ = runner
    monkeypatch.setenv("OM_JWT", "fixture-token")
    original = (EXAMPLES / "workflow.yaml").read_text(encoding="utf-8")
    setting = "    bulk_sink_batch_size: 1"
    assert setting in original
    path = tmp_path / "workflow.yaml"
    path.write_text(
        original.replace(setting, "    <<: {bulk_sink_batch_size: 4}\n" + setting),
        encoding="utf-8",
    )
    main(path)
    assert create.call_args.args[0]["sink"]["config"]["bulk_sink_batch_size"] == 1
