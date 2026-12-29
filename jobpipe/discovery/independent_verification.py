"""Perform bounded, read-only checks of imported independent posting URLs.

The v0.6.4 adapter requests one known posting URL, honors robots.txt and
same-origin redirect rules, keeps response bodies in memory only for explicit
status and evidence classification, and stores only categorical evidence.
Bounded batch verification supports explicit authorization, request,
concurrency, runtime, and transfer limits and serialized SQLite writes.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from html import unescape
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

from jobpipe.core.errors import ServiceError
from jobpipe.core.persistence.database import connect
from jobpipe.discovery.external_contracts import ExternalAcquisitionError
from jobpipe.discovery.verification_events import history as history

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_ROBOTS_BYTES = 64 * 1024
REQUEST_TIMEOUT_SECONDS = 8
MAX_REDIRECTS = 3
STALE_AFTER = timedelta(days=1)
USER_AGENT = "Job-Pipe/0.6.4 (read-only opportunity verification)"

# Explicit language only: generic navigation such as "Apply now" or
# "Learn more & apply" is never interpreted as an employer availability claim.
_OPEN = re.compile(
    r"(?:currently accepting applications|applications are (?:currently )?open|"
    r"accepting applications until|accepting applications through|"
    r"(?:this )?(?:job|position|role|posting) is (?:currently )?open|"
    r"we are currently hiring for this (?:role|position)|applications are currently being accepted)",
    re.I,
)
_CLOSED = re.compile(
    r"(?:no longer accepting applications|applications are (?:now )?closed|"
    r"position has been filled|(?:this )?job posting is closed|"
    r"(?:this )?job is no longer available|no longer available|"
    r"(?:this )?(?:job|position|posting|listing) (?:is|has been) (?:closed|filled)|"
    r"applications? (?:have )?closed)",
    re.I,
)
_EXPIRED = re.compile(
    r"(?:application deadline (?:has )?passed|deadline (?:has )?(?:passed|expired)|"
    r"(?:this )?(?:job|posting|listing) (?:has )?expired|applications? (?:are )?(?:now )?expired|"
    r"posting (?:has )?expired)",
    re.I,
)
_DEADLINE_CONTEXT = re.compile(
    r"(?:application deadline|apply by|applications? close[sd]?|closing date|must apply by|deadline)",
    re.I,
)
_DATE_TOKEN = re.compile(
    r"\b(?:20\d{2}-\d{2}-\d{2}|(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+20\d{2}|\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+20\d{2})\b",
    re.I,
)

_PACE_LOCK = threading.Lock()
_LAST_ORIGIN_REQUEST: dict[str, float] = {}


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
    value = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", value)
    value = re.sub(r"(?is)<nav[^>]*>.*?</nav>", " ", value)
    return unescape(re.sub(r"<[^>]{0,2048}>", " ", value)).casefold()


def _parse_page_date(raw: str) -> date | None:
    """Parse one explicit page deadline token for temporal evidence only."""
    value = " ".join(raw.replace(",", " ").split())
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    for fmt in ("%B %d %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _extract_page_signals(text: str, raw_html: str, record: dict[str, Any], final_text_url: str) -> dict[str, Any]:
    """Extract bounded categorical posting evidence without retaining page text."""
    values = record.get("values") or {}
    employer_words = [word for word in re.findall(r"[a-z0-9]{3,}", str(values.get("employer") or "").casefold()) if word not in {"inc", "llc", "ltd", "gmbh", "corp", "group"}]
    title_words = [word for word in re.findall(r"[a-z0-9]{3,}", str(values.get("title") or "").casefold()) if word not in {"the", "and", "for", "with", "engineer", "developer", "senior", "junior", "staff", "lead"}]
    employer_text = str(values.get("employer") or "").casefold()
    title_text = str(values.get("title") or "").casefold()
    employer_match = bool((employer_text and employer_text in text) or (employer_words and sum(word in text for word in employer_words) >= max(1, len(employer_words) - 1)))
    title_match = bool((title_text and title_text in text) or (title_words and sum(word in text for word in title_words) >= max(1, min(2, len(title_words)))))
    deadlines: list[str] = []
    for match in _DEADLINE_CONTEXT.finditer(text):
        window = text[match.start():match.start() + 180]
        for token in _DATE_TOKEN.findall(window):
            value = " ".join(token.split())
            if value not in deadlines:
                deadlines.append(value)
    parsed_dates = [parsed for parsed in (_parse_page_date(item) for item in deadlines) if parsed]
    deadline_passed = bool(parsed_dates and min(parsed_dates) < datetime.now(timezone.utc).date())
    raw_lower = raw_html.casefold()
    raw_text = raw_html[:MAX_RESPONSE_BYTES]
    geo = []
    for label, pattern in (
        ("us_only", r"\b(?:u\.?s\.?|usa|united states)[\s-]*only\b|\bmust be (?:located|based|resident) in the (?:u\.?s\.?|usa|united states)\b|\b(?:remote|work) (?:within|in) the (?:u\.?s\.?|usa|united states)\b"),
        ("worldwide", r"\bworldwide\b|\bwork from anywhere\b|\banywhere in the world\b"),
        ("state_or_region_restriction", r"\bmust (?:reside|live) in [A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\b|\bremote (?:within|in) [A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\b"),
    ):
        if re.search(pattern, text, re.I):
            geo.append(label)
    remote_labels = []
    if re.search(r"\bhybrid\b", text):
        remote_labels.append("hybrid")
    if re.search(r"\bfully remote\b|\bremote\b", text):
        remote_labels.append("remote")
    if re.search(r"\bon[\s-]?site only\b|\bmust be on[\s-]?site\b|\bno remote\b", text):
        remote_labels.append("onsite_only")
    work_auth = []
    for label, pattern in (
        ("authorized_to_work", r"\bauthori[sz]ed to work\b|\bright to work\b|\bwork authori[sz]ation\b"),
        ("no_sponsorship", r"\bno (?:visa )?sponsorship\b|\bwithout sponsorship\b|\bcannot sponsor\b"),
        ("citizenship_required", r"\bcitizens? only\b|\bcitizenship (?:is )?required\b|\bmust be a (?:u\.?s\.? )?citizen\b"),
        ("clearance_required", r"\bsecurity clearance\b|\bts/sci\b|\btop secret\b"),
    ):
        if re.search(pattern, text, re.I):
            work_auth.append(label)
    if re.search(r"\bpreferred\b|\bnice to have\b", text):
        # Keep preferred-only requirements labeled instead of hard evidence.
        work_auth = [label for label in work_auth if label != "clearance_required"] + (["clearance_preferred"] if "clearance_required" in work_auth else [])
    form_present = bool(re.search(r"<form\b", raw_lower) or re.search(r"\bapply now\b|\bsubmit (?:your )?application\b", text))
    apply_link_present = bool(re.search(r"href=[\"'][^\"']*(?:apply|application|job)[^\"']*[\"']", raw_lower))
    email_application = bool(re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", raw_text) and re.search(r"\b(?:apply|resume|careers?|contact)\b", text))
    board_referral = bool(re.search(r"greenhouse\.io|lever\.co|ashbyhq\.com|workdayjobs\.com", raw_lower))
    destination_url = str(values.get("application_url") or "")
    destination_email = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", str(values.get("description") or ""))
    observed_destination = bool((destination_url and destination_url.casefold() in raw_lower) or
                                (destination_email and destination_email.group(0).casefold() in raw_lower))
    return {"status_text_detected": False, "deadlines": deadlines[:5], "deadline_passed": deadline_passed,
            "geographic_restrictions": geo, "remote_arrangement_labels": remote_labels,
            "work_authorization_labels": work_auth,
            "destination_evidence": {"application_form_present": form_present,
                                     "apply_link_present": apply_link_present,
                                     "email_application_mention": email_application,
                                     "ats_board_referral": board_referral,
                                     "record_destination_observed_on_page": observed_destination},
            "identity_evidence": {"employer_name_observed": employer_match, "posting_title_observed": title_match,
                                  "final_url": final_text_url}}


def _request(url: str, *, max_response_bytes: int = MAX_RESPONSE_BYTES,
             timeout_seconds: int = REQUEST_TIMEOUT_SECONDS,
             record: dict[str, Any] | None = None) -> tuple[dict[str, Any], int]:
    """Fetch one posting with bounded same-origin redirects and no retries.

    Args:
        url: Absolute HTTP(S) posting URL; the origin is fixed for this attempt.
        max_response_bytes: Maximum bytes read from one successful response.
        timeout_seconds: Socket/connect timeout for this request.
        record: Optional structured record for categorical identity/destination
            evidence extraction (never stored raw).
    Returns:
        A categorical outcome and bytes read. Response content is transient and
        limited to ``max_response_bytes + 1`` bytes per successful response.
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
            _pace_origin(parts.hostname or "")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            pinned_address = addresses[0]
            if parts.scheme == "https":
                connection = _PinnedHTTPSConnection(parts.hostname, pinned_address, port, timeout=timeout_seconds)
            else:
                connection = _PinnedHTTPConnection(parts.hostname, pinned_address, port, timeout=timeout_seconds)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            connection.request("GET", path, headers={"Host": parts.netloc, "User-Agent": USER_AGENT,
                "Accept": "text/html,text/plain,application/json;q=0.8", "Connection": "close"})
            response = connection.getresponse()
        # 2. Pin the socket to a validated address; preserve hostname for Host and TLS.
        except ExternalAcquisitionError:
            raise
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
            body = response.read(max_response_bytes + 1)
            transferred += len(body)
            if len(body) > max_response_bytes:
                return {"status": "verification_blocked", "reason": "response_limit_exceeded", "response_status": code,
                        "final_url": current, "redirects": redirects}, transferred
            content_type = response.headers.get("Content-Type", "")
            text = _visible_text(body, content_type)
            raw_html = body.decode("utf-8", errors="replace")
            has_open = bool(_OPEN.search(text))
            has_closed = bool(_CLOSED.search(text))
            has_expired = bool(_EXPIRED.search(text))
            signals = _extract_page_signals(text, raw_html, record or {}, current)
            if (has_open and has_closed) or (has_open and has_expired) or (has_closed and has_expired):
                status, reason = "conflicting_evidence", "explicit_conflicting_language"
            elif has_expired or (signals["deadline_passed"] and not has_open):
                status, reason = "expired", "explicit_expired_language" if has_expired else "deadline_passed"
            elif has_closed:
                status, reason = "confirmed_closed", "explicit_closed_language"
            elif has_open:
                status, reason = "confirmed_open", "explicit_current_open_language"
            else:
                status, reason = "accessible_unknown", "page_accessible_without_explicit_status"
            signals["status_text_detected"] = bool(has_open or has_closed or has_expired)
            # A no-store body is inspected transiently but never copied into evidence.
            no_store = "no-store" in content_type.casefold() or "no-store" in response.headers.get("Cache-Control", "").casefold()
            return {"status": status, "reason": reason, "response_status": code,
                    "final_url": current, "redirects": redirects, "cache_no_store": no_store,
                    "status_text_retained": False, "page_signals": signals}, transferred
    return {"status": "verification_blocked", "reason": "redirect_limit", "redirects": redirects}, transferred


