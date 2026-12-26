"""Typed Pydantic contracts for discovery and the employment inbox.

These models describe search inputs, verification results, evidence pages,
inbox synchronization, and promotion results. They perform no I/O and encode
no workflow or persistence behavior. Validation is limited to declared field
types, ``Literal`` choices, and ``Field`` constraints; missing or invalid
values raise ``pydantic.ValidationError`` during model construction.

In the model docstrings, "required" means a value must be supplied even when
its type allows ``None``. Fields with defaults may be omitted. For fields
declared in this module, only those described as nullable accept ``None``.
Models configured with ``extra="allow"`` accept undeclared fields; other direct
``BaseModel`` subclasses use Pydantic's default of ignoring them, while
subclasses of ``Input`` or ``Pagination`` retain their base configuration.
Date and timestamp strings are not parsed or normalized unless a docstring
explicitly says otherwise.
"""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from jobpipe.core.contracts import Input, Pagination
from jobpipe.assessment.classification import CANONICAL_ROLE_FAMILIES


class DiscoverySearch(Pagination):
    """Filters and pagination for a discovery search.

    Pagination fields are inherited from ``Pagination``; ``offset`` is
    overridden here. Every field declared by this class has a default. Text
    limits are measured in characters, and the free-text filters accept empty
    strings. Non-null dates must have the shape ``YYYY-MM-DD``, but calendar validity
    and ``date_from <= date_to`` are not validated.

    Attributes:
        offset: Zero-based result offset; defaults to 0.
        query: Nullable search text, at most 1000 characters; defaults to None.
        company: Nullable company filter, at most 500 characters; defaults to None.
        role_family: Nullable canonical role-family literal; defaults to None.
        source: Nullable source filter, at most 500 characters; defaults to None.
        remote: Nullable tri-state remote filter; defaults to None.
        location: Nullable location filter, at most 500 characters; defaults to None.
        employment_type: Nullable employment-type filter, at most 200
            characters; defaults to None.
        discovery_status: Nullable filter restricted to ``discovered``,
            ``unverified``, ``open``, ``closed``, ``stale``, or ``unavailable``.
        filter_outcome: Nullable filter restricted to ``accepted`` or ``rejected``.
        date_from: Nullable start-date filter in ``YYYY-MM-DD`` form.
        date_to: Nullable end-date filter in ``YYYY-MM-DD`` form.
        sort_by: ``relevance`` (the default), ``recent``, or ``fit``.
        include_eligibility: Whether to assess the authorized result page.
        title: Case-insensitive substring of the normalized posting title.
        skill: Literal FTS phrase over titles and descriptions.
        posted_since: Inclusive UTC publication date; unknown dates fail it.
        application_status: Tracker status or ``untracked``.
        min_fit: Inclusive threshold on the current canonical 0–100 fit score.
        shortlist: Rank open or reviewable opportunities with an application
            URL or a separate posting review URL, excluding already actioned jobs.
        remote_country: Two-letter code explicitly supported by remote location metadata.
    """

    offset: int = Field(default=0, ge=0)
    query: str | None = Field(default=None, max_length=1000)
    company: str | None = Field(default=None, max_length=500)
    role_family: Literal[*CANONICAL_ROLE_FAMILIES] | None = None
    source: str | None = Field(default=None, max_length=500)
    remote: bool | None = None
    location: str | None = Field(default=None, max_length=500)
    employment_type: str | None = Field(default=None, max_length=200)
    discovery_status: Literal["discovered", "unverified", "open", "closed", "stale", "unavailable", "expired"] | None = None
    filter_outcome: Literal["accepted", "rejected"] | None = None
    date_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    sort_by: Literal["relevance", "recent", "fit"] = "relevance"
    include_eligibility: bool = False
    title: str | None = Field(default=None, max_length=500)
    skill: str | None = Field(default=None, max_length=500)
    posted_since: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    application_status: str | None = Field(default=None, max_length=100)
    min_fit: int | None = Field(default=None, ge=0, le=100)
    shortlist: bool = False
    remote_country: str | None = Field(default=None, pattern=r"^[a-zA-Z]{2}$")


class DiscoveryInput(Input):
    """Input identifying one discovery record.

    ``Input`` fields are inherited unchanged. ``discovery_id`` is required and
    must be an integer greater than zero; omitted, zero, and negative values
    fail validation.
    """

    discovery_id: int = Field(gt=0)


