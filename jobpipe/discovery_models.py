"""Typed, bounded MCP contracts for discovery and the employment inbox."""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from .agent_models import Input, Pagination
from .classification import CANONICAL_ROLE_FAMILIES


class DiscoverySearch(Pagination):
    offset: int = Field(default=0, ge=0, le=10000)
    query: str | None = Field(default=None, max_length=1000)
    company: str | None = Field(default=None, max_length=500)
    role_family: Literal[*CANONICAL_ROLE_FAMILIES] | None = None
    source: str | None = Field(default=None, max_length=500)
    remote: bool | None = None
    location: str | None = Field(default=None, max_length=500)
    employment_type: str | None = Field(default=None, max_length=200)
    discovery_status: Literal["discovered", "unverified", "open", "closed", "stale", "unavailable"] | None = None
    filter_outcome: Literal["accepted", "rejected"] | None = None
    date_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    sort_by: Literal["relevance", "recent", "fit"] = "relevance"
    include_eligibility: bool = False


class DiscoveryInput(Input):
    discovery_id: int = Field(gt=0)


class VerificationInput(DiscoveryInput):
    dry_run: bool = False


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    discovery_id: int
    status: str = "unverified"
    candidate_sources: list[dict[str, Any]] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)


class VerificationEvaluation(BaseModel):
    model_config = ConfigDict(extra="allow")
    discovery_id: int
    verification_status: str
    ready_for_human_review: bool = False
    next_action: str


class VerifiedSearch(Input):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10000)
    eligibility_status: Literal["all", "eligible", "ineligible", "needs_review"] = "all"


class VerifiedSearchResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    items: list[VerificationEvaluation]
    total: int
    limit: int
    offset: int
    next_offset: int | None
    diagnostics: dict[str, int]


class EvidenceInput(DiscoveryInput, Pagination):
    pass


class SyncInput(Input):
    days: int = Field(default=30, ge=1, le=90)
    dry_run: bool = False
    max_messages: int = Field(default=200, ge=1, le=1000)


class EventInput(Pagination):
    event_type: Literal["application_confirmation", "assessment_invitation", "interview_invitation", "rejection", "offer", "followup_request"] | None = None
    review_status: Literal["pending", "reviewed", "dismissed"] | None = None
    job_id: int | None = Field(default=None, gt=0)
    date_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class DiscoveryJob(BaseModel):
    model_config = ConfigDict(extra="allow")
    discovery_id: int
    canonical_job_id: int | None
    title: str | None = None
    company: str | None = None
    location: str | None = None
    remote: bool | None = None
    remote_type: str | None = None
    employment_type: str | None = None
    salary_text: str | None = None
    description: str | None = None
    source_url: str | None = None
    apply_url: str | None = None
    posted_at: str | None = None
    first_discovered: str
    first_observed: str
    last_observed: str
    verification_status: str
    verified_last_observed: str | None = None
    discovery_status: str
    role_family: str
    secondary_role_families: list[str]
    seniority: str
    classification_provenance: str
    filter_outcome: str | None
    filter_reasons: list[str]
    lead_type: str | None = None
    recruiter_contact: str | None = None
    message_classification: str | None = None
    message_received_at: str | None = None
    fit_score: int | None = None
    eligibility: dict[str, Any] | None = None
    sources: list[str]
    field_provenance: dict[str, str]
    missing_fields: list[str] = Field(default_factory=list)


class Observation(BaseModel):
    observation_id: int
    source_type: str
    source_id: str
    document_id: str
    source_url: str | None
    observed_at: str
    last_seen_at: str
    facts: dict[str, Any]
    authoritative: bool
    filter_outcome: str | None
    reasons: list[str]


class EvidencePage(BaseModel):
    items: list[Observation]
    total: int
    limit: int
    offset: int
    next_offset: int | None
    possible_duplicates: list[dict[str, Any]]
    possible_duplicates_truncated: bool
    conflicts: list[dict[str, Any]]
    conflicts_truncated: bool
    link_reports: list[dict[str, Any]] = Field(default_factory=list)


class InboxEvent(BaseModel):
    id: int
    message_id: str
    event_type: str
    candidate_job_id: int | None
    confidence: str
    received_at: str | None
    review_status: str
    evidence: list[str]


class SyncResult(BaseModel):
    dry_run: bool
    status: Literal["complete", "partial"]
    counts: dict[str, int]
    total_counts: dict[str, int]
    coverage_gap: bool


class InboxStatus(BaseModel):
    connected: bool
    last_success: str | None
    cursor_status: str
    status: str
    counts: dict[str, int]
    error: str | None


class PromotionResult(BaseModel):
    discovery_id: int
    job_id: int
    created: bool
