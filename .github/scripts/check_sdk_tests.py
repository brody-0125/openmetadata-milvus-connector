"""The optional CLI install may skip SDK tests. The SDK jobs must run all of them."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def verify(report: Path) -> None:
    expected = {"test_workflow_sdk", "test_sdk_controls", "test_sdk_diagnostics", "test_sdk_contracts"}
    expected.update(p.stem for p in Path("tests").glob("test_sdk_*.py"))
    cases = ET.parse(report).findall(".//testcase")
    ran = {case.get("classname", "").split(".")[-1] for case in cases}
    if expected - ran or not cases or any(case.find("skipped") is not None for case in cases):
        raise SystemExit("Every SDK test module must run without skips")
    print(f"Verified {len(cases)} SDK tests across {len(ran)} modules")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
