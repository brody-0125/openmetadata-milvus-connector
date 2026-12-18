"""Run accounting on the coordinator thread. Only stable issue codes are exported."""

from __future__ import annotations

import sqlite3
import time
import uuid
from datetime import UTC, datetime

from .catalog import fqn
from .config import Options
from .contracts import Metadata
from .errors import InvalidMetadata, Problem, StateError
from .model import digest
from .reader import Meter


def utc() -> str:
    return datetime.now(UTC).isoformat()


class RunReport:
    def __init__(self, o: Options) -> None:
        self.service = o.service
        self.start = time.monotonic()
        self.complete = True
        self.data: Metadata = {
            "runId": str(uuid.uuid4()),
            "service": o.service,
            "instance": o.instance,
            "optionsVersion": 1,
            "filterHash": digest(
                [
                    o.databaseFilterPattern,
                    o.schemaFilterPattern,
                    o.tableFilterPattern,
                    o.useFqnForFiltering,
                ]
            ),
            "visibilityHash": digest(o.visibilityKey) if o.visibilityKey else None,
            "startedAt": utc(),
            "status": "RUNNING",
            "discovered": 0,
            "excluded": 0,
            "succeeded": 0,
            "partial": 0,
            "failed": 0,
            "warnings": 0,
            "warningCodes": {},
            "issues": [],
            "issueCount": 0,
            "warningDetails": [],
            "events": {},
            "unknownDatabases": [],
            "deletion": {"deleted": 0, "reason": "INCOMPLETE"},
        }

    def fail(
        self, exc: Exception, db: str | None = None, name: str | None = None, stage: str = "discovery"
    ) -> None:
        if isinstance(exc, Problem):
            problem = exc
        elif isinstance(exc, sqlite3.Error):
            problem = StateError("STATE_UNAVAILABLE")
        else:
            problem = InvalidMetadata("INVALID_RESPONSE", stage)
        self._issue(db, name, problem.stage, problem.code, problem.incomplete)

    def _issue(
        self, db: str | None, name: str | None, stage: str, code: str | list[str], incomplete: bool
    ) -> None:
        self.complete = False
        if name:
            self.data["partial" if incomplete else "failed"] += 1
        self.data["issueCount"] += 1
        if len(self.data["issues"]) < 100:
            issue = {"db": db, "name": name, "stage": stage, "code": code}
            if db:
                issue["fqn"] = fqn(self.service, db, "default", name) if name else fqn(self.service, db)
            self.data["issues"].append(issue)

    def partial(self, db: str, name: str, codes: list[str]) -> None:
        self._issue(db, name, "attributes", codes[:8], True)

    def warn(self, code: str, db: str, name: str | None = None, *, stage: str = "attributes") -> None:
        self.data["warnings"] += 1
        if len(self.data["warningDetails"]) < 100:
            key = fqn(self.service, db, "default", name) if name else fqn(self.service, db)
            self.data["warningDetails"].append({"fqn": key, "stage": stage, "code": code})
        # An index name may be unique for every warning. Retain it only in bounded details.
        aggregate = "index/" + code.rsplit("/", 1)[-1] if code.startswith("index:") else code
        codes = self.data["warningCodes"]
        codes[aggregate] = codes.get(aggregate, 0) + 1

    def account_remaining(self) -> None:
        accounted = sum(self.data[k] for k in ("excluded", "succeeded", "partial", "failed"))
        self.data["failed"] += self.data["discovered"] - accounted

    def status(self) -> str:
        if self.complete:
            return "SUCCESS"
        return "PARTIAL" if self.data["succeeded"] or self.data["partial"] else "FAILED"

    def finish(self, meter: Meter, calls: int, retries: int) -> None:
        self.data.update(
            endedAt=utc(),
            seconds=round(time.monotonic() - self.start, 4),
            sourceCalls=dict(meter.calls),
            sourceRetries=meter.retries + meter.sdk_retries,
            sdkRetries=meter.sdk_retries,
            unobservedReads=meter.unobserved,
            consistencyRetries=meter.consistency_retries,
            catalogCalls=calls,
            catalogRetries=retries,
            openClients=meter.open,
            closeFailures=meter.close_failures,
        )
