"""Lever public postings retrieval, endpoint fallback, and normalization.

The adapter synchronously reads public postings and builds ``DiscoveredJob``
records in response order. It accepts both common Lever response envelopes and
normalizes HTML descriptions, locations, remote indicators, and timestamps; it
does not persist results, deduplicate them, or submit applications.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from urllib.error import URLError
from urllib.request import Request, urlopen

from jobpipe.core.models import DiscoveredJob, JobSource
from jobpipe.discovery.providers.normalization import field_text, normalize_rows, utc_date


def fetch_lever_jobs(source: JobSource) -> list[DiscoveredJob]:
    """Fetch a Lever board and normalize valid records in response order.

    The first decoded response must provide a list or a data array. Each
    endpoint attempt uses a 15-second timeout. Malformed rows are counted
    without aborting normalization of neighboring records.
    """
    # 1. Resolve the account once and let the transport select a working variant.
    account = source.account or source.company_slug
    if not account:
        raise ValueError("Lever sources require account or company_slug")
    payload = _fetch_with_fallback(account)
    # 2. Accept either Lever envelope; do not synthesize or follow page state.
    rows = payload.get("data") if isinstance(payload, dict) else payload
    return normalize_rows(rows, lambda row: _normalize_posting(row, source.company or account))


def _normalize_posting(item: dict, company: str) -> DiscoveredJob:
    """Map Lever posting details, converting creation milliseconds into UTC."""
    categories = item.get("categories") or {}
    urls = item.get("urls") or {}
    description = _build_description(item.get("content") or item)
    location = field_text(categories.get("location")) or _first_value(categories.get("allLocations"))
    workplace = field_text(item.get("workplaceType"))
    if workplace.lower() in {"onsite", "on-site", "hybrid"}:
        remote = False
    else:
        remote = True if _is_remote(workplace, location, "") else None
    salary = field_text(item.get("salaryDescriptionPlain")) or _strip_html(field_text(item.get("salaryDescription")))
    if not salary and isinstance(item.get("salaryRange"), dict):
        bounds = item["salaryRange"]
        salary = " ".join(str(bounds[key]) for key in ("currency", "min", "max", "interval") if bounds.get(key) is not None)
    apply_url = field_text(item.get("applyUrl") or urls.get("apply"))
    try:
        published = _millis_to_iso(item.get("createdAt")) or None
    except (ValueError, TypeError, OSError, OverflowError):
        published = None
    return DiscoveredJob(
        provider="lever", external_id=str(item.get("id") or ""), company=company,
        title=field_text(item.get("text")), location=location, remote=remote,
        apply_url=apply_url, description=description,
        posted_at=published,
        source_url=field_text(item.get("hostedUrl") or urls.get("show") or urls.get("list")) or apply_url,
        remote_type=workplace, employment_type=field_text(categories.get("commitment")),
        salary_text=salary or None, expires_at=utc_date(item.get("expiresAt")),
        availability="closed" if str(item.get("state") or "").lower() in {"closed", "archived"} else None,
    )


def _fetch_with_fallback(account: str) -> dict:
    """Return the first successfully decoded Lever endpoint response.

    Endpoint variants are tried sequentially in a fixed order. ``URLError``
    (including HTTP errors), ``ValueError`` from JSON decoding, and
    ``TimeoutError`` select the next variant; other exceptions stop the loop.
    There is no delay or retry of the same URL. If all four fail, a contextual
    ``RuntimeError`` is raised from the last caught exception.
    """
    # 1. Prefer explicit JSON mode, but retain content-only v0/v1 compatibility.
    urls = [
        f"https://api.lever.co/v0/postings/{account}?mode=json&include=content",
        f"https://api.lever.co/v1/postings/{account}?mode=json&include=content",
        f"https://api.lever.co/v0/postings/{account}?include=content",
        f"https://api.lever.co/v1/postings/{account}?include=content",
    ]
    last_error: Exception | None = None
    for url in urls:
        try:
            # 2. Return immediately on decoded success, even if it has no rows.
            return _fetch_json(url)
        except (URLError, ValueError, TimeoutError) as exc:
            # 3. Remember only the latest compatibility failure for final context.
            last_error = exc
    raise RuntimeError(f"Failed to fetch Lever account {account}: {type(last_error).__name__}: {last_error}") from last_error


def _fetch_json(url: str) -> dict:
    """GET a URL and decode its UTF-8 JSON body without retrying.

    The 15-second timeout applies independently to this ``urlopen`` call.
    Transport and decode errors propagate so the fallback loop can decide
    whether another endpoint variant should be attempted.
    """
    request = Request(url, headers={"User-Agent": "jobpipe/0.1"})
    with urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def _build_description(content: dict) -> str:
    """Assemble Lever's structured content into a newline-separated description.

    Plain-text fields take precedence over their HTML counterparts. List
    sections retain provider order. This cleanup strips tags and whitespace but
    does not HTML-unescape entities.
    """
    parts: list[str] = []
    # 1. Start with the main description, preferring Lever's plain-text variant.
    description = _strip_html(str(content.get("descriptionPlain") or content.get("description") or "")).strip()
    if description:
        parts.append(description)
    # 2. Preserve each list section's heading/body order as separate text parts.
    for item in content.get("lists") or []:
        heading = str(item.get("text") or "").strip()
        body = _strip_html(str(item.get("content") or ""))
        if heading:
            parts.append(heading)
        if body:
            parts.append(body)
    # 3. Append the first available additional/closing variant as the final part.
    closing = _strip_html(str(content.get("additionalPlain") or content.get("additional") or content.get("closing") or "")).strip()
    if closing:
        parts.append(closing)
    # 4. Use single newlines between nonempty parts without adding blank separators.
    return "\n".join(part for part in parts if part)


def _strip_html(value: str) -> str:
    """Strip Lever HTML while retaining block boundaries and compacting lines."""
    # 1. Turn block and break tags into line boundaries before removing markup.
    text = re.sub(r"</?(?:p|div|li|h[1-6]|ul|ol)\b[^>]*>|<br\s*/?>", "\n", value, flags=re.I)
    # 2. Remove remaining tags, collapse whitespace, and discard blank lines.
    text = re.sub(r"<[^>]+>", " ", text)
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def _first_value(value) -> str:
    """Return the first list entry, or stringify a scalar, with empty fallback."""
    if isinstance(value, list):
        return str(value[0] or "") if value else ""
    return str(value or "")


def _millis_to_iso(value) -> str:
    """Convert Unix epoch milliseconds to whole-second UTC ISO-8601 text.

    ``int`` accepts integer-like values and numeric strings. Falsy input returns
    an empty string; invalid or out-of-range truthy input is allowed to raise.
    """
    if not value:
        return ""
    dt = datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    return dt.isoformat(timespec="seconds")


def _is_remote(workplace_type: str, location: str, description: str) -> bool:
    """Return whether combined posting text contains a remote-work marker."""
    text = f"{workplace_type} {location} {description}".lower()
    return any(term in text for term in ["remote", "work from home", "anywhere"])
