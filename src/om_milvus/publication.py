"""Prepare, validate identities and deliver one database in bounded batches.

Only the coordinator touches SQLite. CLI workers may read and write concurrently.
The workflow yields a creation to its synchronous sink, then checks it on resume.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass

from .catalog import Catalog, fqn, previous
from .contracts import Bundle, Create, Metadata, Records, VerifiedRecords
from .discovery import extract, names
from .errors import IncompleteMetadata
from .governance import enrich, lineage, tag_labels
from .reader import Reader
from .report import RunReport
from .state import Journal


def consume(creates: Records | VerifiedRecords, sink: Callable[[Create], None]) -> Metadata | None:
    """Resume after every sink call, including the final readback after the last yield."""
    try:
        while True:
            try:
                item = next(creates)
            except StopIteration as done:
                return done.value
            sink(item)
    finally:
        creates.close()


@dataclass(slots=True)
class Pending:
    bundle: Bundle
    old: Metadata | None
    before: Metadata


class AliasClaims:
    """Do not bind a new alias until the rest of the database has been observed."""

    def __init__(self) -> None:
        self.owners: dict[str, str] = {}
        self.deferred: dict[str, tuple[str, tuple[str, ...]]] = {}

    def defer(self, name: str, pending: Pending, confirm: bool) -> bool:
        data = pending.bundle.data
        aliases = tuple(data.get("aliases", []))
        identity = (data["id"], aliases)
        if confirm:
            if self.deferred[name] != identity:
                raise IncompleteMetadata("STALE_ALIAS", "aliases")
            return False
        for alias in aliases:
            if self.owners.setdefault(alias, name) != name:
                raise IncompleteMetadata("AMBIGUOUS_ALIAS", "aliases")
        if set(aliases).difference(pending.before.get("aliases", [])):
            # Keep only identifiers, never a database worth of definitions.
            self.deferred[name] = identity
            return True
        return False


class Publisher:
    def __init__(
        self,
        db: str,
        journal: Journal,
        catalog: Catalog,
        report: RunReport,
        reader_for: Callable[[str], Reader],
        entries: dict[str, list[Metadata]],
        *,
        workflow: bool,
    ) -> None:
        self.db = db
        self.journal = journal
        self.o = journal.o
        self.catalog = catalog
        self.report = report
        self.reader_for = reader_for
        self.entries = entries
        self.workflow = workflow
        self.workers = 1 if workflow else self.o.maxWorkers
        self.claims = AliasClaims()
        self.connections = ExitStack()
        self.local = threading.local()
        self.lock = threading.Lock()
        self.failed = False

    def _reader(self) -> Reader:
        if not hasattr(self.local, "reader"):
            reader = self.reader_for(self.db)
            with self.lock:
                self.connections.callback(reader.close)
            self.local.reader = reader
        return self.local.reader

    def _prepare(self, name: str) -> Pending:
        key = fqn(self.o.service, self.db, "default", name)
        old = self.catalog.read(key)
        before = previous(old, self.o.instance, self.db, name)
        bundle = extract(self._reader(), name, before)
        enrich(bundle, before, key, self.o, self.entries)
        return Pending(bundle, old, before)

    def _publish(self, item: Pending) -> VerifiedRecords:
        b = item.bundle
        records = self.catalog.write(
            self.o.service, b.data, item.old, tags=tag_labels(item.old, b, self.o)
        )
        saved = yield from records
        if saved is None:
            raise IncompleteMetadata("TABLE_READBACK", "catalog")
        lineage(self.catalog, saved, b, self.o)
        return saved

    def _standalone(self, item: Pending) -> Metadata | None:
        return consume(self._publish(item), self.catalog.create)

    def _ready(self, item: Pending, name: str, confirm: bool) -> bool:
        b = item.bundle
        if b.partial:
            self.failed = True
            self.report.partial(self.db, name, b.warnings)
        elif self.o.includeAliases and self.claims.defer(name, item, confirm):
            return False
        for code in b.warnings:
            self.report.warn(code, self.db, name)
        if b.partial:
            return False
        self.journal.verify_identity(self.db, name, b.data["id"], item.old)
        if self.o.includeAliases:
            self.journal.reserve_aliases(self.db, name, b.data["id"], b.data.get("aliases", []))
        return True

    def _checkpoint(self, item: Pending, saved: Metadata | None) -> None:
        if saved is None:
            raise IncompleteMetadata("TABLE_READBACK", "catalog")
        self.journal.success(item.bundle, saved, item.before)
        self.report.data["succeeded"] += 1

    def _failed(self, name: str, exc: Exception) -> None:
        self.failed = True
        self.report.fail(exc, self.db, name)

    def _batch(self, batch: list[str], pool: ThreadPoolExecutor | None, *, confirm: bool) -> Records:
        # A workflow must use its SDK client and yield on the calling thread.
        reads = {name: pool.submit(self._prepare, name) for name in batch} if pool else {}
        writes: dict[str, tuple[Pending, Future[Metadata | None]]] = {}
        for name in batch:
            try:
                item = reads[name].result() if pool else self._prepare(name)
                if not self._ready(item, name, confirm):
                    continue
                if pool:
                    writes[name] = (item, pool.submit(self._standalone, item))
                else:
                    saved = yield from self._publish(item)
                    self._checkpoint(item, saved)
            except Exception as exc:
                self._failed(name, exc)
        for name, (pending, future) in writes.items():
            try:
                self._checkpoint(pending, future.result())
            except Exception as exc:
                self._failed(name, exc)

    def _release_transfers(self, pool: ThreadPoolExecutor | None) -> None:
        """Break circular waits without publishing an incoming alias first."""
        deferred = self.claims.deferred
        outgoing: dict[str, set[str]] = {}
        participants: set[str] = set()
        for target, (cid, incoming) in deferred.items():
            for alias in incoming:
                prior = self.journal.alias_claim(self.db, alias)
                if not prior or (prior["owner"] == target and prior["cid"] == cid):
                    continue
                owner = prior["owner"]
                if owner not in deferred or deferred[owner][0] != prior["cid"]:
                    # The ordinary reservation check must still block this transfer.
                    return
                outgoing.setdefault(owner, set()).add(alias)
                participants.update((owner, target))
        if not outgoing:
            return

        # Recheck participants before the first removal. Keep only identities in memory.
        for name in sorted(participants):
            current = pool.submit(self._prepare, name).result() if pool else self._prepare(name)
            if current.bundle.partial:
                raise IncompleteMetadata("UNCONFIRMED_ALIAS", "aliases")
            self.claims.defer(name, current, confirm=True)
            if name in outgoing:
                # A missing alias list is not evidence of a previously committed removal.
                names(current.before.get("aliases"))
            row = self.journal.row(self.db, name)
            if row is None and name not in outgoing:
                continue  # A new destination has no checkpoint yet.
            if (
                not row
                or not current.old
                or row["tid"] != current.old["id"]
                or row["cid"] != deferred[name][0]
            ):
                raise IncompleteMetadata("ALIAS_OWNER_UNVERIFIED", "aliases")

        for name, removed in outgoing.items():
            cid = deferred[name][0]
            # A previous attempt may have committed remotely but lost its acknowledgement.
            old = self.catalog.read(fqn(self.o.service, self.db, "default", name))
            before = previous(old, self.o.instance, self.db, name)
            row = self.journal.row(self.db, name)
            if not old or not row or row["tid"] != old["id"] or before["id"] != cid:
                raise IncompleteMetadata("ALIAS_OWNER_UNVERIFIED", "aliases")
            aliases = names(before.get("aliases"))
            kept = [alias for alias in aliases if alias not in removed]
            if kept != aliases:
                staged = {**before, "aliases": kept}
                consume(self.catalog.write(self.o.service, staged, old), self.catalog.create)
            self.journal.release_aliases(self.db, name, cid, removed)

    def records(self, selected: list[str]) -> Records:
        with self.connections, ExitStack() as sessions, ExitStack() as workers:
            pool = (
                None
                if self.workflow
                else workers.enter_context(
                    ThreadPoolExecutor(
                        max_workers=self.workers,
                        initializer=self.catalog.bind_worker,
                        initargs=(sessions,),
                    )
                )
            )
            for start in range(0, len(selected), self.workers):
                yield from self._batch(selected[start : start + self.workers], pool, confirm=False)
            deferred = list(self.claims.deferred)
            if self.failed:
                for name in deferred:
                    self._failed(name, IncompleteMetadata("UNCONFIRMED_ALIAS", "aliases"))
                return
            if deferred and not self.o.filtered:
                self._release_transfers(pool)
            for start in range(0, len(deferred), self.workers):
                yield from self._batch(deferred[start : start + self.workers], pool, confirm=True)
