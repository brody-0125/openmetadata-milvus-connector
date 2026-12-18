"""Use the actual synchronous PyMilvus decorator with an in-process stub."""

from dataclasses import replace
from unittest.mock import Mock, patch

import grpc
import pytest
from pymilvus.client.grpc_handler import GrpcHandler
from pymilvus.grpc_gen.milvus_pb2 import ShowCollectionsResponse

from om_milvus.catalog import Catalog
from om_milvus.engine import Engine

from .fakes import collection


class Transient(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.UNAVAILABLE

    def details(self):
        return "temporary failure"


@pytest.mark.parametrize("fail_at", [None, 0, 1])
def test_physical_attempts_gate_approved_deletion(options, directory, api, fail_at):
    opts = replace(options, markDeletedTables=True, maxDeletesPerRun=1, visibilityKey="fixture")
    directory.databases["default"]["keeper"] = collection("keeper", 123)

    def run(factory, approved=()):
        result = Engine(opts, Catalog(api), factory=factory, approved=approved).run()
        directory.assert_closed()
        return result

    run(directory.factory)
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]
    assert run(directory.factory)["deletion"]["deleted"] == 0
    ok = ShowCollectionsResponse(collection_names=["keeper"])
    responses = [ok, ok]
    if fail_at is not None:
        responses.insert(fail_at, Transient())
    stub = Mock()
    stub.ShowCollections.side_effect = responses

    def factory(**kwargs):
        client = directory.factory(**kwargs)
        with patch.object(GrpcHandler, "_setup_grpc_channel"):
            handler = GrpcHandler(**kwargs)
        handler._stub = stub
        handler._on_rpc_error = lambda exc: None
        client.list_collections = handler.list_collections
        return client

    result = run(factory, [tid])
    assert result["status"] == "SUCCESS"
    assert result["unobservedReads"] == 0
    assert result["sourceRetries"] == result["sdkRetries"] == int(fail_at is not None)
    if fail_at is None:
        assert result["deletion"]["deleted"] == 1
        assert stub.ShowCollections.call_count == 2
    else:
        assert result["deletion"]["reason"] == "UNSTABLE_READS"
        assert not api.table()["deleted"]
        assert stub.ShowCollections.call_count == fail_at + 2
        assert run(directory.factory, [tid])["deletion"]["deleted"] == 0
        assert run(directory.factory, [tid])["deletion"]["deleted"] == 1


def test_unknown_adapter_never_establishes_a_clean_absence(options, directory, api):
    opts = replace(options, markDeletedTables=True, maxDeletesPerRun=1, visibilityKey="fixture")
    directory.databases["default"]["keeper"] = collection("keeper", 123)
    Engine(opts, Catalog(api), factory=directory.factory).run()
    tid = api.table()["id"]
    del directory.databases["default"]["fabric"]

    def opaque(**kwargs):
        client = directory.factory(**kwargs)
        client.single_attempt_reads = False
        return client

    for _ in range(3):
        result = Engine(opts, Catalog(api), factory=opaque, approved=[tid]).run()
        assert result["unobservedReads"] > 0
        assert result["deletion"]["reason"] == "UNSTABLE_READS"
        assert not api.table()["deleted"]


@pytest.mark.parametrize("status", [grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED])
def test_wrapped_connect_denial_does_not_retry_or_log_credentials(options, api, status, caplog):
    from pymilvus.exceptions import MilvusException

    from om_milvus.errors import source_error

    class Rejected(grpc.RpcError):
        def code(self):
            return status

    calls = 0

    def reject(**params):
        nonlocal calls
        calls += 1
        raise MilvusException(code=2, message="server unavailable") from Rejected("private detail")

    report = Engine(replace(options, maxRetries=3), Catalog(api), factory=reject).run()
    assert report["status"] == "FAILED" and report["issues"][0]["code"] == "ACCESS_DENIED"
    assert calls == 1 and report["sourceRetries"] == 0
    assert "private detail" not in str(report) + caplog.text
    cycle = ConnectionError("timeout")
    cycle.__cause__ = cycle
    assert source_error(cycle, "connect").retryable
