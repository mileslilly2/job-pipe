"""SQLite connections, base schema installation, and additive migrations."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from jobpipe.core.persistence.schema import APPLICATION_EXECUTION_SCHEMA, EXTERNAL_ACQUISITION_SCHEMA, INTELLIGENCE_SCHEMA, OPPORTUNITY_ACTION_SCHEMA, SCHEMA, STRUCTURED_EMPLOYMENT_SCHEMA, WORKFLOW_SCHEMA
from jobpipe.core.utils import db_path, ensure_dir

def connect(path: Path | None = None, *, mode: str = "rwc") -> sqlite3.Connection:
    """Open the workspace SQLite database with an explicit access mode.

    Args:
        path: Optional disposable or alternate database path.
        mode: ``ro`` reads without creation, ``rw`` requires an existing file,
            and ``rwc`` preserves the existing create-capable behavior.

    Raises:
        ValueError: If ``mode`` is outside the three supported SQLite modes.
    """
    actual = path or db_path()
    # 1. Reject unsupported modes before touching the selected path.
    if mode not in {"ro", "rw", "rwc"}:
        raise ValueError("Unsupported SQLite access mode")
    # 2. Create only for the existing create-capable mode; SQLite enforces ro/rw.
    if mode == "rwc":
        ensure_dir(actual.parent)
    # 3. Return the same row-oriented connection used by existing services.
    conn = sqlite3.connect(actual.resolve().as_uri() + f"?mode={mode}", uri=True)
    conn.row_factory = sqlite3.Row
    return conn
def initialize_schema(conn: sqlite3.Connection) -> None:
    """Install additive schema and migrations in one caller-owned transaction.

    Acquisition, structured employment, and intelligence receipt/history tables
    are installed alongside existing persistence schema. These tables do not
    backfill or rewrite existing discovery/application records; older additive
    column migrations still run in their established order.
    """
    # 1. Install all tables under the existing immediate migration transaction.
    conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + APPLICATION_EXECUTION_SCHEMA + WORKFLOW_SCHEMA + EXTERNAL_ACQUISITION_SCHEMA + STRUCTURED_EMPLOYMENT_SCHEMA + INTELLIGENCE_SCHEMA + OPPORTUNITY_ACTION_SCHEMA)
    # 2. Backfill old columns before indexes rely on their values.
    _migrate_jobs(conn)
    _migrate_job_analysis(conn)
    _migrate_source_run_stats(conn)
    _migrate_discovery_verifications(conn)
    # 3. Reassert stable lookup indexes only after additive column migrations.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_provider_external_id ON jobs(provider, external_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_review_queue ON jobs(status, fit_score DESC, discovered_at ASC, id ASC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source_id)")



def _migrate_discovery_verifications(conn: sqlite3.Connection) -> None:
    """Separate verification time from the time an attempt was made."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(discovery_verification_attempts)")}
    if "verified_at" not in columns:
        conn.execute("ALTER TABLE discovery_verification_attempts ADD COLUMN verified_at TEXT")
    conn.execute("""UPDATE discovery_verification_attempts
        SET verified_at=attempted_at
        WHERE verified_at IS NULL AND status IN ('verified_active','verified_closed')""")
def _migrate_jobs(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    additions = {
        "provider": "TEXT",
        "external_id": "TEXT",
        "source_id": "TEXT",
        "remote": "INTEGER NOT NULL DEFAULT 0",
        "apply_url": "TEXT",
        "posted_at": "TEXT",
        "discovered_at": "TEXT",
        "fit_score": "INTEGER",
        "status": "TEXT NOT NULL DEFAULT 'new'",
    }
    for column, ddl in additions.items():
        if column not in columns:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} {ddl}")

    if not columns:
        return

    conn.execute("UPDATE jobs SET provider = COALESCE(NULLIF(provider, ''), 'manual')")
    conn.execute("UPDATE jobs SET external_id = COALESCE(NULLIF(external_id, ''), 'legacy:' || id)")
    conn.execute("UPDATE jobs SET remote = CASE WHEN lower(COALESCE(remote_type, '')) = 'remote' THEN 1 ELSE COALESCE(remote, 0) END")
    conn.execute("UPDATE jobs SET apply_url = COALESCE(NULLIF(apply_url, ''), source_url)")
    conn.execute("UPDATE jobs SET discovered_at = COALESCE(NULLIF(discovered_at, ''), created_at, updated_at, CURRENT_TIMESTAMP)")
    conn.execute("UPDATE jobs SET status = COALESCE(NULLIF(status, ''), 'saved')")
    conn.execute(
        """
        UPDATE jobs
        SET fit_score = COALESCE(
            fit_score,
            (SELECT job_analysis.fit_score FROM job_analysis WHERE job_analysis.job_id = jobs.id)
        )
        """
    )
def _migrate_job_analysis(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(job_analysis)").fetchall()}
    required = {
        "recommendation": "TEXT",
        "skip_reason": "TEXT",
        "eligibility_flags_json": "TEXT",
    }
    for column, ddl in required.items():
        if column not in columns:
            conn.execute(f"ALTER TABLE job_analysis ADD COLUMN {column} {ddl}")
def _migrate_source_run_stats(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(source_run_stats)")}
    if "indexed" not in columns:
        conn.execute("ALTER TABLE source_run_stats ADD COLUMN indexed INTEGER")