class VerificationInput(DiscoveryInput):
    """Input for verification of the inherited positive ``discovery_id``.

    ``dry_run`` defaults to False and records whether a caller requests a dry
    run. This declarative model does not execute or suppress verification.
    """

    dry_run: bool = False


class VerificationResult(BaseModel):
    """Raw outcome and diagnostics for one verification operation.

    Undeclared fields are allowed. List defaults are created independently for
    each instance. No consistency between status, sources, and attempts is
    validated.

    Attributes:
        discovery_id: Required integer identifier; unlike ``DiscoveryInput``,
            no positive-value constraint is declared.
        status: Unconstrained status string; defaults to ``unverified``.
        candidate_sources: List of arbitrary source-detail mappings; defaults
            to a new empty list.
        attempts: List of arbitrary attempt-detail mappings; defaults to a new
            empty list.
    """

    model_config = ConfigDict(extra="allow")
    discovery_id: int
    status: str = "unverified"
    candidate_sources: list[dict[str, Any]] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)


class VerificationEvaluation(BaseModel):
    """Review decision derived from verification evidence.

    Undeclared fields are allowed. The model does not constrain status or
    action vocabularies and does not check their consistency with the review
    flag.

    Attributes:
        discovery_id: Required integer identifier with no range constraint.
        verification_status: Required status string.
        ready_for_human_review: Review-readiness flag; defaults to False.
        next_action: Required action string.
    """

    model_config = ConfigDict(extra="allow")
    discovery_id: int
    verification_status: str
    ready_for_human_review: bool = False
    next_action: str


class VerifiedSearch(Input):
    """Pagination and eligibility filters for verified discovery results.

    ``Input`` fields are inherited unchanged. Every field declared here has a
    default.

    Attributes:
        limit: Maximum number of items per page, from 1 through 100; defaults
            to 20.
        offset: Zero-based result offset, from 0 through 10000; defaults to 0.
        eligibility_status: ``all`` (the default), ``eligible``, ``ineligible``,
            or ``needs_review``.
    """

    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10000)
    eligibility_status: Literal["all", "eligible", "ineligible", "needs_review"] = "all"


class VerifiedSearchResult(BaseModel):
    """One page of verification evaluations and its paging diagnostics.

    All fields are required; ``next_offset`` is required but nullable.
    Undeclared fields are allowed. Counts and offsets have no declared range
    constraints, and the model does not check them against ``items`` or one
    another.

    Attributes:
        items: Evaluations in this page; the list may be empty.
        total: Total-result count reported by the producer.
        limit: Requested or effective page size, in items.
        offset: Zero-based offset of this page.
        next_offset: Nullable zero-based continuation offset.
        diagnostics: Integer counts keyed by diagnostic name.
    """

    model_config = ConfigDict(extra="allow")
    items: list[VerificationEvaluation]
    total: int
    limit: int
    offset: int
    next_offset: int | None
    diagnostics: dict[str, int]


class EvidenceInput(DiscoveryInput, Pagination):
    """Input for one discovery record's evidence page.

    This class adds no fields or validation. It combines ``Input`` fields, a
    required ``discovery_id`` greater than zero, and ``Pagination`` fields
    through inheritance.
    """

    pass


class SyncInput(Input):
    """Bounds for an employment-inbox synchronization request.

    ``Input`` fields are inherited unchanged. Every field declared here has a
    default. The flags and limits describe a request; the model performs no
    synchronization itself.

    Attributes:
        days: Lookback window in days, from 1 through 90; defaults to 30.
        dry_run: Whether the caller requests a dry run; defaults to False.
        max_messages: Maximum message count, from 1 through 1000; defaults to
            200.
    """

    days: int = Field(default=30, ge=1, le=90)
    dry_run: bool = False
    max_messages: int = Field(default=200, ge=1, le=1000)


