"""Shared measurements and validation at public board response boundaries."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from jobpipe.core.models import DiscoveredJob


class PostingBatch(list[DiscoveredJob]):
    """Normalized postings in provider order and the size of the raw response."""

    def __init__(self, fetched_count: int) -> None:
        """Initialize an empty normalized batch with a known fetched denominator."""
        super().__init__()
        self.fetched_count = fetched_count


def normalize_rows(rows: Any, normalize: Callable[[dict[str, Any]], DiscoveredJob]) -> PostingBatch:
    """Keep valid neighbors of malformed rows without treating a bad envelope as empty."""
    if not isinstance(rows, list):
        raise ValueError("Provider response has no postings array")
    batch = PostingBatch(len(rows))
    for row in rows:
        if not isinstance(row, dict) or type(row.get("id")) not in (str, int):
            continue
        try:
            job = normalize(row)
        except (AttributeError, TypeError, ValueError, OverflowError, OSError):
            continue
        if job.external_id.strip() and job.title.strip() and job.company.strip():
            batch.append(job)
    return batch


def utc_date(value: Any) -> str | None:
    """Return an explicit source date in UTC, or unknown for malformed metadata."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        if len(value) == 10:
            return datetime.fromisoformat(value).date().isoformat()
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def field_text(value: Any) -> str:
    """Accept explicit text fields and ignore unrecognized structured metadata."""
    return value.strip() if isinstance(value, str) else ""
