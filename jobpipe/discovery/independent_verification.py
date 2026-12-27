"""Perform bounded, read-only checks of an imported independent posting URL.

This adapter requests one known posting URL, follows only same-origin redirects,
keeps response bodies in memory for explicit status language checks, and stores
only response metadata and categorical evidence.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import unescape
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

from jobpipe.core.persistence.database import connect
from jobpipe.discovery.external_contracts import ExternalAcquisitionError

MAX_RESPONSE_BYTES = 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 8
MAX_REDIRECTS = 3
STALE_AFTER = timedelta(days=1)
_CLOSED = re.compile(r"(?:no longer accepting applications|applications are closed|position has been filled|job posting is closed|job is no longer available)", re.I)
_OPEN = re.compile(r"(?:currently accepting applications|applications are currently open|accepting applications until|accepting applications through)", re.I)


def _public_http_url(value: str) -> tuple[str, tuple[str, str, int], tuple[str, ...]]:
    """Validate an absolute public HTTP URL and reject private network targets."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ExternalAcquisitionError("verification URL is malformed") from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ExternalAcquisitionError("verification URL must be an absolute public HTTP(S) URL")
    if len(value) > 8192 or any(ord(char) < 32 for char in value):
        raise ExternalAcquisitionError("verification URL exceeds safety bounds")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parts.hostname, port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ExternalAcquisitionError("verification DNS lookup failed") from exc
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ExternalAcquisitionError("verification target resolves to a non-public address")
    origin = (parts.scheme, parts.hostname.casefold(), port or (443 if parts.scheme == "https" else 80))
    return value, origin, tuple(sorted(addresses))


def _visible_text(body: bytes, content_type: str) -> str:
    """Reduce a bounded HTML/text response to transient lowercase status text."""
    charset = re.search(r"charset=([A-Za-z0-9._-]+)", content_type, re.I)
    encoding = charset.group(1) if charset else "utf-8"
    try:
        value = body.decode(encoding, errors="replace")
    except LookupError:
        value = body.decode("utf-8", errors="replace")
    return unescape(re.sub(r"<[^>]{0,2048}>", " ", value)).casefold()