class EventInput(Pagination):
    """Filters and pagination for employment-inbox events.

    Pagination fields are inherited from ``Pagination``. Every field declared
    here is nullable and defaults to None; a non-null ``job_id`` must be greater
    than zero. Non-null dates must match ``YYYY-MM-DD``, but calendar validity
    and date ordering are not checked.

    Attributes:
        event_type: Nullable event filter restricted to
            ``application_confirmation``, ``assessment_invitation``,
            ``interview_invitation``, ``rejection``, ``offer``, or
            ``followup_request``.
        review_status: Nullable filter restricted to ``pending``, ``reviewed``,
            or ``dismissed``.
        job_id: Nullable positive integer job identifier.
        date_from: Nullable start-date filter in ``YYYY-MM-DD`` form.
        date_to: Nullable end-date filter in ``YYYY-MM-DD`` form.
    """

    event_type: Literal["application_confirmation", "assessment_invitation", "interview_invitation", "rejection", "offer", "followup_request"] | None = None
    review_status: Literal["pending", "reviewed", "dismissed"] | None = None
    job_id: int | None = Field(default=None, gt=0)
    date_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class DiscoveryJob(BaseModel):
    """A discovered job lead with classification and provenance details.

    Undeclared fields are allowed. Every field without a default is required;
    notably, ``canonical_job_id`` and ``filter_outcome`` are required but
    nullable. Fields defaulting to None are nullable, and ``missing_fields``
    defaults to a new empty list for each instance. Required lists and mappings
    may be empty but are not nullable.

    Identifiers and ``fit_score`` have no range constraints. Strings have no
    length limits, URLs are not URL-validated, and timestamps have no required
    format. The model does not validate chronology, provenance keys, salary
    units, or consistency among classification, filtering, and eligibility
    fields.

    Attributes:
        discovery_id: Required integer discovery-record identifier.
        canonical_job_id: Required, nullable integer canonical-job identifier.
        title: Nullable job title; defaults to None.
        company: Nullable company name; defaults to None.
        location: Nullable location text; defaults to None.
        remote: Nullable tri-state remote flag; defaults to None.
        remote_type: Nullable remote-work classification; defaults to None.
        employment_type: Nullable employment-type text; defaults to None.
        salary_text: Nullable, unnormalized salary text with no fixed currency
            or period units; defaults to None.
        description: Nullable job description; defaults to None.
        source_url: Nullable source URL string; defaults to None.
        apply_url: Nullable application URL string; defaults to None.
        posted_at: Nullable posting timestamp string; defaults to None.
        first_discovered: Required first-discovery timestamp string.
        first_observed: Required first-observation timestamp string.
        last_observed: Required last-observation timestamp string.
        verification_status: Required, unconstrained status string.
        verified_last_observed: Nullable verified-observation timestamp string;
            defaults to None.
        discovery_status: Required, unconstrained discovery-status string.
        role_family: Required primary role-family string.
        secondary_role_families: Required list of secondary role-family
            strings; it may be empty.
        seniority: Required seniority string.
        classification_provenance: Required classification-provenance string.
        filter_outcome: Required, nullable filter-outcome string.
        filter_reasons: Required list of filter-reason strings; it may be empty.
        lead_type: Nullable lead-type string; defaults to None.
        recruiter_contact: Nullable recruiter-contact text; defaults to None.
        message_classification: Nullable message-classification string;
            defaults to None.
        message_received_at: Nullable message-receipt timestamp string;
            defaults to None.
        fit_score: Nullable integer fit score with no defined range or units;
            defaults to None.
        application_status: Current tracker status, or None for an untracked discovery.
        application_url: Application URL, or a legacy source fallback where permitted.
        review_url: Individual posting page for review, not a verified application URL.
        application_url_unknown: Whether the structured producer URL is unknown.
        application_destination_unknown: Whether no observed destination is available.
        application_destination_status: Observed, inferred, or missing destination status.
        observed_application_destination: Unverified source-supported URL or email evidence.
        application_method: Manual, potential supervised Greenhouse, or unknown.
        job_id: Primary canonical job ID, if linked.
        requires_availability_check: Whether current evidence falls short of observed open.
        eligibility: Nullable mapping of arbitrary eligibility details;
            defaults to None.
        sources: Required list of source strings; it may be empty.
        field_provenance: Required mapping from field names to provenance
            strings; it may be empty.
        missing_fields: List of reported missing field names; defaults to a new
            empty list.
    """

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
    application_status: str | None = None
    application_url: str | None = None
    review_url: str | None = None
    application_url_unknown: bool | None = None
    application_destination_unknown: bool | None = None
    application_destination_status: Literal["observed_unverified", "inferred_unverified", "missing"] | None = None
    observed_application_destination: dict[str, Any] | None = None
    application_method: Literal["manual", "supervised_greenhouse", "unknown"] = "unknown"
    job_id: int | None = None
    requires_availability_check: bool = True
    eligibility: dict[str, Any] | None = None
    sources: list[str]
    field_provenance: dict[str, str]
    missing_fields: list[str] = Field(default_factory=list)


