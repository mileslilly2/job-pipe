"""Greenhouse public Jobs API retrieval and posting normalization.

This module converts one board response into ``DiscoveredJob`` records without
persisting, deduplicating, or reordering them. It is a synchronous, read-only
adapter; HTML cleanup and remote detection are intentionally local heuristics.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from urllib.error import URLError
from urllib.request import Request, urlopen

from jobpipe.core.models import DiscoveredJob, JobSource
from jobpipe.discovery.providers.normalization import field_text, normalize_rows, utc_date


def fetch_greenhouse_jobs(source: JobSource) -> list[DiscoveredJob]:
    """Fetch a board's public postings and retain its raw row count.

    One 15-second GET requests content, with no pagination. Bad envelopes
    fail the source, while malformed rows leave valid neighbors retrievable.
    Greenhouse's update timestamp remains distinct from publication date.
    """
    # 1. Resolve the board identifier once, preferring the explicit token.
    board_token = source.board_token or source.company_slug
    if not board_token:
        raise ValueError("Greenhouse sources require board_token or company_slug")
    url = f"https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true"
    try:
        # 2. Fetch the single response; no cursor or page state is maintained.
        payload = _fetch_json(url)
    except (URLError, ValueError, TimeoutError) as exc:
        raise RuntimeError(f"Failed to fetch Greenhouse board {board_token}: {type(exc).__name__}: {exc}") from exc
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    company = source.company or board_token
    return normalize_rows(jobs, lambda row: _normalize_posting(row, company))


def _normalize_posting(item: dict, company: str) -> DiscoveredJob:
    """Map explicit Greenhouse facts and retain HTML description sections."""
    location = _location_name(item.get("location"))
    description = _clean_text(field_text(item.get("content")))
    return DiscoveredJob(
        provider="greenhouse", external_id=str(item.get("id") or ""), company=company,
        title=field_text(item.get("title")), location=location,
        remote=(False if re.search(r"\b(?:hybrid|on[ -]?site)\b", location, re.I)
                else True if _is_remote(location, "") else None),
        apply_url=field_text(item.get("absolute_url")), description=description,
        source_url=field_text(item.get("absolute_url")),
        posted_at=utc_date(item.get("first_published")), source_updated_at=utc_date(item.get("updated_at")),
        expires_at=utc_date(item.get("expires_at")),
        availability="closed" if item.get("closed") is True or item.get("active") is False else None,
        salary_text=field_text(item.get("salary")) or _pay_ranges(item.get("pay_input_ranges")),
    )


def _pay_ranges(ranges: object) -> str | None:
    """Retain exposed Greenhouse compensation without guessing currency or term."""
    if not isinstance(ranges, list):
        return None
    values = [
        " ".join(str(row[key]) for key in ("currency_type", "min_cents", "max_cents") if row.get(key) is not None)
        for row in ranges if isinstance(row, dict) and any(row.get(key) is not None for key in ("min_cents", "max_cents"))
    ]
    return "; ".join(f"{value} (minor units)" for value in values) or None


def _fetch_json(url: str) -> dict:
    """GET a URL and decode its response body as UTF-8 JSON.

    The 15-second value is the per-call ``urlopen`` timeout, not a separate
    whole-operation deadline. Transport and decode exceptions propagate to the
    public fetcher, which supplies board context; this helper does not retry.
    """
    request = Request(url, headers={"User-Agent": "jobpipe/0.1"})
    with urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def _location_name(value) -> str:
    """Return an object's ``name`` or stringify a scalar location value."""
    if isinstance(value, dict):
        return str(value.get("name") or "")
    return str(value or "")


def _clean_text(value: str) -> str:
    """Convert Greenhouse HTML content to compact, readable plain text.

    HTML entities are decoded before markup removal. Script/style bodies are
    discarded, block and line-break tags become newlines, other tags become
    spaces, and whitespace is collapsed per nonblank line.
    """
    # 1. Decode entities first so escaped markup and text are handled uniformly.
    text = html.unescape(value)
    # 2. Remove non-content elements, including their bodies, before tag stripping.
    text = re.sub(r"<script.*?</script>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.I | re.S)
    # 3. Preserve structural boundaries that would otherwise run text together.
    text = re.sub(r"</?(?:p|div|li|h[1-6]|ul|ol)\b[^>]*>|<br\s*/?>", "\n", text, flags=re.I)
    # 4. Strip remaining inline markup and compact each surviving nonblank line.
    text = re.sub(r"<[^>]+>", " ", text)
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def _is_remote(location: str, description: str) -> bool:
    """Return whether normalized text contains one of the remote-work markers."""
    text = f"{location} {description}".lower()
    return any(term in text for term in ["remote", "work from home", "anywhere"])
