"""Shared local application operations. No terminal, HTTP, or MCP dependencies."""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, timezone
import json
import sqlite3
from typing import Any

import jobpipe.core.persistence as db
from jobpipe.core.errors import ServiceError
from jobpipe.assessment.context import get_job_eligibility, job_score, require_job, scoring_job, selected_profile
from jobpipe.assessment.search import (
    ACTIVE_BUCKETS, decorate_jobs, filter_jobs, is_followup_due, get_fit_breakdown, get_job,
    job_summary, matches_status, package_paths, page, search_jobs,
)
from jobpipe.assessment.status import display_status, job_bucket
from jobpipe.preparation.package import application_package_paths, build_application_package, existing_package
from jobpipe.configuration.catalog import load_search_profile, load_search_profiles, source_identity_label
from jobpipe.assessment.facts import build_fact_report
from jobpipe.assessment.job_requirements import extract_job_requirements
from jobpipe.assessment.knowledge import available_goals, require_goal
from jobpipe.assessment.learning import load_learned_weights, sync_weights
from jobpipe.assessment.score import score_job_fit_breakdown, score_job_fit_v1
from jobpipe.core.models import SearchProfile
from jobpipe.analytics.source_metrics import build_source_metrics, catalog_sources, completed_runs, rate, run_stats
from jobpipe.core.utils import data_dir, db_path, load_json, now_iso, package_dir
from jobpipe.discovery.service import ingest_sources, trial_source, get_discovery_status
from jobpipe.applicant.profile import get_applicant_profile, propose_applicant_facts
from jobpipe.preparation.readiness import get_applicant_readiness, get_application_readiness, get_readiness_questions, get_application_answer


