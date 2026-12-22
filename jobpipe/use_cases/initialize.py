"""Explicit workspace initialization that composes schema setup and index backfill."""
from __future__ import annotations

from pathlib import Path

from jobpipe.core.persistence import database
from jobpipe.discovery.index import backfill_canonical


def init_database(path: Path | None = None) -> None:
    """Install the existing schema and backfill the canonical discovery index."""
    with database.connect(path) as conn:
        database.initialize_schema(conn)
        backfill_canonical(conn)
