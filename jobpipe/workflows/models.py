"""Public, model-independent contracts for the shortlist-first workflow."""
from __future__ import annotations

from typing import Literal
from pydantic import Field, model_validator
from jobpipe.core.contracts import Input
from jobpipe.core.models import SearchProfile


class Criteria(Input):
    """Bounded request-local search criteria; values never rewrite saved preferences."""
    role_families: list[str] = Field(default_factory=list, max_length=20)
    technologies: list[str] = Field(default_factory=list, max_length=30)
    seniority: list[str] = Field(default_factory=list, max_length=10)
    remote: bool | None = None
    location: str | None = Field(default=None, max_length=200)
    employment_type: str | None = Field(default=None, max_length=100)
    minimum_fit_score: int = Field(default=0, ge=0, le=100)
    max_age_days: int = Field(default=30, ge=1, le=365)


class Limits(Input):
    """Hard upper bounds for discovery, lookup, preparation, and runtime work."""
    discoveries: int = Field(default=100, ge=1, le=1000)
    authoritative_lookups: int = Field(default=30, ge=0, le=1000)
    packages: int = Field(default=5, ge=0, le=20)
    browser_sessions: int = Field(default=5, ge=0, le=20)
    # A single workspace worker serializes browser operations across runs.
    concurrent_browser_sessions: Literal[1] = 1
    stage_seconds: int = Field(default=120, ge=10, le=300)
    active_seconds: int = Field(default=900, ge=10, le=3600)
    retries: Literal[0] = 0


class SearchInput(Input):
    """Validated idempotent search request and its immutable execution limits."""
    request_id: str = Field(min_length=1, max_length=100)
    criteria: Criteria = Field(default_factory=Criteria)
    limits: Limits = Field(default_factory=Limits)
    count: int = Field(default=10, ge=1, le=100)
    source_ids: list[str] | None = Field(default=None, max_length=20)
    refresh_sources: bool = True
    include_inbox: bool = False


class RunInput(Input):
    """Stable identifier contract for an existing workflow run."""
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class SelectionInput(RunInput):
    """Human selection contract; chosen and skipped IDs must be disjoint."""
    selected_ids: list[int] = Field(max_length=100)
    skipped_ids: list[int] = Field(default_factory=list, max_length=100)
    selection_source: str = Field(min_length=1, max_length=200)
    preparation_scope: Literal["prepare_only"] = "prepare_only"

    @model_validator(mode="after")
    def unique(self) -> SelectionInput:
        """Reject duplicate, overlapping, or non-positive discovery identifiers."""
        ids = self.selected_ids + self.skipped_ids
        if any(i <= 0 for i in ids) or len(ids) != len(set(ids)):
            raise ValueError("Selections must contain unique, disjoint positive discovery IDs")
        return self


class SubmitInput(RunInput):
    """Submission request limited to explicitly identified prepared sessions."""
    session_ids: list[str] = Field(min_length=1, max_length=20)


class StatusInput(Input):
    """Optional run filter for status reads; an omitted ID lists recent runs."""
    run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


def search_profile(base: SearchProfile, criteria: Criteria) -> SearchProfile:
    """Request-local overlay; saved user preferences are never rewritten."""
    update = {}
    if criteria.role_families:
        update["target_role_families"] = criteria.role_families
        update["preferred"] = criteria.role_families
    if criteria.technologies:
        update["positive_keywords"] = criteria.technologies
    if criteria.seniority:
        update["preferred_role_levels"] = criteria.seniority
    if criteria.remote is True:
        update["preferred_work_styles"] = ["remote"]
    return base.model_copy(update=update)