class Observation(BaseModel):
    """One source observation contributing evidence for a discovery record.

    All fields are required. ``source_url`` and ``filter_outcome`` are nullable
    but must still be supplied. Lists and mappings may be empty. Identifier
    ranges, timestamp syntax and chronology, source vocabularies, and agreement
    between filtering fields are not validated.

    Attributes:
        observation_id: Required integer observation identifier.
        source_type: Required source-type string.
        source_id: Required source-specific identifier string.
        document_id: Required source-document identifier string.
        source_url: Required, nullable source URL string; it is not URL-validated.
        observed_at: Required observation timestamp string.
        last_seen_at: Required last-seen timestamp string.
        facts: Required mapping of arbitrary observed facts.
        authoritative: Required flag indicating whether the observation is
            authoritative.
        filter_outcome: Required, nullable filter-outcome string.
        reasons: Required list of reason strings; it may be empty.
    """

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
    """A page of observations plus duplicate, conflict, and link diagnostics.

    All fields except ``link_reports`` are required. ``next_offset`` is required
    but nullable; ``link_reports`` defaults to a new empty list for each
    instance. Lists may be empty. Counts and offsets have no range constraints,
    and pagination arithmetic and truncation flags are not cross-validated.

    Attributes:
        items: Observations in this page.
        total: Total observation count.
        limit: Page size in observations.
        offset: Zero-based offset of this page.
        next_offset: Nullable zero-based continuation offset.
        possible_duplicates: Arbitrary mappings describing possible duplicates.
        possible_duplicates_truncated: Whether the possible-duplicates list was
            truncated by the producer.
        conflicts: Arbitrary mappings describing evidence conflicts.
        conflicts_truncated: Whether the conflicts list was truncated by the
            producer.
        link_reports: Arbitrary mappings describing link reports; defaults to a
            new empty list.
    """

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
    """A classified employment-inbox message event.

    All fields are required. ``candidate_job_id`` and ``received_at`` are
    nullable but must be supplied. The evidence list may be empty. Unlike
    ``EventInput``, this output model places no literal restrictions on event
    type or review status. It also does not constrain identifiers, confidence
    vocabulary, or timestamp syntax.

    Attributes:
        id: Required integer event identifier.
        message_id: Required inbox-message identifier string.
        event_type: Required event-type string.
        candidate_job_id: Required, nullable integer candidate-job identifier.
        confidence: Required confidence-label string.
        received_at: Required, nullable receipt timestamp string.
        review_status: Required review-status string.
        evidence: Required list of evidence strings; it may be empty.
    """

    id: int
    message_id: str
    event_type: str
    candidate_job_id: int | None
    confidence: str
    received_at: str | None
    review_status: str
    evidence: list[str]


class SyncResult(BaseModel):
    """Summary of an employment-inbox synchronization attempt.

    All fields are required and non-nullable. Counts are integers keyed by
    producer-defined category; neither keys nor nonnegative values are
    enforced. The model does not check consistency among status, counts, and
    the coverage-gap flag.

    Attributes:
        dry_run: Whether the summarized attempt was a dry run.
        status: Either ``complete`` or ``partial``; other values fail validation.
        counts: Counts for this synchronization attempt.
        total_counts: Cumulative counts reported by the producer.
        coverage_gap: Whether the producer reports a coverage gap.
    """

    dry_run: bool
    status: Literal["complete", "partial"]
    counts: dict[str, int]
    total_counts: dict[str, int]
    coverage_gap: bool


class InboxStatus(BaseModel):
    """Current connection, cursor, and count status for the employment inbox.

    All fields are required. ``last_success`` and ``error`` are nullable but
    must be supplied. Timestamp syntax, status vocabularies, count keys and
    ranges, and consistency between connection and error fields are not
    validated.

    Attributes:
        connected: Required connection flag.
        last_success: Required, nullable last-success timestamp string.
        cursor_status: Required cursor-status string.
        status: Required overall-status string.
        counts: Required integer counts keyed by producer-defined category.
        error: Required, nullable error text.
    """

    connected: bool
    last_success: str | None
    cursor_status: str
    status: str
    counts: dict[str, int]
    error: str | None


class PromotionResult(BaseModel):
    """Result of promoting a discovery record to a canonical job.

    All fields are required and non-nullable. Both identifiers are integers
    with no positive-value or range constraint.

    Attributes:
        discovery_id: Source discovery-record identifier.
        job_id: Resulting canonical-job identifier.
        created: Producer-reported flag indicating whether promotion created
            the job.
    """

    discovery_id: int
    job_id: int
    created: bool
