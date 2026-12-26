"""Shared errors and reference checks for external acquisition staging."""
from __future__ import annotations

import json
import sqlite3

from jobpipe.core.errors import ServiceError


class ExternalAcquisitionError(ServiceError):
    """An external artifact violates its contract or recipient safety limits."""

    def __init__(self, message: str):
        super().__init__("invalid_external_bundle", message)


def check_staged_references(conn: sqlite3.Connection, crawl_id: str) -> None:
    """Reject conflicting references while leaving absent dependencies staged.

    Args:
        conn: Caller-owned transaction with row-oriented SQLite results.
        crawl_id: Producer crawl whose available dependencies are checked.
    Raises:
        ExternalAcquisitionError: Present acquisition or extraction evidence conflicts.
    """
    # 1. Join only references that have arrived; missing slices remain unresolved.
    rows = conn.execute("""SELECT r.record_json, a.record_json AS attempt_json,
        d.record_json AS acquisition_json FROM structured_records r
        LEFT JOIN structured_attempts a ON a.crawl_id=r.crawl_id AND a.id=r.extraction_id
        LEFT JOIN external_acquisition_documents d ON d.crawl_id=r.crawl_id AND
            d.id=json_extract(r.record_json,'$.source.acquisition_id')
        WHERE r.crawl_id=?""", (crawl_id,))
    # 2. Contradictory present references abort the caller's transaction.
    seen: dict[str, int] = {}
    for row in rows:
        record = json.loads(row["record_json"])
        if row["attempt_json"]:
            attempt = json.loads(row["attempt_json"])
            seen[attempt["id"]] = seen.get(attempt["id"], 0) + 1
            if seen[attempt["id"]] > attempt["record_count"]:
                raise ExternalAcquisitionError("structured extraction record count conflicts")
            if any(attempt[key] != record[key] for key in ("source", "extractor", "extracted_at", "config_hash", "revision")):
                raise ExternalAcquisitionError("structured extraction reference conflicts")
            if ((attempt["status"] == "success" and record["validation"] != "valid") or
                    (attempt["status"] == "invalid" and record["validation"] != "invalid")):
                raise ExternalAcquisitionError("structured extraction status conflicts")
        if row["acquisition_json"]:
            source, acquisition = record["source"], json.loads(row["acquisition_json"])
            if any(source[a] != acquisition[b] for a, b in (("document_id", "document_id"), ("source_url", "final_url"),
                    ("acquired_at", "retrieved_at"), ("content_hash", "content_hash"), ("retained", "retained"))):
                raise ExternalAcquisitionError("structured acquisition reference conflicts")

