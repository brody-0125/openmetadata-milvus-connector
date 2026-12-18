import json
import tracemalloc
from dataclasses import replace

import pytest

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine
from om_milvus.errors import ConfigurationError
from om_milvus.governance import REGISTRY_BYTES, REGISTRY_ITEMS, registry
from om_milvus.report import RunReport
from om_milvus.state import exclusive


@pytest.mark.parametrize("cap", [0, 1])
def test_large_candidate_list_preserves_exact_count_with_bounded_memory(options, api, directory, cap):
    o = replace(options, visibilityKey="test", markDeletedTables=True, maxDeletesPerRun=cap)
    assert Engine(o, Catalog(api), factory=directory.factory).run()["status"] == "SUCCESS"
    count = 2049
    observed = "x" * 8192
    with exclusive(o.statePath) as conn:
        conn.executemany(
            "INSERT INTO asset VALUES (?,?,?,?,?,?,?,?,?)",
            (
                (
                    o.service,
                    "default",
                    f"missing_{i}",
                    str(i),
                    f"tid{i}",
                    "checksum",
                    observed,
                    1,
                    "prior",
                )
                for i in range(count)
            ),
        )
    emitted = 0

    def review(key, tid):
        nonlocal emitted
        assert key.endswith("missing_" + tid.removeprefix("tid"))
        emitted += 1

    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start()
    baseline = tracemalloc.get_traced_memory()[0]
    tracemalloc.reset_peak()
    try:
        report = Engine(
            o, Catalog(api), factory=directory.factory, on_candidate=review, approved=["tid1"]
        ).run()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        if started:
            tracemalloc.stop()
    assert peak - baseline < 4 * 1024 * 1024
    plan = report["deletion"]
    assert plan["candidates"] == emitted == count and plan["truncated"] and plan["reason"] == "LIMIT"
    assert len(plan["tables"]) == (cap or 100)
    assert plan["deleted"] == 0 and not any(m == "DELETE" for m, _ in api.writes)


def test_limits_registry_before_loading_and_per_entry(tmp_path):
    path = tmp_path / "registry.json"
    with path.open("wb") as fp:
        fp.truncate(REGISTRY_BYTES + 1)
    with pytest.raises(ConfigurationError, match="REGISTRY_LIMIT"):
        registry(str(path))
    path.write_text(json.dumps({"table": [{}] * (REGISTRY_ITEMS + 1)}))
    with pytest.raises(ConfigurationError, match="REGISTRY_LIMIT"):
        registry(str(path))


def test_unique_index_names_cannot_grow_warning_aggregates(options):
    report = RunReport(options)
    for i in range(10_000):
        report.warn(f"index:idx_{i}/ACCESS_DENIED", "default", f"fabric_{i}")
    assert report.data["warnings"] == 10_000
    assert report.data["warningCodes"] == {"index/ACCESS_DENIED": 10_000}
    assert len(report.data["warningDetails"]) == 100
    assert report.data["warningDetails"][0]["code"] == "index:idx_0/ACCESS_DENIED"
