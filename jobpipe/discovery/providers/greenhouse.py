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


def fetch_greenhouse_jobs(source: JobSource) -> list[DiscoveredJob]:
    """Fetch and normalize the jobs currently returned for a Greenhouse board.

    Source configuration:
        ``board_token`` is preferred, with ``company_slug`` as the account
        identifier fallback; at least one must be truthy. ``company`` labels
        every result and falls back to that identifier. The identifier is
        interpolated into the URL without escaping and must be URL-safe.

    Network and pagination:
        The adapter makes one HTTPS GET to Greenhouse's ``v1`` board endpoint
        with ``content=true`` so job content is requested. It supplies only a
        ``jobpipe/0.1`` User-Agent, uses standard ``urllib`` HTTP/TLS behavior,
        and passes a 15-second timeout to ``urlopen``. There are no retries,
        authentication headers, cursors, page loops, or pagination-link
        handling; the result is limited to the jobs in that single response.

    Returns:
        A list in provider response order. A non-object JSON payload, or an
        object without ``jobs``, produces an empty list. Each posting maps as
        follows:

        * ``provider`` is ``"greenhouse"`` and ``external_id`` is the
          stringified Greenhouse ``id`` (or an empty string).
        * ``title`` comes from ``title``; ``absolute_url`` supplies both
          ``apply_url`` and ``source_url``.
        * ``location`` is ``location.name`` for an object, or the stringified
          scalar location. ``description`` is cleaned ``content``.
        * ``remote`` is a case-insensitive substring heuristic over location
          and description for ``remote``, ``work from home``, or ``anywhere``.
        * ``posted_at`` is the stringified ``updated_at`` value, not a creation
          timestamp. It is not parsed or unit/timezone converted.

        Missing or falsy mapped values become empty strings. Row objects are
        expected to support mapping access; malformed rows are not repaired.

    Raises:
        ValueError: If neither board identifier is configured.
        RuntimeError: If the request raises ``URLError`` or ``TimeoutError``,
            or JSON decoding raises ``ValueError``. The board identifier and
            original exception details are included and the cause is chained.
            Exceptions raised later during row normalization are not wrapped.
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
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
    company = source.company or board_token
    discovered: list[DiscoveredJob] = []
    # 3. Normalize in place in response order, without filtering or deduplication.
    for item in jobs:
        location = _location_name(item.get("location"))
        description = _clean_text(item.get("content") or "")
        discovered.append(
            DiscoveredJob(
                provider="greenhouse",
                external_id=str(item.get("id") or ""),
                company=company,
                title=str(item.get("title") or ""),
                location=location,
                remote=_is_remote(location, description),
                apply_url=str(item.get("absolute_url") or ""),
                description=description,
                posted_at=str(item.get("updated_at") or ""),
                source_url=str(item.get("absolute_url") or ""),
            )
        )
    return discovered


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
