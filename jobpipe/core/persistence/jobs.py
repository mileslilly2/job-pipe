"""Canonical job, analysis, application, and feedback persistence operations."""
from __future__ import annotations

import csv
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from jobpipe.core.persistence.database import connect
from jobpipe.core.utils import dump_json, now_iso

def set_review_status(job_id: int, status: str) -> None:
    """Update a job's review status without changing application status."""
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
            (status, now_iso(), job_id),
        )

def fetch_one(query: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    """Run a parameterized read-only query and return its first row, if any."""
    with closing(connect(mode="ro")) as conn:
        return conn.execute(query, params).fetchone()

def fetch_all(query: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    """Run a parameterized read-only query and return all rows."""
    with closing(connect(mode="ro")) as conn:
        return conn.execute(query, params).fetchall()

def get_job(job_id: int) -> sqlite3.Row | None:
    """Find one canonical job by its local database ID."""
    return fetch_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

def get_job_by_provider_external_id(provider: str, external_id: str) -> sqlite3.Row | None:
    """Find one canonical job by its provider identity."""
    return fetch_one("SELECT * FROM jobs WHERE provider = ? AND external_id = ?", (provider, external_id))

def get_analysis(job_id: int) -> sqlite3.Row | None:
    """Return the saved analysis row for a job, if one exists."""
    return fetch_one("SELECT * FROM job_analysis WHERE job_id = ?", (job_id,))

def get_classification(job_id: int) -> sqlite3.Row | None:
    """Return the saved canonical classification row for a job, if present."""
    return fetch_one("SELECT * FROM job_classifications WHERE job_id = ?", (job_id,))


def get_application(job_id: int) -> sqlite3.Row | None:
    """Return the separate application-tracker row for a job, if present."""
    return fetch_one("SELECT * FROM applications WHERE job_id = ?", (job_id,))

def set_followup_at(job_id: int, followup_at: str | None) -> None:
    """Set or clear a tracked application's follow-up timestamp."""
    with connect() as conn:
        conn.execute(
            """
            UPDATE applications
            SET followup_at = ?, updated_at = ?
            WHERE job_id = ?
            """,
            (followup_at, now_iso(), job_id),
        )

def upsert_analysis(job_id: int, analysis: dict[str, Any]) -> None:
    """Save deterministic analysis fields and preserve the established status transition."""
    timestamp = now_iso()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO job_analysis (
                job_id, role_type, seniority_level, fit_score, risk_score, quality_score,
                recommendation, skip_reason, matched_keywords_json, missing_keywords_json, red_flags_json,
                eligibility_flags_json, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                role_type = excluded.role_type,
                seniority_level = excluded.seniority_level,
                fit_score = excluded.fit_score,
                risk_score = excluded.risk_score,
                quality_score = excluded.quality_score,
                recommendation = excluded.recommendation,
                skip_reason = excluded.skip_reason,
                matched_keywords_json = excluded.matched_keywords_json,
                missing_keywords_json = excluded.missing_keywords_json,
                red_flags_json = excluded.red_flags_json,
                eligibility_flags_json = excluded.eligibility_flags_json,
                notes = excluded.notes,
                created_at = excluded.created_at
            """,
            (
                job_id,
                analysis["role_type"],
                analysis["seniority_level"],
                analysis["fit_score"],
                analysis["risk_score"],
                analysis["quality_score"],
                analysis["recommendation"],
                analysis["skip_reason"],
                dump_json(analysis["matched_keywords"]),
                dump_json(analysis["missing_keywords"]),
                dump_json(analysis["red_flags"]),
                dump_json(analysis["eligibility_flags"]),
                analysis["notes"],
                timestamp,
            ),
        )
        conn.execute(
            """
            INSERT INTO applications (job_id, status, created_at, updated_at)
            VALUES (?, 'analyzed', ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET status = 'analyzed', updated_at = excluded.updated_at
            """,
            (job_id, timestamp, timestamp),
        )

def upsert_packet_paths(job_id: int, resume_path: str = "", packet_path: str = "", answers_path: str = "", cover_note_path: str = "") -> None:
    """Record nonempty generated paths without erasing existing artifact paths."""
    timestamp = now_iso()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO application_packets (job_id, resume_path, packet_path, answers_path, cover_note_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                resume_path = CASE WHEN excluded.resume_path = '' THEN application_packets.resume_path ELSE excluded.resume_path END,
                packet_path = CASE WHEN excluded.packet_path = '' THEN application_packets.packet_path ELSE excluded.packet_path END,
                answers_path = CASE WHEN excluded.answers_path = '' THEN application_packets.answers_path ELSE excluded.answers_path END,
                cover_note_path = CASE WHEN excluded.cover_note_path = '' THEN application_packets.cover_note_path ELSE excluded.cover_note_path END,
                created_at = excluded.created_at
            """,
            (job_id, resume_path, packet_path, answers_path, cover_note_path, timestamp),
        )

def set_status(job_id: int, status: str, notes: str = "") -> None:
    """Update application status, applying the existing applied follow-up default."""
    timestamp = now_iso()
    applied_at = timestamp if status == "applied" else None
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO applications (job_id, status, applied_at, followup_at, notes, created_at, updated_at)
            VALUES (?, ?, ?, NULL, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status = excluded.status,
                applied_at = COALESCE(excluded.applied_at, applications.applied_at),
                notes = CASE WHEN excluded.notes = '' THEN applications.notes ELSE excluded.notes END,
                updated_at = excluded.updated_at
            """,
            (job_id, status, applied_at, notes, timestamp, timestamp),
        )

def list_jobs() -> list[sqlite3.Row]:
    """List canonical jobs in the stable local ordering used by adapters."""
    return fetch_all(
        """
        SELECT
            jobs.id, jobs.provider, jobs.external_id, jobs.source_id, jobs.title, jobs.company, jobs.source_url, jobs.apply_url,
            jobs.location, jobs.remote, jobs.posted_at, jobs.discovered_at, jobs.fit_score, jobs.description, jobs.raw_text,
            jobs.status AS review_status,
            job_classifications.primary_role_family AS role_type,
            job_classifications.primary_role_family AS primary_role_family, job_classifications.secondary_role_families_json, job_classifications.seniority AS canonical_seniority,
            job_classifications.seniority AS seniority_level, job_analysis.risk_score, job_analysis.quality_score,
            job_analysis.recommendation, job_analysis.skip_reason,
            applications.status, applications.followup_at
        FROM jobs
        LEFT JOIN job_analysis ON job_analysis.job_id = jobs.id
        LEFT JOIN job_classifications ON job_classifications.job_id = jobs.id
        LEFT JOIN applications ON applications.job_id = jobs.id
        ORDER BY jobs.id ASC
        """
    )

def insert_feedback(job_id: int, action: str, reason_codes: str | None = None, note: str | None = None) -> None:
    """Append one supported user feedback action for a canonical job."""
    timestamp = now_iso()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO feedback (job_id, action, reason_codes, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (job_id, action, reason_codes, note, timestamp),
        )

def list_feedback_with_analysis() -> list[sqlite3.Row]:
    """Return feedback joined to current analysis for learning calculations."""
    return fetch_all(
        """
        SELECT
            f.id, f.job_id, f.action, f.reason_codes, f.note, f.created_at,
            ja.role_type, ja.matched_keywords_json
        FROM feedback f
        LEFT JOIN job_analysis ja ON f.job_id = ja.job_id
        ORDER BY f.created_at ASC
        """
    )

def shortlist_jobs(min_fit: int, max_risk: int, limit: int) -> list[sqlite3.Row]:
    """Return the legacy cached-score shortlist in its established order."""
    return fetch_all(
        """
        SELECT
            jobs.id, jobs.title, jobs.company,
            COALESCE(jobs.fit_score, job_analysis.fit_score, 0) AS fit_score,
            job_analysis.role_type, job_analysis.seniority_level,
            job_analysis.risk_score, job_analysis.quality_score,
            job_analysis.recommendation, job_analysis.skip_reason,
            applications.status,
            (COALESCE(jobs.fit_score, job_analysis.fit_score, 0) + COALESCE(job_analysis.quality_score, 0) - COALESCE(job_analysis.risk_score, 0)) AS combined_score
        FROM jobs
        LEFT JOIN job_analysis ON job_analysis.job_id = jobs.id
        LEFT JOIN applications ON applications.job_id = jobs.id
        WHERE COALESCE(jobs.fit_score, job_analysis.fit_score, 0) >= ?
          AND COALESCE(job_analysis.risk_score, 0) <= ?
        ORDER BY combined_score DESC, jobs.id ASC
        LIMIT ?
        """,
        (min_fit, max_risk, limit),
    )

def due_followups(limit: int = 20, as_of: str | None = None) -> list[sqlite3.Row]:
    """Return applied jobs due for follow-up at the supplied ISO timestamp."""
    cutoff = as_of or now_iso()
    return fetch_all(
        """
        SELECT
            jobs.id, jobs.title, jobs.company, jobs.source_url,
            applications.status, applications.followup_at, applications.notes,
            job_analysis.role_type, job_analysis.seniority_level, job_analysis.fit_score, job_analysis.risk_score, job_analysis.quality_score,
            job_analysis.recommendation, job_analysis.skip_reason
        FROM applications
        JOIN jobs ON jobs.id = applications.job_id
        LEFT JOIN job_analysis ON job_analysis.job_id = jobs.id
        WHERE applications.status = 'applied'
          AND applications.followup_at IS NOT NULL
          AND applications.followup_at <= ?
        ORDER BY applications.followup_at ASC, jobs.id ASC
        LIMIT ?
        """,
        (cutoff, limit),
    )

def export_applications_csv(path: Path) -> Path:
    """Write the existing application-history columns to ``path`` as CSV."""
    rows = fetch_all(
        """
        SELECT
            jobs.id, jobs.title, jobs.company, jobs.location, jobs.source_url,
            job_analysis.role_type, job_analysis.seniority_level, job_analysis.fit_score, job_analysis.risk_score, job_analysis.quality_score,
            job_analysis.recommendation, job_analysis.skip_reason,
            applications.status, applications.applied_at, applications.followup_at, applications.notes
        FROM jobs
        LEFT JOIN job_analysis ON job_analysis.job_id = jobs.id
        LEFT JOIN applications ON applications.job_id = jobs.id
        ORDER BY jobs.id ASC
        """
    )
    ensure_dir(path.parent)
    with path.open("w", encoding="utf-8", newline="") as handle:
        fieldnames = [
            "id", "title", "company", "location", "source_url", "role_type", "seniority_level",
            "fit_score", "risk_score", "quality_score", "recommendation", "skip_reason",
            "status", "applied_at", "followup_at", "notes",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row))
    return path
