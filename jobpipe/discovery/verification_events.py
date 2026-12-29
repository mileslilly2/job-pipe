"""Shared read-only access to append-only independent verification history."""
from __future__ import annotations

from contextlib import closing
import json
from typing import Any

from jobpipe.core.persistence.database import connect
from jobpipe.discovery.external_contracts import ExternalAcquisitionError


def history(crawl_id: str, record_id: str, limit: int = 20) -> dict[str, Any]:
    """Return newest-first attempt evidence without retained source bodies.

    Args:
        crawl_id: 32-character producer crawl identity.
        record_id: 64-character immutable structured-record identity.
        limit: Maximum attempt rows (1–100).
    Returns:
        Attempt metadata and parsed categorical evidence, newest first.
    Raises:
        ExternalAcquisitionError: If ``limit`` is outside its row-count bound.
    """
    if not 1 <= limit <= 100:
        raise ExternalAcquisitionError("invalid independent verification history bound")
    with closing(connect(mode="ro")) as conn:
        rows = [dict(row) for row in conn.execute("""SELECT * FROM independent_verification_attempts
            WHERE crawl_id=? AND record_id=? ORDER BY id DESC LIMIT ?""", (crawl_id, record_id, limit))]
    for row in rows:
        row["evidence"] = json.loads(row.pop("evidence_json"))
    return {"crawl_id": crawl_id, "record_id": record_id, "attempts": rows}
