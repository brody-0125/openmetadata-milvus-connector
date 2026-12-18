"""Lifecycle coordinator shared by the CLI and the OpenMetadata source."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from .catalog import Catalog, fqn
from .config import Options
from .contracts import ClientFactory, Metadata, Records, VerifiedRecords
from .discovery import extract, names
from .errors import ConfigurationError, IncompleteMetadata, Problem, SourceError, StateError
from .governance import registry
from .model import props
from .publication import Publisher, consume
from .reader import Meter, Reader, client_factory, sdk_version
from .reconciliation import Reconciler
from .report import RunReport
from .state import Journal, exclusive


class Engine:
    """One independent run. Only check() can operate without a catalog."""

    def __init__(
        self,
        options: Options,
        catalog: Catalog | None,
        *,
        factory: ClientFactory = client_factory,
        approved: Iterable[str] = (),
        workflow: bool = False,
        on_candidate: Callable[[str, str], None] | None = None,
    ) -> None:
        self.o = options
        self._catalog = catalog
        self.factory = factory
        self.approved = frozenset(approved)
        self.on_candidate = on_candidate
        self.workflow = workflow
        self.meter = Meter()
        self.outcome = RunReport(options)
        self.report = self.outcome.data
        self.scopes: dict[str, set[str]] = {}
        self._used = False
        self._properties_failed = False

    @property
    def catalog(self) -> Catalog:
        if self._catalog is None:
            raise ConfigurationError("MISSING_CATALOG")
        return self._catalog

    def reader(self, db: str) -> Reader:
        return Reader(self.o, db, self.meter, self.factory)

    def databases(self) -> list[str]:
        with self.reader(self.o.databaseName) as client:
            reported = str(client.call("get_server_version"))
            self.report["server"] = (
                reported if re.fullmatch(r"v?\d+\.\d+\.\d+(?:[.-]\w+)*", reported) else "UNKNOWN"
            )
            self.report["pymilvus"] = sdk_version()
            return (
                names(client.call("list_databases"))
                if self.o.includeAllDatabases
                else [self.o.databaseName]
            )

    def selected(self, db: str, name: str | None = None) -> bool:
        o = self.o
        if not (
            o.allowed("database", db, fqn(o.service, db))
            and o.allowed("schema", "default", fqn(o.service, db, "default"))
        ):
            return False
        return name is None or o.allowed("table", name, fqn(o.service, db, "default", name))

    def check(self) -> Metadata:
        checks = []
        databases = self.databases()
        if self.o.includeAllDatabases and not self.o.filtered and not databases:
            raise IncompleteMetadata("EMPTY_DATABASE_INVENTORY", "discovery")
        for db in databases:
            if not self.selected(db):
                continue
            with self.reader(db) as client:
                matched = [s for s in names(client.call("list_collections")) if self.selected(db, s)]
                if matched:
                    detail = extract(client, matched[0], {})
                    if detail.partial:
                        failed = next((w for w in detail.warnings if "/" in w), "INCOMPLETE_DETAIL")
                        raise IncompleteMetadata(failed, "test_connection")
                checks.append(
                    {
                        "database": db,
                        "collections": len(matched),
                        "detail": "OK" if matched else "SKIPPED_EMPTY_OR_FILTERED",
                    }
                )
        if self.meter.close_failures:
            raise SourceError("CLOSE_FAILED", "test_connection")
        return {
            "checks": checks,
            "server": self.report["server"],
            "pymilvus": self.report["pymilvus"],
            "sourceCalls": dict(self.meter.calls),
        }

    def database(self, db: str) -> Records:
        if not self.selected(db):
            return
        with self.reader(db) as client:
            all_names = names(client.call("list_collections"))
            selected = [name for name in all_names if self.selected(db, name)]
            self.report["discovered"] += len(all_names)
            self.report["excluded"] += len(all_names) - len(selected)
            self.scopes[db] = set(all_names)
            try:
                description = client.call("describe_database", db_name=db)
                if not isinstance(description, dict) or description.get("name") != db:
                    raise IncompleteMetadata("INVALID_IDENTITY", "describe_database")
                properties = props(description)
            except Problem as exc:
                self._properties_failed = True
                self.outcome.warn("DATABASE_PROPERTIES_" + exc.code, db, stage="describe_database")
                properties = None
        parents = self.catalog.parents(self.o.service, db, properties)
        if self.workflow:
            yield from parents
        else:
            consume(parents, self.catalog.create)
        if self.o.includeAliases:
            self.journal.aliases.setdefault(db, {})
        if selected:
            publisher = Publisher(
                db,
                self.journal,
                self.catalog,
                self.outcome,
                self.reader,
                self.entries,
                workflow=self.workflow,
            )
            yield from publisher.records(selected)

    def _unstable(self) -> bool:
        return bool(
            self.meter.retries
            or self.meter.sdk_retries
            or self.meter.unobserved
            or self.meter.consistency_retries
            or self.meter.close_failures
            or self.catalog.retries
            or self._properties_failed
        )

    def _run(self) -> Records:
        o = self.o
        self.entries = registry(o.registryPath)
        service_id = self.catalog.init(o.service, register=False)
        reconciler = Reconciler(
            self.journal, self.catalog, self.reader, self._unstable, service_id, self.on_candidate
        )
        recovered = reconciler.recover()
        databases = self.databases()
        full_inventory = o.includeAllDatabases and not o.filtered
        context = self.journal.visibility_context(service_id)
        if full_inventory:
            missing = sorted(self.journal.missing_databases(context, set(databases)))
            self.report["unknownDatabases"].extend(missing)
            for absent in missing:
                self.outcome.fail(IncompleteMetadata("DATABASE_NOT_VISIBLE", "discovery"), absent)
            if not databases and not missing:
                self.outcome.fail(IncompleteMetadata("EMPTY_DATABASE_INVENTORY", "discovery"))
        for db in databases:
            try:
                yield from self.database(db)
            except Exception as ex:
                if db not in self.scopes:
                    self.report["unknownDatabases"].append(db)
                self.outcome.fail(ex, db, stage="database")
                self.outcome.account_remaining()
        if self.outcome.complete and not self.meter.open and not self.meter.close_failures:
            if full_inventory and not self._unstable():
                self.journal.confirm_databases(context, databases)
            if o.includeAliases and not o.filtered:
                for db, seen in self.journal.aliases.items():
                    self.journal.aliases_confirmed(db, seen)
            if not recovered:
                reconciler.apply(self.scopes, self.approved)
        if self.meter.open or self.meter.close_failures:
            self.outcome.fail(SourceError("CLOSE_FAILED"))

    def stream(self) -> VerifiedRecords:
        if self._used:
            raise StateError("ENGINE_ALREADY_USED")
        self._used = True
        if self.workflow and self.o.markDeletedTables:
            raise ConfigurationError("WORKFLOW_DELETION_OR_OVERRIDE_DISABLED")
        rep = self.report
        try:
            with exclusive(self.o.statePath) as conn:
                self.journal = Journal(conn, self.o, rep)
                try:
                    yield from self._run()
                except Exception as ex:
                    self.outcome.fail(ex, stage="run")
                rep["status"] = self.outcome.status()
                self.journal.finish(rep["status"])
        except Exception as ex:
            self.outcome.fail(ex, stage="state")
            rep["status"] = "FAILED"
        finally:
            self.outcome.finish(self.meter, self.catalog.calls, self.catalog.retries)
        return rep

    def run(self) -> Metadata:
        if self.workflow:
            raise ConfigurationError("WORKFLOW_REQUIRES_STREAM")
        result = consume(self.stream(), self.catalog.create)
        if result is None:
            raise StateError("MISSING_REPORT")
        return result
