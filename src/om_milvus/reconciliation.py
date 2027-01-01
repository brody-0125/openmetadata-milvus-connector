"""Explicitly approved soft deletion of stale *catalog* tables. There are no Milvus writes."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import groupby
from urllib.parse import quote

from .catalog import Catalog, fqn, previous
from .contracts import Metadata
from .discovery import names
from .errors import IncompleteMetadata
from .model import digest
from .reader import Reader
from .state import Journal


@dataclass(frozen=True, slots=True)
class Reconciler:
    """Complete all preflight reads for the exact batch before the first delete."""

    journal: Journal
    catalog: Catalog
    reader_for: Callable[[str], Reader]
    unstable: Callable[[], bool]
    service_id: str
    on_candidate: Callable[[str, str], None] | None = None

    def _candidates(self, scopes: dict[str, set[str]]) -> Iterator[Metadata]:
        for db in scopes:
            yield from self.journal.candidates(db)

    def _confirm_scope(self, scopes: dict[str, set[str]]) -> None:
        options = self.journal.o
        if options.includeAllDatabases:
            with self.reader_for(options.databaseName) as reader:
                if set(names(reader.call("list_databases"))) != scopes.keys():
                    raise IncompleteMetadata("DATABASE_SET_CHANGED", "deletion")
        for db, seen in scopes.items():
            if not seen:
                raise IncompleteMetadata("EMPTY_SCOPE", "deletion")
            with self.reader_for(db) as reader:
                if set(names(reader.call("list_collections"))) != seen:
                    raise IncompleteMetadata("SCOPE_CHANGED", "deletion")

    def _preflight(self, target: Metadata, reader: Reader) -> None:
        o = self.journal.o
        db, name = target["db"], target["name"]
        if reader.call("has_collection", collection_name=name) is not False:
            raise IncompleteMetadata("REAPPEARED", "deletion")
        old = self.catalog.read(fqn(o.service, db, "default", name))
        definition = previous(old, o.instance, db, name)
        if (
            not old
            or old["id"] != target["tid"]
            or definition["id"] != target["cid"]
            or digest(definition) != target["checksum"]
        ):
            raise IncompleteMetadata("STALE_TARGET", "deletion")

    def _deleted(self, target: Metadata) -> bool:
        opts = self.journal.o
        path = "/tables/" + quote(target["tid"], safe="")
        row = self.catalog.request("GET", path + "?include=all&fields=extension")
        if (
            not row
            or row.get("id") != target["tid"]
            or row.get("fullyQualifiedName")
            != fqn(opts.service, target["db"], "default", target["name"])
            or type(row.get("deleted")) is not bool
        ):
            raise IncompleteMetadata("DELETE_READBACK", "deletion")
        definition = previous(row, opts.instance, target["db"], target["name"], allow_deleted=True)
        if definition["id"] != target["cid"] or digest(definition) != target["checksum"]:
            raise IncompleteMetadata("DELETE_IDENTITY_MISMATCH", "deletion")
        return bool(row["deleted"])

    def _hold(self, reason: str) -> None:
        self.journal.reset_absences()
        self.journal.report["deletion"]["reason"] = reason

    def recover(self) -> bool:
        """Retire a verified tombstone before considering any new alias owner."""
        if not self.journal.o.markDeletedTables:
            return False
        pending = self.journal.pending_delete(self.service_id)
        if not pending:
            return False
        if self._deleted(pending):
            self.journal.soft_deleted(pending)
            self.journal.report["deletion"]["recovered"] = 1
            self._hold("RECOVERED")
        else:
            self.journal.clear_intent(pending)
            self._hold("DELETE_NOT_APPLIED")
        return True

    def apply(self, scopes: dict[str, set[str]], approved: frozenset[str]) -> None:
        journal = self.journal
        o = journal.o
        out = journal.report["deletion"]
        if not o.markDeletedTables:
            out["reason"] = "DISABLED"
            return
        if (
            not journal.same
            or not o.visibilityKey
            or not scopes
            or journal.moved
            or o.tableFilterPattern is not None
            or o.databaseFilterPattern is not None
            or o.schemaFilterPattern is not None
        ):
            return self._hold("SCOPE_UNCERTAIN")
        if self.unstable():
            return self._hold("UNSTABLE_READS")
        self._confirm_scope(scopes)
        if self.unstable():
            return self._hold("UNSTABLE_READS")
        for db in scopes:
            journal.advance_absences(db)
        remaining = set(approved)
        exact = bool(approved)
        count = 0
        preview: list[str] = []
        preview_limit = min(o.maxDeletesPerRun or 100, 100)
        for target in self._candidates(scopes):
            count += 1
            if target["tid"] not in remaining:
                exact = False
            else:
                remaining.remove(target["tid"])
            if self.on_candidate or count <= preview_limit:
                key = fqn(o.service, target["db"], "default", target["name"])
                if count <= preview_limit:
                    preview.append(key)
                if self.on_candidate:
                    self.on_candidate(key, target["tid"])
        out.update(candidates=count, tables=preview, truncated=count > len(preview))
        if count == 0:
            out["reason"] = "NO_ELIGIBLE_TABLES"
            return
        if not o.maxDeletesPerRun or count > o.maxDeletesPerRun:
            out["reason"] = "LIMIT"
            return
        if not exact or remaining:
            out["reason"] = "APPROVAL_REQUIRED"
            return
        # SQL pages are already grouped by database. Each group shares one dedicated reader.
        for db, targets in groupby(self._candidates(scopes), key=lambda row: row["db"]):
            with self.reader_for(db) as reader:
                for target in targets:
                    self._preflight(target, reader)
        for target in self._candidates(scopes):
            if self.unstable():
                return self._hold("UNSTABLE_READS")
            path = "/tables/" + quote(target["tid"], safe="")
            journal.begin_delete(self.service_id, target)
            self.catalog.request("DELETE", path + "?hardDelete=false&recursive=false")
            if not self._deleted(target):
                raise IncompleteMetadata("DELETE_READBACK", "deletion")
            journal.soft_deleted(target)
            out["deleted"] += 1
        # A retry on the last tombstone has no next iteration to hold the batch.
        if self.unstable():
            return self._hold("UNSTABLE_READS")
        out["reason"] = "VERIFIED"
