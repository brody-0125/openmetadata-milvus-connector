"""Single-host run fencing and minimal verified checkpoints, never raw SDK responses."""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import Options
from .contracts import Bundle, Metadata
from .errors import IncompleteMetadata, StateError
from .model import compact, digest, walk


@contextmanager
def exclusive(path: str) -> Iterator[sqlite3.Connection]:
    """A process lock fences the full run. A persisted RUNNING marker survives a crash."""
    try:
        with _locked_database(path) as connection:
            yield connection
    except (OSError, sqlite3.Error):
        raise StateError("STATE_UNAVAILABLE") from None


@contextmanager
def _locked_database(path: str) -> Iterator[sqlite3.Connection]:
    root = Path(path).expanduser().resolve()
    root.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(str(root) + ".lock", "a+b") as guard:
        try:
            if sys.platform == "win32":
                import msvcrt

                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StateError("RUN_IN_PROGRESS", "state") from None
        conn = sqlite3.connect(root, timeout=0)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS scope (
              service TEXT PRIMARY KEY, fingerprint TEXT, status TEXT, run TEXT, stamp TEXT
            );
            CREATE TABLE IF NOT EXISTS inventory (
              service TEXT, db TEXT, PRIMARY KEY(service,db)
            );
            CREATE TABLE IF NOT EXISTS database_visibility (
              service TEXT, context TEXT, db TEXT, PRIMARY KEY(service,context,db)
            );
            CREATE TABLE IF NOT EXISTS asset (
              service TEXT, db TEXT, name TEXT, cid TEXT, tid TEXT, checksum TEXT, observed TEXT,
              missing INTEGER DEFAULT 0, run TEXT, PRIMARY KEY(service,db,name)
            );
            CREATE INDEX IF NOT EXISTS by_cid ON asset(service,db,cid);
            CREATE TABLE IF NOT EXISTS alias (
              service TEXT, db TEXT, name TEXT, cid TEXT, PRIMARY KEY(service,db,name)
            );
            CREATE TABLE IF NOT EXISTS pending_delete (
              service TEXT PRIMARY KEY, service_id TEXT, binding TEXT, db TEXT, name TEXT,
              cid TEXT, tid TEXT, checksum TEXT, run TEXT
            );
            CREATE TABLE IF NOT EXISTS events (
              service TEXT, run TEXT, stamp TEXT, db TEXT, name TEXT, kind TEXT, payload TEXT
            );
            """)
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='published_alias'"
            ).fetchone():
                # Seed existing journals from the last confirmed full inventory.
                conn.executescript("""
                BEGIN;
                CREATE TABLE published_alias (
                  service TEXT, db TEXT, name TEXT, cid TEXT, owner TEXT,
                  PRIMARY KEY(service,db,name)
                );
                INSERT INTO published_alias
                  SELECT a.service,a.db,a.name,a.cid,
                    CASE WHEN count(t.name)=1 THEN min(t.name) END
                  FROM alias a LEFT JOIN asset t
                    ON t.service=a.service AND t.db=a.db AND t.cid=a.cid
                  GROUP BY a.service,a.db,a.name,a.cid;
                CREATE INDEX by_alias_owner ON published_alias(service,db,owner);
                COMMIT;
                """)
            yield conn
            conn.commit()
        finally:
            conn.close()


class Journal:
    def __init__(self, conn: sqlite3.Connection, o: Options, report: Metadata) -> None:
        self.c, self.o, self.report = conn, o, report
        self.s, self.run, self.when = o.service, report["runId"], report["startedAt"]
        prior = self.c.execute("SELECT * FROM scope WHERE service=?", (self.s,)).fetchone()
        self.fingerprint = digest(
            [
                o.instance,
                o.uri,
                o.databaseName,
                o.includeAllDatabases,
                o.authType,
                o.visibilityKey,
                o.tableFilterPattern,
                o.schemaFilterPattern,
                o.databaseFilterPattern,
                o.useFqnForFiltering,
                o.markDeletedTables,
                o.maxDeletesPerRun,
                o.missingSuccessfulRuns,
            ]
        )
        self.same = bool(
            prior and prior["fingerprint"] == self.fingerprint and prior["status"] == "SUCCESS"
        )
        if not self.same:
            self.reset_absences()
        self.c.execute(
            "INSERT OR REPLACE INTO scope VALUES (?,?,?,?,?)",
            (self.s, self.fingerprint, "RUNNING", self.run, self.when),
        )
        self.c.commit()
        self.aliases: dict[str, dict[str, str]] = {}
        self.moved: set[tuple[str, str]] = set()

    def reset_absences(self) -> None:
        self.c.execute("UPDATE asset SET missing=0 WHERE service=?", (self.s,))

    def visibility_context(self, service_id: str) -> str:
        o = self.o
        return digest([service_id, o.instance, o.uri, o.databaseName, o.authType, o.visibilityKey])

    def missing_databases(self, context: str, databases: set[str]) -> set[str]:
        """Compare only like-for-like complete inventories, including databases with no assets."""
        known = {
            r[0]
            for r in self.c.execute(
                "SELECT db FROM database_visibility WHERE service=? AND context=?", (self.s, context)
            )
        }
        if not known and self.same:
            # Older journals tracked only deletion-enabled inventories.
            known.update(
                r[0] for r in self.c.execute("SELECT db FROM inventory WHERE service=?", (self.s,))
            )
        return known - databases

    def confirm_databases(self, context: str, databases: list[str]) -> None:
        self.c.executemany(
            "INSERT OR IGNORE INTO database_visibility VALUES(?,?,?)",
            ((self.s, context, db) for db in databases),
        )
        self.c.execute("DELETE FROM inventory WHERE service=?", (self.s,))

    def row(self, db: str, name: str) -> sqlite3.Row | None:
        return self.c.execute(
            "SELECT * FROM asset WHERE service=? AND db=? AND name=?", (self.s, db, name)
        ).fetchone()

    def event(self, db: str, name: str, kind: str, **info: Any) -> None:
        self.c.execute(
            "INSERT INTO events VALUES(?,?,?,?,?,?,?)",
            (self.s, self.run, self.when, db, name, kind, compact(info)),
        )
        self.report["events"][kind] = self.report["events"].get(kind, 0) + 1

    def verify_identity(self, db: str, name: str, cid: str, old: Metadata | None) -> None:
        row = self.row(db, name)
        if row and (cid != row["cid"] or not old or old["id"] != row["tid"] or old.get("deleted")):
            raise StateError("IDENTITY_CONFLICT", "identity")
        prior = self.c.execute(
            "SELECT name FROM asset WHERE service=? AND db=? AND cid=? AND name<>?",
            (self.s, db, cid, name),
        ).fetchone()
        if prior:
            self.moved.add((db, prior["name"]))
            self.event(db, name, "RENAME_CANDIDATE", former=prior["name"], collectionId=cid)

    def alias_claim(self, db: str, alias: str) -> sqlite3.Row | None:
        return self.c.execute(
            "SELECT cid,owner FROM published_alias WHERE service=? AND db=? AND name=?",
            (self.s, db, alias),
        ).fetchone()

    def alias_available(self, db: str, name: str, cid: str, alias: str) -> bool:
        prior = self.alias_claim(db, alias)
        return prior is None or (prior["cid"] == cid and prior["owner"] == name)

    def release_aliases(self, db: str, name: str, cid: str, aliases: set[str]) -> None:
        """Retire only verified removals. Leave the full-inventory event baseline intact."""
        self.c.executemany(
            "DELETE FROM published_alias WHERE service=? AND db=? AND owner=? AND cid=? AND name=?",
            [(self.s, db, name, cid, alias) for alias in aliases],
        )

    def reserve_aliases(self, db: str, name: str, cid: str, aliases: list[str]) -> None:
        """Fence a claim before a sink or HTTP write can make it externally visible."""
        if not aliases:
            return
        if not all(self.alias_available(db, name, cid, a) for a in aliases):
            raise IncompleteMetadata("ALIAS_OWNER_UNVERIFIED", "aliases")
        inserted = self.c.executemany(
            "INSERT OR IGNORE INTO published_alias VALUES (?,?,?,?,?)",
            [(self.s, db, alias, cid, name) for alias in aliases],
        )
        if inserted.rowcount:
            self.c.commit()

    def success(self, b: Bundle, table: Metadata, prev: Metadata) -> None:
        d = b.data
        db, name, cid = d["database"], d["collection"], d["id"]
        observed = {**b.observed, "observedAt": self.when}
        self.c.execute(
            "INSERT OR REPLACE INTO asset VALUES (?,?,?,?,?,?,?,0,?)",
            (self.s, db, name, cid, table["id"], digest(d), compact(observed), self.run),
        )
        before = {tuple(f["path"]): f["id"] for f in walk(prev.get("fields", []))}
        for f in walk(d["fields"]):
            was = before.get(tuple(f["path"]))
            if was and was != f["id"]:
                self.event(db, name, "FIELD_RECREATED", path=f["path"], old=was, new=f["id"])
        if self.o.includeAliases:
            # Only a verified write (or read of unchanged state) retires a claim.
            # Filtered runs update claims but never advance the full-inventory event baseline.
            self.c.execute(
                "DELETE FROM published_alias WHERE service=? AND db=? AND owner=? AND cid=?",
                (self.s, db, name, cid),
            )
            self.c.executemany(
                "INSERT INTO published_alias VALUES (?,?,?,?,?)",
                [(self.s, db, a, cid, name) for a in d.get("aliases", [])],
            )
            seen = self.aliases.setdefault(db, {})
            for a in d.get("aliases", []):
                if a in seen and seen[a] != cid:
                    raise StateError("AMBIGUOUS_ALIAS", "aliases")
                seen[a] = cid

    def aliases_confirmed(self, db: str, names: dict[str, str]) -> None:
        old = {
            r["name"]: r["cid"]
            for r in self.c.execute("SELECT name,cid FROM alias WHERE service=? AND db=?", (self.s, db))
        }
        for key, cid in names.items():
            if key not in old:
                self.event(db, key, "ALIAS_CREATED", current=cid)
            elif old[key] != cid:
                self.event(db, key, "ALIAS_RETARGETED", previous=old[key], current=cid)
            self.c.execute("INSERT OR REPLACE INTO alias VALUES(?,?,?,?)", (self.s, db, key, cid))
        for a in old.keys() - names.keys():
            if self.c.execute(
                "SELECT 1 FROM published_alias WHERE service=? AND db=? AND name=?", (self.s, db, a)
            ).fetchone():
                continue
            self.event(db, a, "ALIAS_REMOVED", previous=old[a])
            self.c.execute("DELETE FROM alias WHERE service=? AND db=? AND name=?", (self.s, db, a))

    def advance_absences(self, db: str) -> None:
        # Reconciliation has already excluded moved or filtered inventories.
        self.c.execute(
            "UPDATE asset SET missing=missing+1 WHERE service=? AND db=? AND run<>?",
            (self.s, db, self.run),
        )

    def candidates(self, db: str) -> Iterator[Metadata]:
        """Use a stable key even when confirmed rows disappear between pages."""
        after = ""
        while True:
            page = list(
                self.c.execute(
                    """SELECT db,name,cid,tid,checksum FROM asset
                   WHERE service=? AND db=? AND name>? AND run<>? AND missing>=?
                   ORDER BY name LIMIT 128""",
                    (self.s, db, after, self.run, self.o.missingSuccessfulRuns),
                )
            )
            if not page:
                return
            for row in page:
                yield dict(row)
            after = page[-1]["name"]

    def begin_delete(self, service_id: str, asset: Metadata) -> None:
        """Persist the approved identity before the catalog can observe the request."""
        self.c.execute(
            "INSERT INTO pending_delete VALUES(?,?,?,?,?,?,?,?,?)",
            (
                self.s,
                service_id,
                self.fingerprint,
                asset["db"],
                asset["name"],
                asset["cid"],
                asset["tid"],
                asset["checksum"],
                self.run,
            ),
        )
        self.c.commit()

    def pending_delete(self, service_id: str) -> Metadata | None:
        item = self.c.execute("SELECT * FROM pending_delete WHERE service=?", (self.s,)).fetchone()
        if item is None:
            return None
        row = self.row(item["db"], item["name"])
        if (
            item["service_id"] != service_id
            or item["binding"] != self.fingerprint
            or not row
            or any(row[k] != item[k] for k in ("tid", "cid", "checksum"))
        ):
            raise StateError("PENDING_DELETE_MISMATCH", "deletion")
        return dict(item)

    def clear_intent(self, asset: Metadata) -> None:
        self.c.execute("DELETE FROM pending_delete WHERE service=? AND tid=?", (self.s, asset["tid"]))
        self.c.commit()

    def soft_deleted(self, asset: Metadata) -> None:
        self.c.execute(
            "DELETE FROM asset WHERE service=? AND db=? AND name=? AND tid=?",
            (self.s, asset["db"], asset["name"], asset["tid"]),
        )
        self.c.execute(
            "DELETE FROM published_alias WHERE service=? AND db=? AND owner=? AND cid=?",
            (self.s, asset["db"], asset["name"], asset["cid"]),
        )
        self.event(asset["db"], asset["name"], "SOFT_DELETED", collectionId=asset["cid"])
        self.clear_intent(asset)

    def finish(self, status: str) -> None:
        if status != "SUCCESS":
            self.reset_absences()
        self.c.execute(
            "UPDATE scope SET status=? WHERE service=? AND run=?", (status, self.s, self.run)
        )
        self.c.commit()
