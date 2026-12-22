"""Shared job and profile context for deterministic assessment operations.

These helpers hydrate persisted canonical classification and resolve the
active local search profile. They depend on configuration and persistence,
allowing assessment, preparation, discovery, and workflow services to share
the same inputs without importing the adapter-facing service facade.
"""
from __future__ import annotations

from typing import Any

from jobpipe.assessment.eligibility import assess_eligibility, load_applicant
from jobpipe.assessment.knowledge import require_goal
from jobpipe.assessment.learning import load_learned_weights
from jobpipe.configuration.catalog import load_search_profile
from jobpipe.core.errors import ServiceError
from jobpipe.core.models import SearchProfile
from jobpipe.core.persistence.jobs import get_classification, get_job
from jobpipe.core.utils import load_json


def require_job(job_id: int) -> dict[str, Any]:
    """Return a canonical job or raise the stable unknown-job error."""
    row = get_job(job_id)
    if row is None:
        raise ServiceError("unknown_job", f"Job {job_id} not found. Use search_jobs to find an existing ID.")
    return dict(row)


def scoring_job(job: Any) -> dict[str, Any]:
    """Hydrate persisted classification fields for deterministic scoring."""
    # 1. Copy the row so persisted data is never mutated during assessment.
    result = dict(job)
    # 2. Overlay the authoritative classification record when one is available.
    classification = get_classification(int(result["id"]))
    if classification is not None:
        result.update(primary_role_family=classification["primary_role_family"],
                      secondary_role_families=load_json(classification["secondary_role_families_json"]),
                      canonical_seniority=classification["seniority"])
    return result


def selected_profile(goal: str | None = None) -> SearchProfile:
    """Load the active profile, optionally selecting a configured goal."""
    profile = load_search_profile()
    if goal is not None:
        try:
            definition = require_goal(goal)
        except ValueError as exc:
            raise ServiceError("invalid_arguments", str(exc)) from exc
        profile = profile.model_copy(update={"active_goal": definition.name})
    return profile


def job_score(job: Any, profile: SearchProfile | None = None) -> tuple[int, list[str]]:
    """Score one canonical or in-memory job using the shared scorer."""
    from jobpipe.assessment.score import score_job_fit_v1
    return score_job_fit_v1(scoring_job(job),
                            learned_weights=load_learned_weights(),
                            profile=profile or selected_profile())


def get_job_eligibility(job_id: int, applicant_profile: str | None = None) -> dict[str, Any]:
    """Assess verified applicant facts against one persisted job."""
    applicant, raw = load_applicant(applicant_profile)
    job = scoring_job(require_job(job_id))
    return {"job_id": job_id, "technical_fit_score": job_score(job)[0],
            "applicant_profile": applicant_profile or "candidate",
            "eligibility": assess_eligibility(job, applicant, selected_profile(), raw).model_dump()}
