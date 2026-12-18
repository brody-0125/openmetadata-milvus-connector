"""Check the relative validation link and its historical data inside the sdist."""

from __future__ import annotations

import json
import re
import sys
import tarfile
from pathlib import Path, PurePosixPath


def check(archive: Path) -> None:
    with tarfile.open(archive, "r:gz") as package:
        files = [PurePosixPath(m.name) for m in package if m.isfile()]
        docs = [p for p in files if p.parts[1:] == ("docs", "validation.md")]
        if len(docs) != 1:
            raise SystemExit("Expected one packaged validation record")
        doc = docs[0]
        target = doc.with_name("measurements.json")
        if files.count(target) != 1:
            raise SystemExit("Missing or duplicate measurements.json")
        if any(
            p.suffix in {".log", ".pem", ".key", ".sqlite", ".db"} or p.name.startswith(".env")
            for p in files
        ):
            raise SystemExit("Local artifacts in distribution")

        def read(path: PurePosixPath) -> bytes:
            stream = package.extractfile(str(path))
            if stream is None:
                raise SystemExit(f"Cannot read {path}")
            with stream:
                return stream.read()

        if "](measurements.json)" not in read(doc).decode("utf-8"):
            raise SystemExit("Broken relative measurement link")
        results = json.loads(read(target))
    if results != json.loads(Path("docs/measurements.json").read_bytes()):
        raise SystemExit("Archive and checkout measurements differ")
    for stage in ("baseline", "functional"):
        if not re.fullmatch("[0-9a-f]{64}", results[stage]["wheelSha256"]):
            raise SystemExit("Missing measured wheel digest")
        profiles = results[stage]["profiles"]
        if not {"2.6.17", "2.5.27"} <= {p["milvus"] for p in profiles}:
            raise SystemExit("Missing historical server profile")
        for profile in profiles:
            if stage == "baseline":
                if not profile["scale"] or not all(
                    r["seconds"] > 0 and r["sourceCalls"] for r in profile["scale"]
                ):
                    raise SystemExit("Missing scale measurements")
            elif not profile["workflow"] or not profile["cli"]:
                raise SystemExit("Missing functional checks")
    print("Verified sdist link, E3/E1 scale measurements and functional results")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Expected exactly one sdist")
    check(Path(sys.argv[1]))