def _robots_rule_matches(rule: str, path: str) -> bool:
    """Match a robots path rule including ``*`` and trailing ``$``."""
    if not rule:
        return False
    anchored = rule.endswith("$")
    pattern = rule[:-1] if anchored else rule
    regex = "^" + re.escape(pattern).replace(r"\*", ".*") + ("$" if anchored else "")
    return bool(re.match(regex, path))


def robots_permits(text: str, path: str, user_agent: str = "job-pipe") -> bool:
    """Return whether robots.txt permits ``path`` for the Job-Pipe user agent."""
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    agents: list[str] = []
    rules: list[tuple[str, str]] = []
    saw_rule = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = [part.strip() for part in line.split(":", 1)]
        lower_field = field.casefold()
        if lower_field == "user-agent":
            if saw_rule:
                groups.append((agents, rules))
                agents, rules, saw_rule = [], [], False
            agents.append(value.casefold())
        elif lower_field in {"allow", "disallow"}:
            saw_rule = True
            rules.append((lower_field, value))
    if agents or rules:
        groups.append((agents, rules))
    applicable: list[tuple[str, str]] = []
    for group_agents, group_rules in groups:
        if any(agent == "*" or agent in user_agent.casefold() or user_agent.casefold().startswith(agent) for agent in group_agents):
            applicable.extend(group_rules)
    selected: tuple[str, str] | None = None
    for kind, rule in applicable:
        if rule and _robots_rule_matches(rule, path):
            length = len(rule)
            if selected is None or length > selected[0] or (length == selected[0] and kind == "allow"):
                selected = (length, kind)
    return not (selected and selected[1] == "disallow")


