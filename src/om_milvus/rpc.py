"""Observe PyMilvus RPC attempts on a dedicated, synchronous handler only."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from .contracts import MilvusClientHandle


class AttemptLog:
    """Count repeated RPCs within one read, without storing arguments or responses."""

    def __init__(self, stub: Any) -> None:
        self.stub = stub
        self.methods: set[str] = set()
        self.retries = 0

    def __getattr__(self, name: str) -> Callable[..., Any]:
        rpc = getattr(self.stub, name)

        def invoke(*args: Any, **kwargs: Any) -> Any:
            if name in self.methods:
                self.retries += 1
            self.methods.add(name)
            return rpc(*args, **kwargs)

        return invoke


@contextmanager
def observe_attempts(
    client: MilvusClientHandle,
    read: Callable[..., Any],
    record: Callable[[int, bool], None],
) -> Iterator[None]:
    """SDK 2.6 can retry within a numeric timeout even with retry_times=0.

    Each supported synchronous read invokes each stub method at most once on a
    clean attempt. Load state can additionally fetch progress. Never patch a
    class, the global channel factory or another reader's handler.
    """
    from pymilvus.client.grpc_handler import GrpcHandler

    owner = getattr(read, "__self__", None)
    handler = owner if isinstance(owner, GrpcHandler) else getattr(client, "_handler", None)
    if not isinstance(handler, GrpcHandler) or getattr(handler, "_stub", None) is None:
        record(0, getattr(client, "single_attempt_reads", False) is True)
        yield
        return

    log = AttemptLog(handler._stub)
    handler._stub = log
    try:
        yield
    finally:
        intact = getattr(handler, "_stub", None) is log
        if intact:
            handler._stub = log.stub
        transport_guarded = getattr(handler, "_grpc_options", {}).get("grpc.enable_retries") == 0
        record(log.retries, intact and bool(log.methods) and transport_guarded)
