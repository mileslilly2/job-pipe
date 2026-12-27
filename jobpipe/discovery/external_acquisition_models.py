"""Strict request models for read-only acquisition staging MCP tools."""
from pydantic import BaseModel, ConfigDict, Field


class AcquisitionRequest(BaseModel):
    """Bounded base for acquisition staging inspection requests."""
    model_config = ConfigDict(extra="forbid", strict=True)


class CrawlRequest(AcquisitionRequest):
    """Select one producer crawl by opaque identity."""
    crawl_id: str = Field(min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")


class DocumentRequest(CrawlRequest):
    """Select one attempt by the producer's stable attempt ID."""
    attempt_id: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class DocumentPageRequest(CrawlRequest):
    """Bound document listing size and offset."""
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class ProvenanceRequest(DocumentPageRequest):
    """Bound seed and link provenance retrieval for one crawl."""


class AcquisitionHistoryRequest(AcquisitionRequest):
    """Bound import-history pagination."""
    limit: int = Field(default=50, ge=1, le=100)


class AcquisitionImportRequest(AcquisitionRequest):
    """Select a bundle directory within the fixed local MCP inbox."""
    bundle_name: str = Field(min_length=1, max_length=128, pattern="^[A-Za-z0-9._-]+$")


class AcquisitionEmptyRequest(AcquisitionRequest):
    """Request an unfiltered staging summary."""
    pass


class AcquisitionOutput(BaseModel):
    """Open structured result envelope for heterogeneous acquisition reports."""
    model_config = ConfigDict(extra="allow")


class AcquisitionCursorRequest(AcquisitionRequest):
    """Optionally select one crawl's independent stream cursors."""
    crawl_id: str | None = Field(default=None, min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")


class StructuredAssessmentRequest(AcquisitionRequest):
    """Select one public discovery for provisional applicant assessment."""
    discovery_id: int = Field(ge=1)


class StructuredInspectionRequest(AcquisitionRequest):
    """Bound and optionally select structured producer record inspection."""
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    crawl_id: str | None = Field(default=None, min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")
    record_id: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class IntelligenceImportRequest(AcquisitionRequest):
    """Select one sidecar using a basename, never an arbitrary filesystem path.

    ``bundle_name`` is restricted to 1–128 ASCII filename characters; the
    service resolves it under the fixed local intelligence inbox.
    """
    bundle_name: str = Field(min_length=1, max_length=128, pattern="^[A-Za-z0-9._-]+$")


class IntelligenceInspectionRequest(AcquisitionRequest):
    """Bound and optionally filter immutable intelligence history.

    ``limit`` is measured in observation rows (1–500); ``offset`` is a
    nonnegative row count. Producer IDs have fixed lowercase hexadecimal sizes.
    """
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)
    crawl_id: str | None = Field(default=None, min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")
    record_id: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class OpportunityReviewRequest(AcquisitionRequest):
    """Bound a read-only independent employment opportunity review page.

    Pagination values count records; the request has no write or network fields.
    """
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)


class IntelligenceRecordRequest(AcquisitionRequest):
    """Identify one immutable record by 32- and 64-character producer IDs."""
    crawl_id: str = Field(min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")
    record_id: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


class DestinationReviewRequest(IntelligenceRecordRequest):
    """Record one human decision against an exact observation candidate.

    ``candidate_index`` is zero-based. Evidence is 1–1000 characters. The
    review operation records a local decision and never contacts the route.
    """
    observation_id: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    candidate_index: int = Field(ge=0, le=63)
    status: str = Field(pattern="^(verified_application_route|requires_authentication|requires_human_review|invalid|unavailable)$")
    evidence: str = Field(min_length=1, max_length=1000)
