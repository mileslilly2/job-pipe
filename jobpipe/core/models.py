"""Core data structures shared by Job-Pipe subsystems.

These workspace and job records remain independent of adapters and persistence
implementations so domains can exchange the same typed data.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


ApplicationStatus = Literal[
    "saved",
    "analyzed",
    "ready_to_apply",
    "applied",
    "rejected",
    "interview",
    "offer",
    "ignored",
    "archived",
]

RecommendationType = Literal["apply", "maybe", "skip"]
SeniorityLevel = Literal[
    "entry_level",
    "junior",
    "mid",
    "apprenticeship",
    "contractor",
    "senior",
    "manager",
    "director",
    "unknown",
]


class ProjectItem(BaseModel):
    """One résumé project with source bullets and supported presentation angles."""

    name: str
    type: str
    technologies: list[str] = Field(default_factory=list)
    description: str
    bullets: list[str] = Field(default_factory=list)
    support_angles: list[str] = Field(default_factory=list)
    technical_angles: list[str] = Field(default_factory=list)
    proof_points: list[str] = Field(default_factory=list)


class ExperienceItem(BaseModel):
    """Employment entry used by legacy profile and preparation paths."""

    title: str
    organization: str
    dates: str
    bullets: list[str] = Field(default_factory=list)


class EducationItem(BaseModel):
    """Education entry used in an application-preparation profile projection."""

    school: str
    degree: str
    dates: str


class CandidateProfile(BaseModel):
    """Legacy tailoring input assembled from workspace profile materials."""

    profile: dict[str, Any]
    skills: dict[str, list[str]]
    projects: list[ProjectItem] = Field(default_factory=list)
    experience: list[ExperienceItem] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    constraints: dict[str, list[str]] = Field(default_factory=dict)
    eligibility: dict[str, Any] = Field(default_factory=dict)


class RolePack(BaseModel):
    """Configured role-specific vocabulary and résumé preparation guidance."""

    role_name: str
    description: str
    positive_keywords: list[str] = Field(default_factory=list)
    strong_keywords: list[str] = Field(default_factory=list)
    negative_keywords: list[str] = Field(default_factory=list)
    seniority_exclusion_keywords: list[str] = Field(default_factory=list)
    required_skill_groups: dict[str, list[str]] = Field(default_factory=dict)
    nice_to_have_skill_groups: dict[str, list[str]] = Field(default_factory=dict)
    resume_angles: list[str] = Field(default_factory=list)
    common_tools: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    search_terms: list[str] = Field(default_factory=list)
    bullet_templates: list[str] = Field(default_factory=list)
    answer_angles: dict[str, list[str]] = Field(default_factory=dict)


class SearchProfile(BaseModel):
    """Named deterministic fit and discovery preferences for one workspace."""

    name: str
    active_goal: str | None = None
    preferred: list[str] = Field(default_factory=list)
    acceptable: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)
    target_role_families: list[str] = Field(default_factory=list)
    excluded_role_families: list[str] = Field(default_factory=list)
    positive_keywords: list[str] = Field(default_factory=list)
    negative_keywords: list[str] = Field(default_factory=list)
    preferred_locations: list[str] = Field(default_factory=list)
    allowed_locations: list[str] = Field(default_factory=list)
    excluded_locations: list[str] = Field(default_factory=list)
    preferred_work_styles: list[str] = Field(default_factory=list)
    preferred_role_levels: list[str] = Field(default_factory=list)
    excluded_levels: list[str] = Field(default_factory=list)


class JobFacts(BaseModel):
    """Extracted requirements and classification signals from one posting."""

    role_family: str = "unknown"
    skills_required: list[str] = Field(default_factory=list)
    skills_preferred: list[str] = Field(default_factory=list)
    experience_min_years: int | None = None
    seniority: str = "unknown"
    remote: bool = False


class ProfileFacts(BaseModel):
    """Role, location, work-style, and experience signals for fit scoring."""

    preferred_role_families: list[str] = Field(default_factory=list)
    acceptable_role_families: list[str] = Field(default_factory=list)
    avoid_role_families: list[str] = Field(default_factory=list)
    skills_preferred: list[str] = Field(default_factory=list)
    skills_avoided: list[str] = Field(default_factory=list)
    preferred_locations: list[str] = Field(default_factory=list)
    allowed_locations: list[str] = Field(default_factory=list)
    excluded_locations: list[str] = Field(default_factory=list)
    preferred_work_styles: list[str] = Field(default_factory=list)
    preferred_role_levels: list[str] = Field(default_factory=list)
    excluded_levels: list[str] = Field(default_factory=list)
    experience_max_years: int | None = None


class FactReport(BaseModel):
    """Matched and mismatched job/profile signals with a bounded score change."""

    job: JobFacts
    profile: ProfileFacts | None = None
    matched: list[str] = Field(default_factory=list)
    missing_mismatched: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    score_adjustment: int = 0

    @property
    def notes(self) -> list[str]:
        """Return the established presentation ordering for report notes."""
        return self.matched + self.missing_mismatched + self.concerns


class ParsedJob(BaseModel):
    """Normalized text fields parsed from a local or discovered job posting."""

    source_url: str | None = None
    apply_url: str | None = None
    expires_at: str | None = None
    posted_at: str | None = None
    title: str = ""
    company: str = ""
    location: str = ""
    remote_type: str = ""
    employment_type: str = ""
    salary_text: str = ""
    description: str = ""
    raw_text: str = ""


class JobSource(BaseModel):
    """Configured Greenhouse or Lever board and its existing source filters."""

    provider: str
    company: str = ""
    company_slug: str = ""
    board_token: str | None = None
    account: str | None = None
    target_role_families: list[str] = Field(default_factory=list)
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    enabled: bool = True


class DiscoveredJob(BaseModel):
    """Provider-normalized evidence before persistence.

    Missing workplace, compensation, lifecycle claims and timestamps remain
    unknown. Posting and update dates represent different provider fields.
    """

    provider: str
    external_id: str
    company: str
    title: str
    location: str = ""
    remote: bool | None = None
    apply_url: str = ""
    description: str = ""
    posted_at: str | None = None
    source_url: str | None = None
    remote_type: str = ""
    employment_type: str = ""
    salary_text: str | None = None
    source_updated_at: str | None = None
    expires_at: str | None = None
    availability: str | None = None


class JobAnalysis(BaseModel):
    """Saved deterministic assessment summary used by existing interfaces."""

    role_type: str
    seniority_level: str
    fit_score: int
    risk_score: int
    quality_score: int
    recommendation: str = "maybe"
    skip_reason: str | None = None
    matched_keywords: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    eligibility_flags: list[str] = Field(default_factory=list)
    notes: str = ""


class TailoredBullet(BaseModel):
    """Résumé bullet plus the role angle and source evidence supporting it."""

    text: str
    angle: str
    provenance: str
    support_note: str


class TailorResult(BaseModel):
    """Curated résumé and cover-note content prepared from existing profile data."""

    resume_summary: str
    selected_skills: list[str]
    tailored_bullets: list[TailoredBullet]
    short_answers: dict[str, str]
    cover_note: str
    resume_angle: str


class PacketContext(BaseModel):
    """Operator-facing explanation and concerns for a generated job packet."""

    recommendation: str
    reason: str | None = None
    explanation: str
    concerns: list[str] = Field(default_factory=list)


class FeedbackEvent(BaseModel):
    """One supported local feedback action used by deterministic learning."""

    job_id: int
    action: str
    reason_codes: list[str] = Field(default_factory=list)
    note: str | None = None
    created_at: str | None = None
