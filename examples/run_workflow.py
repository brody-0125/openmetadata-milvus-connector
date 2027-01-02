"""Run a configured example inside an OpenMetadata ingestion worker."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import yaml
from metadata.workflow.metadata import MetadataWorkflow

from om_milvus._yaml import ConfigLoader


def main(path: Path) -> None:
    config = yaml.load(path.read_text(encoding="utf-8"), Loader=ConfigLoader)
    sink = config.get("sink") if isinstance(config, dict) else None
    if not isinstance(sink, dict) or sink.get("type") != "metadata-rest":
        raise ValueError("The Milvus example requires sink.type: metadata-rest")
    settings = sink.get("config")
    if not isinstance(settings, dict):
        raise ValueError("The Milvus example requires a sink.config mapping")
    if settings.get("enable_async_pipeline") is not False:
        raise ValueError("Set sink.config.enable_async_pipeline: false for readback after each write")
    batch_size = settings.get("bulk_sink_batch_size")
    if type(batch_size) is not int or batch_size != 1:
        raise ValueError("Set sink.config.bulk_sink_batch_size: 1 for readback after each write")
    server = config["workflowConfig"]["openMetadataServerConfig"]
    server["securityConfig"]["jwtToken"] = os.environ["OM_JWT"]
    workflow = MetadataWorkflow.create(config)
    try:
        workflow.execute()
        workflow.raise_from_status()
        report = workflow.source.last_report
        if not report or report["status"] != "SUCCESS":
            raise RuntimeError("No successful Milvus report")
        print(f"Verified {report['succeeded']} collections in run {report['runId']}")
    finally:
        workflow.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    main(parser.parse_args().config)
