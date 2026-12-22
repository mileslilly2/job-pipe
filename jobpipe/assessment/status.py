"""Shared interpretation of review, application, and workflow status fields.

Status derivation is read-only. Keeping it beside assessment queries prevents
analytics and workflow presentation from importing each other.
"""
from __future__ import annotations

from typing import Any


def display_status(job: dict[str, Any]) -> str:
    """Resolve application and review status using the established precedence."""
    application_status = str(job.get("status") or "").strip().lower()
    review_status = str(job.get("review_status") or "").strip().lower()
    if application_status in {"applied", "rejected", "interview", "offer", "archived", "ignored"}:
        return application_status
    if application_status in {"analyzed", "ready_to_apply"}:
        return application_status
    return review_status or application_status or "new"


def job_bucket(job: dict[str, Any]) -> str:
    """Return the existing dashboard bucket, including package availability."""
    status = display_status(job)
    if status in {"skipped", "rejected", "interview", "offer", "applied"}:
        return status
    if status in {"analyzed", "ready_to_apply"}:
        return "assessment"
    if job.get("has_package"):
        return "packaged"
    if status in {"saved", "new", "archived", "ignored"}:
        return status
    return status or "new"
