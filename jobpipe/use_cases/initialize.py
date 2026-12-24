"""Explicit workspace initialization that composes schema setup and index backfill."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path

from jobpipe.core.persistence import database
from jobpipe.discovery.index import backfill_canonical


def init_database(path: Path | None = None) -> None:
    """Atomically install additive schema changes and rebuild discovery projections."""
    with closing(database.connect(path)) as conn, conn:
        database.initialize_schema(conn)
        backfill_canonical(conn)
