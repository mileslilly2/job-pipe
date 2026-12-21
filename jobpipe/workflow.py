"""Map jobs to the current dashboard's workflow buckets.

This small facade delegates display-status interpretation to
``analytics._display_status`` and applies the bucket grouping locally, without
scoring or changing job state.
"""
from __future__ import annotations

from typing import Any

from .analytics import _display_status


def job_bucket(job: dict[str, Any]) -> str:
    """Return the dashboard workflow bucket for a job mapping.

    Args:
        job: Job dictionary supplying the fields consumed by
            ``_display_status`` and the optional ``has_package`` marker.

    Returns:
        A bucket string selected in this order: ``skipped``, ``rejected``,
        ``interview``, ``offer``, and ``applied`` pass through unchanged;
        ``analyzed`` and ``ready_to_apply`` become ``assessment``; a truthy
        ``has_package`` then produces ``packaged``; and ``saved``, ``new``,
        ``archived``, and ``ignored`` pass through unchanged. Any other
        nonempty display status passes through, while an empty status becomes
        ``new``.

    Display-status derivation is delegated to ``analytics._display_status``;
    only the subsequent bucket mapping is performed here. The job dictionary
    is read but not modified.
    """
    display_status = _display_status(job)
    if display_status in {"skipped", "rejected", "interview", "offer", "applied"}:
        return display_status
    if display_status in {"analyzed", "ready_to_apply"}:
        return "assessment"
    if job.get("has_package"):
        return "packaged"
    if display_status in {"saved", "new", "archived", "ignored"}:
        return display_status
    return display_status or "new"
