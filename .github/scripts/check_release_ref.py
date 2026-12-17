"""Fail closed unless a publish workflow uses the exact package version tag."""

import os
import tomllib
from pathlib import Path

with Path("pyproject.toml").open("rb") as manifest:
    version = tomllib.load(manifest)["project"]["version"]

ref = os.environ.get("GITHUB_REF")
expected = f"refs/tags/v{version}"
if ref != expected:
    raise SystemExit(f"Publication requires {expected}; got {ref!r}.")