def _robots_fetch(url: str, *, timeout_seconds: int = REQUEST_TIMEOUT_SECONDS) -> tuple[int, bytes]:
    """Fetch one origin's robots.txt with bounded bytes and same-origin redirects."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    robots_url = f"{parts.scheme}://{parts.hostname}{'' if port in {80, 443} else ':' + str(port)}/robots.txt"
    current, origin, _ = _public_http_url(robots_url)
    for _hop in range(3):
        parts = urlsplit(current)
        _, _, addresses = _public_http_url(current)
        _pace_origin(parts.hostname or "")
        pinned = addresses[0]
        if parts.scheme == "https":
            connection = _PinnedHTTPSConnection(parts.hostname, pinned, parts.port or 443, timeout=timeout_seconds)
        else:
            connection = _PinnedHTTPConnection(parts.hostname, pinned, parts.port or 80, timeout=timeout_seconds)
        try:
            connection.request("GET", parts.path or "/", headers={"Host": parts.netloc, "User-Agent": USER_AGENT,
                "Accept": "text/plain,*/*;q=0.1", "Connection": "close"})
            response = connection.getresponse()
        except (TimeoutError, OSError, http.client.HTTPException):
            return 0, b""
        with response:
            code = int(response.status)
            location = response.headers.get("Location")
            if code in {301, 302, 303, 307, 308} and location:
                target, target_origin, _ = _public_http_url(urljoin(current, location))
                if target_origin != origin:
                    return 0, b""
                current = target
                continue
            body = response.read(MAX_ROBOTS_BYTES)
            if len(body) > MAX_ROBOTS_BYTES:
                return 413, b""
            return code, body
    return 0, b""


def _robots_allowed(url: str, *, timeout_seconds: int = REQUEST_TIMEOUT_SECONDS) -> tuple[bool, dict[str, Any]]:
    """Return whether robots policy allows this posting URL."""
    try:
        code, body = _robots_fetch(url, timeout_seconds=timeout_seconds)
    except ExternalAcquisitionError:
        return False, {"status": "unavailable", "reason": "robots_lookup_failed", "bytes_read": 0}
    if code in {401, 403}:
        return False, {"status": "disallowed", "reason": "robots_forbidden", "bytes_read": len(body)}
    if code in {0, 500, 502, 503, 504, 413} or code >= 400 and code not in {404, 410}:
        return False, {"status": "unavailable", "reason": "robots_unavailable", "bytes_read": len(body)}
    if code in {404, 410}:
        return True, {"status": "allowed", "reason": "no_robots_file", "bytes_read": len(body)}
    text = body.decode("utf-8", errors="replace")
    parts = urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    allowed = robots_permits(text, path)
    return allowed, {"status": "allowed" if allowed else "disallowed",
                     "reason": "robots_allowed" if allowed else "robots_disallowed", "bytes_read": len(body)}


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


def _pace_origin(host: str) -> None:
    """Enforce at least one second between requests to the same hostname."""
    origin = host.casefold()
    with _PACE_LOCK:
        last = _LAST_ORIGIN_REQUEST.get(origin)
        wait = 0.0 if last is None else max(0.0, 1.0 - (time.monotonic() - last))
        if wait:
            time.sleep(min(wait, 1.0))
        _LAST_ORIGIN_REQUEST[origin] = time.monotonic()


def verify_record(crawl_id: str, record_id: str, *, max_response_bytes: int = MAX_RESPONSE_BYTES,
                  timeout_seconds: int = REQUEST_TIMEOUT_SECONDS,
                  robots_cache: dict[str, tuple[bool, dict[str, Any]]] | None = None) -> dict[str, Any]:
    """Verify one structured posting and append a durable evidence attempt.

    Args:
        crawl_id: 32-character producer crawl identity.
        record_id: Immutable structured-record SHA-256 identity.
        max_response_bytes: Per-response read ceiling.
        timeout_seconds: Per-request timeout in seconds.
        robots_cache: Optional per-batch origin robots cache.
    Returns:
        Attempt outcome, timestamps, bounded response measurements, and evidence.
    Raises:
        ExternalAcquisitionError: If the record is missing or is not employment.
    """
    # 1. Resolve one staged employment record and honor per-origin pacing.
    with closing(connect(mode="ro")) as conn:
        conn.execute("BEGIN")
        record_row = conn.execute("SELECT record_json FROM structured_records WHERE crawl_id=? AND id=?", (crawl_id, record_id)).fetchone()
        if not record_row:
            raise ExternalAcquisitionError("structured employment record not found")
        record = json.loads(record_row[0])
        if record["extractor"]["schema"] != "employment":
            raise ExternalAcquisitionError("only employment records can be verified")
        url = record["source"]["source_url"]
        origin = (urlsplit(url).hostname or "")
        previous = conn.execute("SELECT attempted_at,source_url FROM independent_verification_attempts ORDER BY id DESC LIMIT 100").fetchall()
        prior_stamp = next((row["attempted_at"] for row in previous
                            if (urlsplit(row["source_url"]).hostname or "").casefold() == origin.casefold()), None)
    if prior_stamp:
        last = datetime.fromisoformat(prior_stamp)
        wait = (last + timedelta(seconds=1) - datetime.now(timezone.utc)).total_seconds()
        if wait > 0:
            time.sleep(min(wait, 1.0))
    attempted_at = datetime.now(timezone.utc)
    # 2. Respect robots.txt before requesting the posting itself.
    robots_info: dict[str, Any] | None = None
    robots_allowed = True
    if robots_cache is not None:
        cached = robots_cache.get(origin.casefold())
        if cached is not None:
            robots_allowed, robots_info = cached
        else:
            robots_allowed, robots_info = _robots_allowed(url, timeout_seconds=timeout_seconds)
            robots_cache[origin.casefold()] = (robots_allowed, robots_info)
    else:
        robots_allowed, robots_info = _robots_allowed(url, timeout_seconds=timeout_seconds)
    robots_bytes = int(robots_info.get("bytes_read", 0)) if robots_info else 0
    robots_evidence = {key: value for key, value in (robots_info or {}).items() if key != "bytes_read"}
    # 3. Perform one read-only request; failures become explicit uncertainty evidence.
    if not robots_allowed:
        result = {"status": "verification_blocked", "reason": robots_info.get("reason", "robots_disallowed"),
                  "redirects": [], "robots": robots_evidence}
        transferred = robots_bytes
    else:
        try:
            result, transferred = _request(url, max_response_bytes=max_response_bytes,
                                           timeout_seconds=timeout_seconds, record=record)
        except ExternalAcquisitionError as exc:
            result, transferred = {"status": "verification_blocked", "reason": str(exc), "redirects": []}, 0
        transferred += robots_bytes
        result["robots"] = robots_evidence
    verified_at = datetime.now(timezone.utc).isoformat() if result["status"] in {
        "confirmed_open", "confirmed_closed", "removed_or_unavailable", "expired"} else None
    stale_after = (attempted_at + STALE_AFTER).isoformat()
    evidence = {key: value for key, value in result.items() if key != "status_text_retained"}
    # 4. Append the bounded result without retaining any response body.
    with closing(connect(mode="rw")) as conn:
        conn.execute("PRAGMA busy_timeout=5000")
        for retry in range(4):
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""INSERT INTO independent_verification_attempts
                    (crawl_id,record_id,attempted_at,verified_at,source_url,status,mechanism,evidence_json,reason,response_status,bytes_read)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (crawl_id, record_id, attempted_at.isoformat(), verified_at, url,
                    result["status"], "bounded_same_origin_http_get", json.dumps(evidence, sort_keys=True),
                    result.get("reason"), result.get("response_status"), transferred))
                conn.commit()
                break
            except Exception as exc:
                conn.rollback()
                if retry == 3 or "locked" not in str(exc).lower():
                    raise
                time.sleep(0.05 * (retry + 1))
    return {"crawl_id": crawl_id, "record_id": record_id, "source_url": url,
            "attempted_at": attempted_at.isoformat(), "verified_at": verified_at,
            "stale_after": stale_after, "bytes_read": transferred, **result}


def verify_batch(limit: int = 10, offset: int = 0, *, request_id: str | None = None,
                 dry_run: bool = False, authorize_public_checks: bool = False,
                 max_requests: int = 10, concurrency: int = 2, runtime_seconds: int = 60,
                 max_transfer_bytes: int = 5 * 1024 * 1024,
                 max_response_bytes: int = MAX_RESPONSE_BYTES,
                 timeout_seconds: int = REQUEST_TIMEOUT_SECONDS,
                 targets: list[dict[str, str]] | None = None,
                 include_related: bool = True, refresh_fresh: bool = False) -> dict[str, Any]:
    """Run bounded verification for promising opportunities with explicit limits.

    Args:
        limit: Maximum candidate opportunity records inspected (1–100).
        offset: Candidate offset for stable pagination.
        request_id: Optional idempotency key; exact retries return the receipt.
        dry_run: Preview candidates without network requests or writes.
        authorize_public_checks: Required explicit authorization for live requests.
        max_requests: Maximum posting HTTP requests (1–100).
        concurrency: Worker threads (1–8); same-origin pacing still applies.
        runtime_seconds: Total batch runtime ceiling (1–300).
        max_transfer_bytes: Aggregate response/robots byte ceiling (1 KiB–50 MiB).
        max_response_bytes: Per-response body ceiling (1 KiB–4 MiB).
        timeout_seconds: Per-request timeout (1–30 seconds).
        targets: Optional explicit list of ``{crawl_id, record_id}`` targets (max 100).
        include_related: Include related relevant occupations in default selection.
        refresh_fresh: Re-check opportunities with fresh verification evidence.
    Returns:
        Bounded batch summary with per-target outcomes, skipped targets, and limits.

    Raises:
        ServiceError: When live authorization is missing or bounds are invalid.
    """
    from jobpipe.discovery import opportunities
    from jobpipe.discovery.opportunity_actions import run_idempotent

    if not 1 <= limit <= 100 or offset < 0:
        raise ExternalAcquisitionError("invalid verification batch bounds")
    if not 1 <= max_requests <= 100 or not 1 <= concurrency <= 8:
        raise ExternalAcquisitionError("invalid verification batch request/concurrency limit")
    if not 1 <= runtime_seconds <= 300:
        raise ExternalAcquisitionError("invalid verification batch runtime limit")
    if not 1024 <= max_transfer_bytes <= 50 * 1024 * 1024 or not 1024 <= max_response_bytes <= 4 * 1024 * 1024:
        raise ExternalAcquisitionError("invalid verification batch transfer limit")
    if not 1 <= timeout_seconds <= 30:
        raise ExternalAcquisitionError("invalid verification timeout")
    arguments = {"limit": limit, "offset": offset, "dry_run": dry_run,
                 "authorize_public_checks": authorize_public_checks, "max_requests": max_requests,
                 "concurrency": concurrency, "runtime_seconds": runtime_seconds,
                 "max_transfer_bytes": max_transfer_bytes, "max_response_bytes": max_response_bytes,
                 "timeout_seconds": timeout_seconds, "targets": targets or [],
                 "include_related": include_related, "refresh_fresh": refresh_fresh}

    def execute() -> dict[str, Any]:
        """Perform candidate selection and bounded requests inside idempotency wrapper."""
        if not dry_run and not authorize_public_checks:
            raise ServiceError("permission_denied", "Live public verification requires explicit authorization (authorize_public_checks=true or --authorize-network). Use --dry-run to preview.")
        queue = opportunities.review_queue(limit=500, offset=0, sort_by="rank", include_irrelevant=False)
        records = queue["items"]
        selected_candidates: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        target_keys = None
        if targets:
            if len(targets) > 100:
                raise ExternalAcquisitionError("too many explicit verification targets")
            target_keys = []
            for target in targets:
                if not isinstance(target, dict) or not target.get("crawl_id") or not target.get("record_id"):
                    raise ExternalAcquisitionError("each verification target requires crawl_id and record_id")
                target_keys.append((str(target["crawl_id"]), str(target["record_id"])))
        eligible_relevance = {"relevant", "related"} if include_related else {"relevant"}
        for item in records:
            if target_keys is not None:
                if (item["crawl_id"], item["record_id"]) not in target_keys:
                    continue
            else:
                if item["occupational_relevance"] not in eligible_relevance:
                    continue
                if item["classification"] not in {"promising_requires_verification",
                                                  "requires_eligibility_review", "requires_destination_review"}:
                    skipped.append({"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                    "reason": f"not_promising_classification:{item['classification']}"})
                    continue
                if not refresh_fresh and item.get("verification_fresh") and item.get("verification_status") in {"confirmed_open", "confirmed_closed"}:
                    skipped.append({"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                    "reason": "fresh_verification_reused", "verification_status": item["verification_status"]})
                    continue
            selected_candidates.append(item)
        page = selected_candidates[offset:offset + limit]
        selected = page[:max_requests]
        for item in page[max_requests:]:
            skipped.append({"crawl_id": item["crawl_id"], "record_id": item["record_id"], "reason": "max_requests_limit"})
        base = {"mode": "dry_run" if dry_run else "live", "selected": len(selected),
                "candidates": [{"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                "employer": item.get("employer"), "title": item.get("title"),
                                "posting_url": item.get("posting_url"),
                                "occupational_relevance": item.get("occupational_relevance"),
                                "classification": item.get("classification"),
                                "availability_status": item.get("availability_status")} for item in selected],
                "skipped": skipped,
                "limits": {"max_requests": max_requests, "concurrency": concurrency,
                           "runtime_seconds": runtime_seconds, "max_transfer_bytes": max_transfer_bytes,
                           "max_response_bytes": max_response_bytes, "timeout_seconds": timeout_seconds},
                "authorization": {"explicit_public_checks": authorize_public_checks, "dry_run": dry_run},
                "network_used": False, "requests_attempted": 0, "transfer_bytes": 0,
                "runtime_elapsed_seconds": 0.0}
        if dry_run:
            return {**base, "results": [{**candidate, "status": "dry_run",
                                         "reason": "preview_only_no_network_or_state_change"} for candidate in base["candidates"]],
                    "skipped": skipped}
        started = time.monotonic()
        deadline = started + runtime_seconds
        transfer_used = 0
        transfer_lock = threading.Lock()
        robots_cache: dict[str, tuple[bool, dict[str, Any]]] = {}
        outcomes: dict[int, dict[str, Any]] = {}
        attempts = 0
        def work(index: int, item: dict[str, Any]) -> None:
            """Verify one selected target within the shared runtime/transfer budget."""
            nonlocal attempts, transfer_used
            with transfer_lock:
                if time.monotonic() >= deadline:
                    outcomes[index] = {"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                       "status": "verification_skipped", "reason": "runtime_limit"}
                    return
                if transfer_used >= max_transfer_bytes:
                    outcomes[index] = {"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                       "status": "verification_skipped", "reason": "transfer_limit"}
                    return
                attempts += 1
            remaining = max(1.0, min(float(timeout_seconds), deadline - time.monotonic()))
            try:
                result = verify_record(item["crawl_id"], item["record_id"], max_response_bytes=max_response_bytes,
                                       timeout_seconds=max(1, int(remaining)), robots_cache=robots_cache)
                with transfer_lock:
                    transfer_used += int(result.get("bytes_read") or 0)
                outcomes[index] = result
            except Exception as exc:
                outcomes[index] = {"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                   "status": "verification_error", "reason": type(exc).__name__,
                                   "message": str(exc)[:200] if isinstance(exc, (ExternalAcquisitionError, ServiceError)) else "bounded verification failed"}
        with ThreadPoolExecutor(max_workers=min(concurrency, max(1, len(selected)))) as pool:
            futures = []
            for index, item in enumerate(selected):
                if time.monotonic() >= deadline:
                    outcomes[index] = {"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                       "status": "verification_skipped", "reason": "runtime_limit"}
                    continue
                if transfer_used >= max_transfer_bytes:
                    outcomes[index] = {"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                       "status": "verification_skipped", "reason": "transfer_limit"}
                    continue
                futures.append(pool.submit(work, index, item))
            for future in as_completed(futures):
                future.result()
        results = [outcomes.get(index, {"crawl_id": item["crawl_id"], "record_id": item["record_id"],
                                        "status": "verification_error", "reason": "missing_result"})
                   for index, item in enumerate(selected)]
        return {**base, "results": results, "network_used": attempts > 0,
                "requests_attempted": attempts, "transfer_bytes": transfer_used,
                "runtime_elapsed_seconds": round(time.monotonic() - started, 3)}

    return run_idempotent("verify_batch", request_id, arguments, execute)