def _request(url: str) -> tuple[dict[str, Any], int]:
    """Fetch one posting with bounded same-origin redirects and no retries.

    Args:
        url: Absolute HTTP(S) posting URL; the origin is fixed for this attempt.
    Returns:
        A categorical outcome and bytes read. Response content is transient and
        limited to ``MAX_RESPONSE_BYTES + 1`` bytes per successful response.
    Raises:
        ExternalAcquisitionError: For malformed or nonpublic URL targets.
    """
    # 1. Reject private targets before opening sockets; recheck every redirect target.
    initial, origin, _ = _public_http_url(url)
    current = initial
    transferred = 0
    redirects = []
    for hop in range(MAX_REDIRECTS + 1):
        parts = urlsplit(current)
        try:
            _, _, addresses = _public_http_url(current)
            port = parts.port or (443 if parts.scheme == "https" else 80)
            pinned_address = addresses[0]
            if parts.scheme == "https":
                connection = _PinnedHTTPSConnection(parts.hostname, pinned_address, port, timeout=REQUEST_TIMEOUT_SECONDS)
            else:
                connection = _PinnedHTTPConnection(parts.hostname, pinned_address, port, timeout=REQUEST_TIMEOUT_SECONDS)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            connection.request("GET", path, headers={"Host": parts.netloc, "User-Agent": "Job-Pipe/0.6.3 (read-only opportunity verification)", "Accept": "text/html,text/plain,application/json;q=0.8", "Connection": "close"})
            response = connection.getresponse()
        # 2. Pin the socket to a validated address; preserve hostname for Host and TLS.
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            return {"status": "verification_blocked", "reason": type(exc).__name__, "redirects": redirects}, transferred
        with response:
            code = int(response.status)
            location = response.headers.get("Location")
            if code in {301, 302, 303, 307, 308} and location:
                if hop == MAX_REDIRECTS:
                    return {"status": "verification_blocked", "reason": "redirect_limit", "redirects": redirects}, transferred
                target, target_origin, _ = _public_http_url(urljoin(current, location))
                if target_origin != origin:
                    return {"status": "verification_blocked", "reason": "cross_origin_redirect", "redirects": redirects}, transferred
                redirects.append(target)
                current = target
                continue
            if code == 404 or code == 410:
                return {"status": "removed_or_unavailable", "reason": "http_not_found", "response_status": code,
                        "final_url": current, "redirects": redirects}, transferred
            if code in {401, 403, 429}:
                return {"status": "verification_blocked", "reason": "access_restricted", "response_status": code,
                        "final_url": current, "redirects": redirects}, transferred
            if not 200 <= code < 300:
                return {"status": "verification_blocked", "reason": "http_status_uncertain", "response_status": code,
                        "final_url": current, "redirects": redirects}, transferred
            # 3. Read only enough bytes to detect overflow; classify transient text and discard it.
            body = response.read(MAX_RESPONSE_BYTES + 1)
            transferred += len(body)
            if len(body) > MAX_RESPONSE_BYTES:
                return {"status": "verification_blocked", "reason": "response_limit_exceeded", "response_status": code,
                        "final_url": current, "redirects": redirects}, transferred
            text = _visible_text(body, response.headers.get("Content-Type", ""))
            if _CLOSED.search(text):
                status, reason = "confirmed_closed", "explicit_closed_language"
            elif _OPEN.search(text):
                status, reason = "confirmed_open", "explicit_current_open_language"
            else:
                status, reason = "accessible_unknown", "page_accessible_without_explicit_status"
            # A no-store body is inspected transiently but never copied into evidence.
            no_store = "no-store" in response.headers.get("Cache-Control", "").casefold()
            return {"status": status, "reason": reason, "response_status": code,
                    "final_url": current, "redirects": redirects, "cache_no_store": no_store,
                    "status_text_retained": False}, transferred
    return {"status": "verification_blocked", "reason": "redirect_limit", "redirects": redirects}, transferred


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Connect to a prevalidated IP while retaining the source hostname in HTTP."""

    def __init__(self, host: str, address: str, port: int, *, timeout: int):
        """Bind an HTTP client to a validated address and seconds timeout."""
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:
        """Open the socket directly to the DNS address validated for this request."""
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


class _PinnedHTTPSConnection(_PinnedHTTPConnection):
    """Use TLS SNI and certificate validation for a pinned public address."""

    def connect(self) -> None:
        """Open a pinned socket and verify its certificate against the source hostname."""
        raw = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


def verify_record(crawl_id: str, record_id: str) -> dict[str, Any]:
    """Verify one structured posting and append a durable evidence attempt.

    Args:
        crawl_id: 32-character producer crawl identity.
        record_id: Immutable structured-record SHA-256 identity.
    Returns:
        Attempt outcome, timestamps, bounded response measurements, and evidence.
    Raises:
        ExternalAcquisitionError: If the record is missing or is not employment.
    """
    # 1. Resolve one staged employment record and honor per-origin pacing.
    with closing(connect(mode="rw")) as conn:
        record_row = conn.execute("SELECT record_json FROM structured_records WHERE crawl_id=? AND id=?", (crawl_id, record_id)).fetchone()
        if not record_row:
            raise ExternalAcquisitionError("structured employment record not found")
        record = json.loads(record_row[0])
        if record["extractor"]["schema"] != "employment":
            raise ExternalAcquisitionError("only employment records can be verified")
        url = record["source"]["source_url"]
        origin = (urlsplit(url).hostname or "").casefold()
        previous = conn.execute("SELECT attempted_at,source_url FROM independent_verification_attempts ORDER BY id DESC LIMIT 100").fetchall()
        prior_stamp = next((row["attempted_at"] for row in previous
                            if (urlsplit(row["source_url"]).hostname or "").casefold() == origin), None)
        if prior_stamp:
            last = datetime.fromisoformat(prior_stamp)
            wait = (last + timedelta(seconds=1) - datetime.now(timezone.utc)).total_seconds()
            if wait > 0:
                time.sleep(min(wait, 1.0))
    attempted_at = datetime.now(timezone.utc)
    # 2. Perform one read-only request; failures become explicit uncertainty evidence.
    try:
        result, transferred = _request(url)
    except ExternalAcquisitionError as exc:
        result, transferred = {"status": "verification_blocked", "reason": str(exc), "redirects": []}, 0
    verified_at = datetime.now(timezone.utc).isoformat() if result["status"] in {"confirmed_open", "confirmed_closed", "removed_or_unavailable"} else None
    stale_after = (attempted_at + STALE_AFTER).isoformat()
    evidence = {key: value for key, value in result.items() if key != "status_text_retained"}
    # 3. Append the bounded result without retaining any response body.
    with closing(connect(mode="rw")) as conn:
        conn.execute("""INSERT INTO independent_verification_attempts
            (crawl_id,record_id,attempted_at,verified_at,source_url,status,mechanism,evidence_json,reason,response_status,bytes_read)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (crawl_id, record_id, attempted_at.isoformat(), verified_at, url,
            result["status"], "bounded_same_origin_http_get", json.dumps(evidence, sort_keys=True),
            result.get("reason"), result.get("response_status"), transferred))
        conn.commit()
    return {"crawl_id": crawl_id, "record_id": record_id, "source_url": url,
            "attempted_at": attempted_at.isoformat(), "verified_at": verified_at,
            "stale_after": stale_after, "bytes_read": transferred, **result}


def history(crawl_id: str, record_id: str, limit: int = 20) -> dict[str, Any]:
    """Return newest-first attempt evidence without retained source bodies.

    Args:
        crawl_id: 32-character producer crawl identity.
        record_id: 64-character immutable structured-record identity.
        limit: Maximum attempt rows (1–100).
    Returns:
        Attempt metadata and parsed categorical evidence, newest first.
    Raises:
        ExternalAcquisitionError: If ``limit`` is outside its row-count bound.
    """
    if not 1 <= limit <= 100:
        raise ExternalAcquisitionError("invalid independent verification history bound")
    with closing(connect(mode="ro")) as conn:
        rows = [dict(row) for row in conn.execute("""SELECT * FROM independent_verification_attempts
            WHERE crawl_id=? AND record_id=? ORDER BY id DESC LIMIT ?""", (crawl_id, record_id, limit))]
    for row in rows:
        row["evidence"] = json.loads(row.pop("evidence_json"))
    return {"crawl_id": crawl_id, "record_id": record_id, "attempts": rows}

