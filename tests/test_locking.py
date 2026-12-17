"""A worker process can disappear while holding the journal's file lock."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.state import exclusive

CHILD = """
import sys
from om_milvus.state import Journal,exclusive
from om_milvus.config import Options
o=Options.parse(dict(uri="https://example.invalid",instance="local_test",service="samples",statePath=sys.argv[1]))
with exclusive(o.statePath) as conn:
    Journal(conn,o,{"runId":"abandoned","startedAt":"2026-01-01T00:00:00+00:00","events":{}})
    print("acquired",flush=True)
    sys.stdin.read()
"""


def test_process_exit_releases_fence_and_cannot_publish_old_state(options, directory, api):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(Path(__file__).resolve().parents[1] / "src"), env.get("PYTHONPATH", "")]
    )
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, options.statePath],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "acquired"
        blocked = Engine(options, Catalog(api), factory=directory.factory).run()
        assert blocked["status"] == "FAILED" and blocked["issues"][0]["code"] == "RUN_IN_PROGRESS"
        assert not api.calls
    finally:
        if child.poll() is None:
            child.terminate()
        child.communicate(timeout=10)
    with exclusive(options.statePath) as conn:
        old = conn.execute("SELECT run,status FROM scope").fetchone()
        assert tuple(old) == ("abandoned", "RUNNING")
    completed = Engine(options, Catalog(api), factory=directory.factory).run()
    assert completed["status"] == "SUCCESS" and not completed["deletion"]["deleted"]
    with exclusive(options.statePath) as conn:
        row = conn.execute("SELECT run,status FROM scope").fetchone()
        assert tuple(row) == (completed["runId"], "SUCCESS")
