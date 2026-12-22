"""Shared read-only job queries and presentation for local adapters.

The module preserves the CLI, web, and MCP search ordering and filtering rules.
It reads canonical persistence and delegates scoring to the common assessment
functions; it performs no writes or network calls.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from jobpipe.assessment.context import require_job, scoring_job, selected_profile
from jobpipe.assessment.facts import build_fact_report
from jobpipe.assessment.job_requirements import extract_job_requirements
from jobpipe.assessment.learning import load_learned_weights
from jobpipe.assessment.score import score_job_fit_breakdown, score_job_fit_v1
from jobpipe.assessment.status import display_status, job_bucket
from jobpipe.core.errors import ServiceError
from jobpipe.core.models import SearchProfile
from jobpipe.core.persistence.jobs import fetch_all, get_application, get_classification, list_jobs
from jobpipe.core.utils import load_json
from jobpipe.preparation.package import application_package_paths

ACTIVE_BUCKETS = {"new", "saved", "packaged", "assessment", "applied", "interview", "offer"}


def job_score(job: Any, profile: SearchProfile | None = None) -> tuple[int, list[str]]:
    """Score a job with the canonical deterministic fit formula."""
    from jobpipe.assessment.context import job_score as score_context_job
    return score_context_job(job, profile)


def package_paths(job: dict[str, Any]) -> dict[str, str]:
    """Return paths for existing regular application artifacts."""
    from dataclasses import asdict
    paths = application_package_paths(job)
    return {key: str(value) for key, value in asdict(paths).items() if value.exists() and not value.is_symlink()}


def decorate_jobs(rows: Any, profile: SearchProfile | None = None) -> list[dict[str, Any]]:
    """Add score, status, package, and bucket fields to persisted job rows."""
    profile = profile or selected_profile()
    weights = load_learned_weights()
    jobs = []
    for row in rows:
        job = scoring_job(row)
        job["score"], job["score_notes"] = score_job_fit_v1(job, learned_weights=weights, profile=profile)
        job["display_status"] = display_status(job)
        paths = application_package_paths(job)
        job["has_package"] = any(p.is_file() for p in (paths.job_md, paths.fit_md, paths.resume_tailored_md, paths.cover_note_md, paths.apply_md))
        job["bucket"] = job_bucket(job)
        jobs.append(job)
    return jobs


def is_followup_due(job: dict[str, Any]) -> bool:
    """Return whether an applied job's persisted follow-up time has passed."""
    if job.get("status") != "applied" or not job.get("followup_at"):
        return False
    try:
        timestamp = datetime.fromisoformat(str(job["followup_at"]).replace("Z", "+00:00"))
        return timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc) <= datetime.now(timezone.utc)
    except ValueError:
        return False


def matches_status(job: dict[str, Any], status: str) -> bool:
    """Apply the established status alias and workflow-bucket matching rules."""
    if status in {"analyzed", "ready_to_apply", "archived", "ignored"}:
        return display_status(job) == status
    return job_bucket(job) == status


def filter_jobs(jobs: list[dict[str, Any]], *, status: str | None = None, provider: str | None = None,
                company: str | None = None, min_score: int = 0, remote_only: bool = False,
                query: str | None = None, packaged: bool | None = None,
                followup_due: bool | None = None, active_only: bool = True) -> list[dict[str, Any]]:
    """Filter decorated jobs and preserve score, discovery-time, and ID ordering."""
    selected = []
    status = status.strip().lower() if status else None
    for job in jobs:
        if active_only and status not in {"rejected", "skipped", "archived", "ignored"} and job["bucket"] not in ACTIVE_BUCKETS:
            continue
        if status and not matches_status(job, status):
            continue
        if provider and provider.strip().lower() not in str(job.get("provider") or "").lower():
            continue
        if company and company.strip().lower() not in str(job.get("company") or "").lower():
            continue
        if packaged is not None and bool(job.get("has_package")) is not packaged:
            continue
        if followup_due is not None and is_followup_due(job) is not followup_due:
            continue
        if int(job.get("score") or 0) < min_score or (remote_only and not job.get("remote")):
            continue
        if query and query.strip().lower() not in " ".join(str(job.get(k) or "") for k in ("company", "title", "location", "description", "raw_text")).lower():
            continue
        selected.append(job)
    return sorted(selected, key=lambda j: (-int(j["score"]), str(j.get("discovered_at") or ""), int(j["id"])))


def page(items: list[Any], limit: int, offset: int) -> dict[str, Any]:
    """Return a stable page envelope for an already ordered list."""
    end = offset + limit
    return {"items": items[offset:end], "total": len(items), "limit": limit, "offset": offset,
            "next_offset": end if end < len(items) else None}


