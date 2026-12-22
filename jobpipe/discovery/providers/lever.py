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


def fetch_lever_jobs(source: JobSource) -> list[DiscoveredJob]:
    """Fetch and normalize public postings for a Lever account.

    Source configuration:
        ``account`` is preferred, with ``company_slug`` as the identifier
        fallback; at least one must be truthy. ``company`` labels all results
        and falls back to that identifier. The identifier is interpolated into
        endpoint URLs without escaping and therefore must be URL-safe.

    Network and pagination:
        ``_fetch_with_fallback`` tries the v0 and v1 public HTTPS endpoints,
        first with ``mode=json&include=content`` and then with only
        ``include=content``. Requests use a ``jobpipe/0.1`` User-Agent and
        standard ``urllib`` HTTP/TLS behavior. Each attempt has its own
        15-second ``urlopen`` timeout; there is no global deadline, backoff, or
        authentication header. No cursor, offset, page parameter, or next-link
        handling is implemented, so only rows in the first successful response
        are returned. A successfully decoded empty response ends fallback.

    Returns:
        A list in provider response order. Rows may be a top-level JSON list or
        the ``data`` list of a JSON object; other top-level types produce an
        empty list. Normalization uses these contracts:

        * ``provider`` is ``"lever"``; ``external_id`` is stringified ``id``;
          ``title`` is ``text``.
        * ``location`` prefers ``categories.location``, then the first
          ``categories.allLocations`` value. ``workplaceType`` is retained in
          ``remote_type`` and ``categories.commitment`` becomes
          ``employment_type``.
        * ``remote`` is a case-insensitive substring heuristic over workplace
          type, location, and description for ``remote``, ``work from home``,
          or ``anywhere``.
        * ``apply_url`` prefers top-level ``applyUrl`` over ``urls.apply``.
          ``source_url`` prefers ``hostedUrl``, then ``urls.show``,
          ``urls.list``, and finally the same apply-URL fallbacks.
        * ``description`` combines nested ``content`` (or the posting itself
          when content is falsy): main description, ordered list sections, and
          closing/additional text. HTML tags and excess whitespace are removed.
        * ``posted_at`` converts numeric ``createdAt`` Unix **milliseconds** to
          a UTC ISO-8601 string with whole-second precision and a ``+00:00``
          offset. A falsy/missing value becomes an empty string; no other date
          field is consulted. Identifiers and other fields have no unit
          conversion beyond stringification.

        Missing or falsy mapped values generally become empty strings. Rows,
        categories, URLs, and content are expected to have the provider's
        mapping/list shapes; malformed structures are not repaired.

    Raises:
        ValueError: If neither account identifier is configured.
        RuntimeError: If every endpoint variant raises ``URLError``,
            ``TimeoutError``, or JSON-decoding ``ValueError``. The final error
            is included and chained. Normalization errors, including invalid
            nonzero ``createdAt`` values, occur after retrieval and propagate
            without being converted to this ``RuntimeError``.
    """
    # 1. Resolve the account once and let the transport select a working variant.
    account = source.account or source.company_slug
    if not account:
        raise ValueError("Lever sources require account or company_slug")
    payload = _fetch_with_fallback(account)
    # 2. Accept either Lever envelope; do not synthesize or follow page state.
    rows = payload.get("data", []) if isinstance(payload, dict) else payload if isinstance(payload, list) else []
    company = source.company or account
    discovered: list[DiscoveredJob] = []
    # 3. Normalize each row in response order without filtering or deduplication.
    for item in rows:
        categories = item.get("categories") or {}
        urls = item.get("urls") or {}
        content = item.get("content") or item
        description = _build_description(content)
        location = str(categories.get("location") or _first_value(categories.get("allLocations")) or "")
        workplace_type = str(item.get("workplaceType") or "")
        remote = _is_remote(workplace_type, location, description)
        posted_at = _millis_to_iso(item.get("createdAt"))
        discovered.append(
            DiscoveredJob(
                provider="lever",
                external_id=str(item.get("id") or ""),
                company=company,
                title=str(item.get("text") or ""),
                location=location,
                remote=remote,
                apply_url=str(item.get("applyUrl") or urls.get("apply") or ""),
                description=description,
                posted_at=posted_at,
                source_url=str(item.get("hostedUrl") or urls.get("show") or urls.get("list") or item.get("applyUrl") or urls.get("apply") or ""),
                remote_type=workplace_type,
                employment_type=str(categories.get("commitment") or ""),
            )
        )
    return discovered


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
