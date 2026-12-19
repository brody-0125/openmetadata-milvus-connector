"""Require a stable package version, matching tag, and dated changelog entry."""

import os
import re
import tomllib
from pathlib import Path

with Path("pyproject.toml").open("rb") as manifest:
    version = tomllib.load(manifest)["project"]["version"]

if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
    raise SystemExit(f"Publication requires a stable major.minor.patch version; got {version!r}.")
ref = os.environ.get("GITHUB_REF")
expected = f"refs/tags/v{version}"
if ref != expected:
    raise SystemExit(f"Publication requires {expected}; got {ref!r}.")
changelog = Path("CHANGELOG.md").read_text(encoding="utf-8")
if not re.search(rf"^## \[{re.escape(version)}\] - [0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$", changelog, re.M):
    raise SystemExit(f"Add a dated [{version}] heading to CHANGELOG.md before publishing.")
