"""The only adapter allowed to open a database-specific PyMilvus client."""

from __future__ import annotations

import importlib.metadata
import logging
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Literal, TypeVar, overload

from .config import Options
from .contracts import ALLOWED_READS, ClientFactory, Metadata, MilvusClientHandle, ReadAction
from .errors import SourceError, source_error
from .retry import read_with_retry
from .rpc import observe_attempts

T = TypeVar("T")


@contextmanager
def _quiet_request() -> Iterator[None]:
    """PyMilvus can log the raw exception. Suppress only this thread during its call."""
    thread = threading.get_ident()

    def other_thread(record: logging.LogRecord) -> bool:
        return record.thread != thread

    loggers = [
        logging.getLogger(k)
        for k in (
            "pymilvus",
            "pymilvus.decorators",
            "pymilvus.client.grpc_handler",
            "pymilvus.milvus_client.milvus_client",
            "pymilvus.milvus_client.base",
            "pymilvus.orm.connections",
            "pymilvus.client.connection_manager",
        )
    ]
    for logger in loggers:
        logger.addFilter(other_thread)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(other_thread)


def client_factory(**kw: Any) -> MilvusClientHandle:
    from pymilvus import MilvusClient

    return MilvusClient(**kw)


class Meter:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: Counter[str] = Counter()
        self.retries = 0
        self.open = 0
        self.close_failures = 0
        self.consistency_retries = 0
        self.sdk_retries = 0
        self.unobserved = 0

    def observe(self, retries: int, reliable: bool) -> None:
        with self.lock:
            self.sdk_retries += retries
            self.unobserved += int(not reliable)

    def execute(self, o: Options, action: str, invoke: Callable[[], T]) -> T:
        def attempt() -> T:
            with self.lock:
                self.calls[action] += 1
            try:
                with _quiet_request():
                    return invoke()
            except Exception as exc:
                raise source_error(exc, action) from None

        def retried() -> None:
            with self.lock:
                self.retries += 1

        return read_with_retry(attempt, o.maxRetries, retried)


class Reader:
    def __init__(
        self, o: Options, db: str, meter: Meter, factory: ClientFactory = client_factory
    ) -> None:
        self.o, self.db, self.meter = o, db, meter
        params = o.connection(db)
        self._client: MilvusClientHandle | None = meter.execute(o, "connect", lambda: factory(**params))
        with meter.lock:
            meter.open += 1

    @overload
    def call(self, action: Literal["get_server_version"]) -> str | Metadata: ...

    @overload
    def call(self, action: Literal["list_databases", "list_collections"]) -> list[str]: ...

    @overload
    def call(self, action: Literal["describe_database"], *, db_name: str) -> Metadata: ...

    @overload
    def call(
        self,
        action: Literal["describe_collection", "get_collection_stats", "get_load_state"],
        *,
        collection_name: str,
    ) -> Metadata: ...

    @overload
    def call(
        self, action: Literal["list_indexes", "list_partitions"], *, collection_name: str
    ) -> list[str]: ...

    @overload
    def call(
        self, action: Literal["describe_index"], *, collection_name: str, index_name: str
    ) -> Metadata: ...

    @overload
    def call(
        self, action: Literal["list_aliases"], *, collection_name: str
    ) -> Metadata | list[str]: ...

    @overload
    def call(self, action: Literal["describe_alias"], *, alias: str) -> Metadata: ...

    @overload
    def call(self, action: Literal["has_collection"], *, collection_name: str) -> bool: ...

    def call(self, action: ReadAction, **kw: Any) -> Any:
        if self._client is None:
            raise SourceError("READER_CLOSED")
        if action not in ALLOWED_READS:
            raise SourceError("FORBIDDEN_OPERATION", "source")

        client = self._client

        def invoke() -> Any:
            fn = getattr(client, action)
            with observe_attempts(client, fn, self.meter.observe):
                return fn(**kw, timeout=self.o.timeout, retry_times=0)

        return self.meter.execute(self.o, action, invoke)

    def close(self) -> None:
        if self._client is None:
            return
        try:
            with _quiet_request():
                self._client.close()
        except Exception:
            with self.meter.lock:
                self.meter.close_failures += 1
        finally:
            with self.meter.lock:
                self.meter.open -= 1
            self._client = None

    def __enter__(self) -> Reader:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def sdk_version() -> str:
    try:
        return importlib.metadata.version("pymilvus")
    except importlib.metadata.PackageNotFoundError:
        from pymilvus import __version__

        return __version__