def validate_database() -> None:
    """Inspect the complete v0.6.3 schema without initializing or migrating it.

    Acquisition, structured employment, and intelligence tables are part of the
    required schema. Missing tables fail closed so adapters direct the operator
    to the explicit local `jobpipe init` migration path.
    """
    if not db_path().is_file():
        raise ServiceError("missing_database", "No workspace database. Run `jobpipe init` from the selected workspace first.")
    try:
        with closing(sqlite3.connect(":memory:")) as expected, closing(db.connect(mode="ro")) as actual:
            # 1. Build the required schema in memory; never repair the selected workspace.
            expected.executescript(db.SCHEMA + db.EXTERNAL_ACQUISITION_SCHEMA + db.STRUCTURED_EMPLOYMENT_SCHEMA + db.INTELLIGENCE_SCHEMA + db.OPPORTUNITY_ACTION_SCHEMA)
            tables = [row[0] for row in expected.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'")]
            # 2. Compare required columns read-only and fail with the explicit init path.
            for table in tables:
                # Table names come only from the application's constant schema.
                required = {row[1] for row in expected.execute(f'PRAGMA table_info("{table}")')}
                present = {row[1] for row in actual.execute(f'PRAGMA table_info("{table}")')}
                if not required <= present:
                    raise ServiceError("invalid_database", "Database schema is incomplete or outdated. Run `jobpipe init` in this workspace to initialize/migrate it.")
    except sqlite3.Error as exc:
        raise ServiceError("invalid_database", "Cannot read the workspace SQLite database; verify its format and permissions.") from exc


def list_applications(status: str | None = None, company: str | None = None,
                      date_from: date | None = None, date_to: date | None = None,
                      due_followup: bool | None = None, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    rows = db.fetch_all("""SELECT applications.*, jobs.title, jobs.company FROM applications
                         JOIN jobs ON jobs.id = applications.job_id ORDER BY applications.created_at DESC, jobs.id ASC""")
    result = []
    for row in rows:
        item = dict(row)
        if status and item["status"] != status:
            continue
        if company and company.casefold() not in str(item["company"] or "").casefold():
            continue
        if due_followup is not None and is_followup_due(item) is not due_followup:
            continue
        created = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
        created = created.replace(tzinfo=created.tzinfo or timezone.utc).astimezone(timezone.utc).date()
        if (date_from and created < date_from) or (date_to and created > date_to):
            continue
        result.append(item)
    return page(result, limit, offset)


def get_followups(due_only: bool = False, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    rows = db.fetch_all("""SELECT applications.*, jobs.title, jobs.company FROM applications
                          JOIN jobs ON jobs.id = applications.job_id
                          WHERE applications.status = 'applied' AND applications.followup_at IS NOT NULL
                          ORDER BY applications.followup_at ASC, jobs.id ASC""")
    items = [{**dict(r), "due": is_followup_due(dict(r))} for r in rows]
    return page([i for i in items if not due_only or i["due"]], limit, offset)


def get_active_goal() -> dict[str, Any]:
    loaded = load_search_profiles()
    profile = selected_profile()
    return {"profile": profile.name, "active_goal": profile.active_goal, "configuration_origin": loaded.origin,
            "available_goals": [asdict(g) for g in available_goals()]}


def get_source_yield(source_id: str | None = None, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    sources = catalog_sources(data_dir() / "job_sources.yaml", package_dir() / "data" / "job_sources.yaml")
    report = build_source_metrics(sources)
    runs = completed_runs(report)
    latest = runs[0] if runs else None
    stats = run_stats(report, latest["id"]) if latest else {}
    labels = sorted(set(report.corpus) | set(stats) | {source_identity_label(s) for s in sources})
    items = []
    for label in labels:
        if source_id is not None and label != source_id:
            continue
        stat = stats.get(label)
        measured = stat is not None and stat["fetch_status"] == "success"
        counts = report.corpus.get(label, {})
        items.append({"source_id": label, "ingest_measurement": {
            "run_id": latest["id"] if latest else None,
            "measured_at": latest["completed_at"] if stat and latest else None,
            "fetch_status": stat["fetch_status"] if stat else "unmeasured", "error": stat["error"] if stat else None,
            **{key: stat[key] if measured else None for key in ("fetched", "passed", "rejected")},
            "inserted": stat["inserted"] if measured else None, "updated": stat["updated"] if measured else None,
            "indexed": stat.get("indexed") if measured else None,
            "yield_rate": rate(stat["passed"], stat["fetched"]) if measured else None},
            "current_corpus": {key: counts.get(key, 0) for key in ("total", "active", "saved", "packaged", "applied")}})
    return {**page(items, limit, offset), "latest_completed_run": {k: latest[k] for k in ("id", "started_at", "completed_at", "profile", "goal", "status")} if latest else None, "inferred_jobs": report.inferred_jobs,
            "unattributed_active": report.unattributed_active}


def save_job(job_id: int, reason: str | None = None, note: str | None = None, *, sync_learning: bool = False) -> dict[str, Any]:
    """Save review state once, retaining the independent application lifecycle."""
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise ServiceError("unknown_job", f"Job {job_id} not found.")
        changed = row["status"] != "saved"
        if changed:
            conn.execute("UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?", ("saved", now_iso(), job_id))
            conn.execute("INSERT INTO feedback (job_id, action, reason_codes, note, created_at) VALUES (?, ?, ?, ?, ?)",
                         (job_id, "saved", reason, note, now_iso()))
    if changed and sync_learning:
        sync_weights()
    result = get_job(job_id)
    return {key: result[key] for key in ("job_id", "status", "review_status", "application_status", "workflow_bucket")} | {"changed": changed}


def prepare_application(job_id: int, reason: str | None = None, note: str | None = None, *, sync_learning: bool = False, require_eligible: bool = False, mode: str = "ready_for_submission") -> dict[str, Any]:
    """Reuse complete bundles and record one preparation event; never submit."""
    from jobpipe.applicant.profile import get_applicant_profile, state, verified_values
    from jobpipe.applicant.models import SECTIONS
    from jobpipe.preparation.readiness import artifact_hashes, context_fingerprint, get_application_readiness
    if mode not in {"ready_for_submission", "draft_preparation"}:
        raise ValueError("Unknown preparation mode")
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        job = require_job(job_id)
        if job["status"] not in {"saved", "packaged"}:
            raise ServiceError("invalid_state_transition", "Run save before package.")
        assessment = get_job_eligibility(job_id)["eligibility"]
        if require_eligible and (assessment["status"] == "ineligible" or (assessment["status"] != "eligible" and mode != "draft_preparation")):
            raise ServiceError("eligibility_unresolved", f"Preparation requires confirmed eligibility ({assessment['status']}). Use get_job_eligibility and resolve its evidence gaps first.")
        if not require_eligible and assessment["status"] != "eligible":
            mode = "draft_preparation"
        try:
            reused = existing_package(job) is not None
            paths = build_application_package(job_id, preparation_mode=mode)
        except (ValueError, OSError) as exc:
            raise ServiceError("application_preparation_failure", str(exc)) from exc
        recorded = conn.execute("SELECT 1 FROM feedback WHERE job_id = ? AND action = 'packaged'", (job_id,)).fetchone()
        if recorded is None:
            conn.execute("INSERT INTO feedback (job_id, action, reason_codes, note, created_at) VALUES (?, ?, ?, ?, ?)",
                         (job_id, "packaged", reason, note, now_iso()))
        if not reused and state(conn)["active"]:
            snapshot = get_applicant_profile(list(SECTIONS))
            conn.execute("INSERT OR REPLACE INTO application_package_provenance VALUES (?,?,?,?,?,?,?)",
                         (job_id, snapshot["revision"], context_fingerprint(scoring_job(job)), mode,
                          json.dumps({k: v["revision_id"] for k, v in verified_values(snapshot).items()}, sort_keys=True),
                          json.dumps(artifact_hashes(job), sort_keys=True), now_iso()))
    if recorded is None and sync_learning:
        sync_weights()
    result = get_job(job_id)
    concerns = list(extract_job_requirements(job).concerns)
    if not require_eligible:
        try:
            manual_assessment = get_job_eligibility(job_id)["eligibility"]
            concerns.extend([f"Application eligibility: {manual_assessment['status']}.", *manual_assessment["concerns"]])
        except ValueError:
            concerns.append("Application eligibility could not be assessed; inspect applicant configuration.")
    if reused:
        concerns.append("Existing materials reused unchanged; they may reflect an older profile or job description.")
        from jobpipe.preparation.readiness import package_record
        previous = package_record(job_id)
        if previous:
            mode = previous["mode"]
    return {key: result[key] for key in ("job_id", "status", "review_status", "application_status", "workflow_bucket")} | {
        "package_directory": str(paths.directory), "resume_path": str(paths.resume_tailored_md),
        "cover_note_path": str(paths.cover_note_md), "fit_analysis_path": str(paths.fit_md),
        "application_instruction_path": str(paths.apply_md), "validation_concerns": concerns, "reused": reused,
        "mode": mode, "readiness": get_application_readiness(job_id)}


def search_eligible_jobs(query: str | None = None, role_family: str | None = None,
                         remote_preference: str | None = None, minimum_fit_score: int = 0,
                         eligibility_status: str = "eligible", limit: int = 20,
                         offset: int = 0) -> dict[str, Any]:
    from jobpipe.assessment.eligibility import assess_eligibility, load_applicant
    applicant, raw = load_applicant()
    profile = selected_profile()
    jobs = filter_jobs(decorate_jobs(db.list_jobs(), profile), query=query,
                       min_score=minimum_fit_score, active_only=True)
    items = []
    for job in jobs:
        if role_family and job.get("primary_role_family") != role_family:
            continue
        assessment = assess_eligibility(job, applicant, profile, raw)
        if eligibility_status != "all" and assessment.status != eligibility_status:
            continue
        if remote_preference == "remote_us":
            if not assessment.location_scope.startswith("remote_") or (assessment.location_scope != "remote_anywhere" and "US" not in assessment.hiring_countries):
                continue
        if remote_preference == "remote" and not assessment.location_scope.startswith("remote_"):
            continue
        items.append({**job_summary(job), "eligibility": assessment.model_dump()})
    # decorate/filter already implement the canonical score/time/ID ordering.
    order = {"eligible": 0, "needs_review": 1, "ineligible": 2}
    items.sort(key=lambda item: order[item["eligibility"]["status"]])
    return {**page(items, limit, offset), "goal": profile.active_goal}


followup_due = is_followup_due
