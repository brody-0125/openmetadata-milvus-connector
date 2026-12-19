"""Detect unstable search traversal without retaining all table IDs in Python."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .contracts import Metadata
from .errors import CatalogError


@contextmanager
def unique_tables(tables: Iterator[Metadata]) -> Iterator[Iterator[Metadata]]:
    """Reject a repeated ID rather than count it twice or choose conflicting metadata."""
    try:
        with (
            TemporaryDirectory(prefix="om-milvus-search-") as directory,
            closing(sqlite3.connect(Path(directory) / "seen.sqlite")) as db,
        ):
            # Disposable, per-command state. Bound the page cache and skip journaling.
            db.execute("PRAGMA cache_size = -512")
            db.execute("PRAGMA journal_mode = OFF")
            db.execute("CREATE TABLE seen (identity TEXT PRIMARY KEY) WITHOUT ROWID")

            def track() -> Iterator[Metadata]:
                for table in tables:
                    uid = table.get("id")
                    key = (
                        "id:" + uid
                        if isinstance(uid, str) and uid
                        else "fqn:" + table["fullyQualifiedName"]
                    )
                    cursor = db.execute("INSERT OR IGNORE INTO seen VALUES (?)", (key,))
                    if cursor.rowcount != 1:
                        raise CatalogError("UNSTABLE_SEARCH_PAGE")
                    yield table

            yield track()
    except (OSError, sqlite3.Error):
        raise CatalogError("SEARCH_TRACKING_UNAVAILABLE") from None