def job_summary(job: dict[str, Any]) -> dict[str, Any]:
    """Return the shared compact job summary used by API adapters."""
    return {"job_id": job["id"], "title": job.get("title") or "", "company": job.get("company") or "",
            "location": job.get("location") or "", "remote": bool(job.get("remote")),
            "primary_role_family": job.get("primary_role_family"), "seniority": job.get("canonical_seniority"),
            "fit_score": job["score"], "status": job["display_status"], "review_status": job.get("review_status"),
            "application_status": job.get("status"), "workflow_bucket": job["bucket"],
            "source": {"source_id": job.get("source_id"), "provider": job.get("provider") or "manual"},
            "application_url": job.get("apply_url") or job.get("source_url") or ""}


def search_jobs(query: str | None = None, role_family: str | None = None, company: str | None = None,
                remote: bool | None = None, min_fit_score: int = 0, status: str | None = None,
                goal: str | None = None, active_only: bool = True, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Search canonical jobs using the shared filters and deterministic ranking."""
    # 1. Resolve the configured goal once so every row uses the same profile.
    profile = selected_profile(goal)
    # 2. Decorate persisted rows before applying filters that consume fit/status.
    jobs = filter_jobs(decorate_jobs(list_jobs(), profile), status=status, company=company,
                       query=query, min_score=min_fit_score, active_only=active_only)
    # 3. Apply the remaining typed filters, then page the stable ordered results.
    jobs = [j for j in jobs if (remote is None or bool(j.get("remote")) is remote)
            and (role_family is None or j.get("primary_role_family") == role_family)]
    return {**page([job_summary(j) for j in jobs], limit, offset), "goal": profile.active_goal}


def list_review_jobs(limit: int | None = None) -> list[Any]:
    """Rank new review rows by canonical fit, discovery time, and ID."""
    weights = load_learned_weights()
    profile = selected_profile()
    rows = fetch_all("""
        SELECT id, provider, external_id, title, company, location, remote, apply_url,
            posted_at, discovered_at, fit_score, status, description, source_url, raw_text
        FROM jobs WHERE status = 'new'
    """)
    ranked = sorted(rows, key=lambda row: (
        -score_job_fit_v1(dict(row), learned_weights=weights, profile=profile)[0],
        str(row["discovered_at"] or ""), int(row["id"]),
    ))
    return ranked if limit is None else ranked[:limit]


def get_job(job_id: int) -> dict[str, Any]:
    """Return one canonical job with classification, requirements, and package paths."""
    from dataclasses import asdict
    raw = require_job(job_id)
    rows = [row for row in list_jobs() if row["id"] == job_id]
    job = decorate_jobs(rows)[0]
    classification = get_classification(job_id)
    application = get_application(job_id)
    return {**job_summary(job), "canonical": raw,
            "classification": None if classification is None else {
                **{key: classification[key] for key in ("primary_role_family", "seniority", "provenance")},
                **{key: load_json(classification[key + "_json"]) for key in ("secondary_role_families", "role_evidence", "seniority_evidence")}},
            "requirements": asdict(extract_job_requirements(scoring_job(raw))),
            "description": raw.get("description") or raw.get("raw_text") or "",
            "application": dict(application) if application else None, "package_paths": package_paths(raw)}


def get_fit_breakdown(job_id: int, goal: str | None = None) -> dict[str, Any]:
    """Return the full canonical score breakdown and requirement concerns."""
    from dataclasses import asdict
    job = scoring_job(require_job(job_id))
    profile = selected_profile(goal)
    breakdown = score_job_fit_breakdown(job, learned_weights=load_learned_weights(), profile=profile)
    facts = build_fact_report(job, profile)
    contributions = [asdict(item) for item in breakdown.contributions]
    classification = get_classification(job_id)
    return {"job_id": job_id, "goal": profile.active_goal, **asdict(breakdown),
            "seniority": job.get("canonical_seniority"),
            "positive_signals": [item for item in contributions if item["amount"] > 0],
            "negative_signals": [item for item in contributions if item["amount"] < 0],
            "eligibility_concerns": facts.concerns + facts.missing_mismatched,
            "caps": {"location": breakdown.location_cap, "minimum": 0, "maximum": 100},
            "classification": None if classification is None else {
                **{key: classification[key] for key in ("primary_role_family", "seniority", "provenance")},
                **{key: load_json(classification[key + "_json"]) for key in ("secondary_role_families", "role_evidence", "seniority_evidence")}}}
