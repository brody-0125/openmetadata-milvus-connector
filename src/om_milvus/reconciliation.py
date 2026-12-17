"""Explicitly approved soft deletion of stale *catalog* tables. There are no Milvus writes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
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

    def _preflight(self, target: Metadata) -> None:
        o = self.journal.o
        db, name = target["db"], target["name"]
        with self.reader_for(db) as reader:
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

    def _hold(self, reason: str) -> None:
        self.journal.reset_absences()
        self.journal.report["deletion"]["reason"] = reason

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
            or o.tableFilterPattern
            or o.databaseFilterPattern
            or o.schemaFilterPattern
        ):
            return self._hold("SCOPE_UNCERTAIN")
        if self.unstable():
            return self._hold("UNSTABLE_READS")
        self._confirm_scope(scopes)
        if self.unstable():
            return self._hold("UNSTABLE_READS")
        candidates = [target for db in scopes for target in journal.absences(db)]
        out.update(
            candidates=len(candidates),
            tables=[fqn(o.service, t["db"], "default", t["name"]) for t in candidates],
        )
        if not candidates:
            out["reason"] = "NO_ELIGIBLE_TABLES"
            return
        if not o.maxDeletesPerRun or len(candidates) > o.maxDeletesPerRun:
            out["reason"] = "LIMIT"
            return
        if (
            not approved
            or approved != {t["tid"] for t in candidates}
            or len(approved) != len(candidates)
        ):
            out["reason"] = "APPROVAL_REQUIRED"
            return
        for target in candidates:
            self._preflight(target)
        for target in candidates:
            if self.unstable():
                return self._hold("UNSTABLE_READS")
            path = "/tables/" + quote(target["tid"], safe="")
            self.catalog.request("DELETE", path + "?hardDelete=false&recursive=false")
            check = self.catalog.request("GET", path + "?include=all")
            if not check or check.get("deleted") is not True or check.get("id") != target["tid"]:
                raise IncompleteMetadata("DELETE_READBACK", "deletion")
            journal.soft_deleted(target)
            out["deleted"] += 1
        out["reason"] = "VERIFIED"
