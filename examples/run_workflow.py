"""Run a configured example inside an OpenMetadata ingestion worker."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import yaml
from metadata.workflow.metadata import MetadataWorkflow


def main(path: Path) -> None:
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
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
