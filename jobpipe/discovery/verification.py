"""Bounded, evidence-preserving verification for directly referenced public ATS jobs."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import http.client
import ipaddress
import json
import re
import ssl
import socket
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import jobpipe.core.persistence as db
import jobpipe.discovery.index as discovery_index
from jobpipe.core.utils import now_iso
from jobpipe.core.models import SearchProfile

STALE_DAYS = 7
MAX_BYTES = 1_000_000


class _ATSHTTPStatusError(Exception):
    def __init__(self, status_code: int):
        self.status_code = int(status_code)
        if self.status_code == 404:
            self.code = "http_404_inconclusive"
        elif self.status_code == 403:
            self.code = "http_403_access_denied"
        elif self.status_code == 429:
            self.code = "http_429_rate_limited"
        elif 500 <= self.status_code <= 599:
            self.code = "http_5xx_provider_error"
        else:
            self.code = "http_status_error"
        super().__init__(self.code)


class _ATSResponseError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _error_details(exc: Exception) -> tuple[str, dict[str, Any]]:
    """Return stable, sanitized error fields; never persist exception text or body."""
    if isinstance(exc, _ATSHTTPStatusError):
        return exc.code, {
            "outcome": "inconclusive" if exc.status_code == 404 else "provider_error",
            "http_status": exc.status_code,
        }
    if isinstance(exc, _ATSResponseError):
        return exc.code, {"outcome": "invalid_response"}
    if isinstance(exc, socket.gaierror):
        return "dns_resolution_error", {"outcome": "network_error"}
    if isinstance(exc, ssl.SSLError):
        return "tls_error", {"outcome": "network_error"}
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "request_timeout", {"outcome": "network_error"}
    if isinstance(exc, http.client.HTTPException):
        return "http_protocol_error", {"outcome": "network_error"}
    if isinstance(exc, ValueError):
        return "request_rejected", {"outcome": "request_error"}
    if isinstance(exc, OSError):
        return "network_connection_error", {"outcome": "network_error"}
    return "provider_error", {"outcome": "provider_error"}


def _safe_url(url: str) -> tuple[str, str, str, list[str]]:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise ValueError("Only credential-free HTTPS ATS URLs are supported")
    allowed = {"boards-api.greenhouse.io", "api.lever.co"}
    if host not in allowed:
        raise ValueError("URL is not on a supported public ATS host")
    # Resolve and reject non-public destinations before connecting.
    addresses = []
    for result in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        address = ipaddress.ip_address(result[4][0])
        if not address.is_global:
            raise ValueError("ATS host resolved to a non-public address")
        addresses.append(str(address))
    if not addresses:
        raise ValueError("ATS host did not resolve to a public address")
    if parts.port not in (None, 443):
        raise ValueError("Only the standard HTTPS port is supported")
    if host == "boards-api.greenhouse.io" and not re.fullmatch(r"/v1/boards/[A-Za-z0-9_-]{1,100}/jobs/[0-9]+", parts.path):
        raise ValueError("Unsupported Greenhouse API path")
    if host == "api.lever.co" and not re.fullmatch(r"/v0/postings/[A-Za-z0-9_-]{1,100}/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", parts.path):
        raise ValueError("Unsupported Lever API path")
    return host, parts.path, parts.query, list(dict.fromkeys(addresses))


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a validated IP while retaining TLS SNI and hostname checks."""
    def __init__(self, host: str, addresses: list[str], timeout: float):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._addresses = addresses

    def connect(self) -> None:
        last_error: OSError | None = None
        for address in self._addresses:
            try:
                raw = socket.create_connection((address, self.port), self.timeout)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                return
            except (TimeoutError, socket.timeout, ssl.SSLError):
                raise
            except OSError as exc:
                last_error = exc
        raise OSError("Could not connect to a validated ATS address") from last_error


def _request_json(url: str) -> dict[str, Any]:
    host, path, query, addresses = _safe_url(url)
    target = path + ("?" + query if query else "")
    connection = _PinnedHTTPSConnection(host, addresses, timeout=8)
    try:
        connection.request("GET", target, headers={"Accept": "application/json", "User-Agent": "jobpipe/0.3"})
        response = connection.getresponse()
        if response.status != 200:
            raise _ATSHTTPStatusError(response.status)
        if "json" not in response.getheader("Content-Type", "").lower():
            raise _ATSResponseError("invalid_content_type")
        payload = response.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise _ATSResponseError("response_too_large")
        try:
            value = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _ATSResponseError("invalid_json") from exc
        if not isinstance(value, dict):
            raise _ATSResponseError("invalid_payload")
        return value
    finally:
        connection.close()


def _candidate(value: dict[str, Any]) -> dict[str, str] | None:
    url = value.get("apply_url") or value.get("source_url")
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        host, path = (parts.hostname or "").lower(), parts.path.strip("/")
        if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443) or parts.fragment:
            return None
    except ValueError:
        return None
    match = re.fullmatch(r"(?:embed/job_app\?for=)?([^/?#]+)/jobs/(\d+)(?:/.*)?", path)
    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"} and match:
        board, job_id = match.groups()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", board):
            return None
        return {"provider": "greenhouse", "provider_job_id": job_id, "board": board,
                "url": f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}?content=true"}
    match = re.fullmatch(r"([^/]+)/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", path)
    if host == "jobs.lever.co" and match:
        board, job_id = match.groups()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", board):
            return None
        return {"provider": "lever", "provider_job_id": job_id, "board": board,
                "url": f"https://api.lever.co/v0/postings/{board}/{job_id}?mode=json&include=content"}
    return None


def _get_json(url: str, fetcher: Callable[[str], dict[str, Any]] | None) -> dict[str, Any]:
    if fetcher is None:
        return _request_json(url)
    return fetcher(url)


def _configured_employer(provider: str, board: str) -> str | None:
    """Resolve board ownership only from the existing trusted source catalog."""
    from jobpipe.discovery.ingest import resolve_job_sources
    from jobpipe.core.utils import data_dir
    configured = resolve_job_sources(data_dir() / "job_sources.yaml")
    for source in configured.sources:
        token = str(source.board_token or source.account or source.company_slug or "").casefold()
        if source.provider.casefold() == provider.casefold() and token == board.casefold() and source.company:
            return source.company
    return None


def _canonical_import_candidate(discovery_id: int) -> dict[str, str] | None:
    """Resolve canonical ATS identity only when it agrees with an explicit trusted source."""
    from jobpipe.configuration.catalog import source_identity_label
    from jobpipe.discovery.ingest import load_job_sources
    from jobpipe.core.utils import data_dir

    with closing(db.connect(mode="ro")) as conn:
        rows = conn.execute("""SELECT o.source_id,o.document_id,o.facts_json,d.canonical_job_id,
                j.provider AS job_provider,j.external_id AS job_external_id,j.source_id AS job_source_id
            FROM discovered_jobs d
            JOIN jobs j ON j.id=d.canonical_job_id
            JOIN job_observations o ON o.discovery_id=d.id
            WHERE d.id=? AND o.source_type='canonical_import' AND o.private=0
            ORDER BY o.id DESC""", (discovery_id,)).fetchall()
    if not rows:
        return None
    config_path = data_dir() / "job_sources.yaml"
    if not config_path.exists() or config_path.is_symlink():
        return None
    try:
        configured = load_job_sources(config_path)
    except (OSError, ValueError):
        return None
    for row in rows:
        try:
            facts = json.loads(row["facts_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        provider = str(row["job_provider"] or "").casefold()
        external_id = str(row["job_external_id"] or "")
        if provider not in {"greenhouse", "lever"} or facts.get("provider") != provider:
            continue
        if not external_id or str(facts.get("external_id") or "") != external_id:
            continue
        if not row["job_source_id"] or str(row["job_source_id"]).casefold() != str(row["source_id"]).casefold():
            continue
        if str(row["document_id"]) != str(row["canonical_job_id"]):
            continue
        if provider == "greenhouse":
            if not re.fullmatch(r"[0-9]+", external_id):
                continue
        elif not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", external_id):
            continue
        for source in configured:
            if source.provider.casefold() != provider or source_identity_label(source).casefold() != str(row["source_id"]).casefold():
                continue
            # Canonical resolution requires the provider's explicit account token;
            # company_slug fallback is retained only for existing URL resolution.
            token = source.board_token if provider == "greenhouse" else source.account
            token = str(token or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", token):
                continue
            if provider == "greenhouse":
                url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{external_id}?content=true"
            else:
                url = f"https://api.lever.co/v0/postings/{token}/{external_id}?mode=json&include=content"
            return {"provider": provider, "provider_job_id": external_id, "board": token,
                    "url": url, "source_id": str(row["source_id"]),
                    "canonical_job_id": str(row["canonical_job_id"]),
                    "resolution": "trusted_canonical_import_and_source_registry"}
    return None


def _indexed_ats_candidate(discovery_id: int) -> dict[str, str] | None:
    """Resolve a provider-observed identity only with matching configured provenance."""
    from jobpipe.configuration.catalog import source_identity_label
    from jobpipe.discovery.ingest import load_job_sources
    from jobpipe.core.utils import data_dir

    path = data_dir() / "job_sources.yaml"
    if not path.exists() or path.is_symlink():
        return None
    try:
        sources = load_job_sources(path)
    except (OSError, ValueError):
        return None
    with closing(db.connect(mode="ro")) as conn:
        rows = conn.execute("""SELECT o.source_type,o.source_id,o.document_id,o.facts_json,
            j.provider AS job_provider,j.external_id AS job_external_id
            FROM job_observations o JOIN discovered_jobs d ON d.id=o.discovery_id
            LEFT JOIN jobs j ON j.id=d.canonical_job_id
            WHERE o.discovery_id=? AND o.private=0 AND o.authoritative=1
              AND o.source_type IN ('greenhouse','lever')""", (discovery_id,)).fetchall()
        conflicts = {r[0] for r in conn.execute("SELECT value FROM discovery_identity_conflicts WHERE kind='provider'")}
    identities = set()
    for row in rows:
        try:
            facts = json.loads(row["facts_json"])
        except (TypeError, ValueError):
            return None
        if not isinstance(facts, dict):
            return None
        provider, external_id = row["source_type"], str(facts.get("external_id") or "")
        if facts.get("provider") != provider or str(row["document_id"]) != external_id:
            return None
        if row["job_provider"] in {"greenhouse", "lever"} and (row["job_provider"], str(row["job_external_id"])) != (provider, external_id):
            return None
        if f"{provider}:{external_id}" in conflicts:
            return None
        if provider == "greenhouse" and not re.fullmatch(r"[0-9]{1,30}", external_id):
            return None
        if provider == "lever" and not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", external_id):
            return None
        matched = [s for s in sources if s.provider.casefold() == provider
                   and source_identity_label(s).casefold() == row["source_id"].casefold()]
        if len(matched) != 1:
            return None
        token = str((matched[0].board_token if provider == "greenhouse" else matched[0].account) or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", token):
            return None
        identities.add((provider, token, external_id, row["source_id"]))
    if len(identities) != 1:
        return None
    provider, token, external_id, source_id = identities.pop()
    url = (f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{external_id}?content=true"
           if provider == "greenhouse" else f"https://api.lever.co/v0/postings/{token}/{external_id}?mode=json&include=content")
    return {"provider": provider, "provider_job_id": external_id, "board": token, "url": url,
            "source_id": source_id, "resolution": "trusted_indexed_ats_observation"}


def verify_discovery(discovery_id: int, *, dry_run: bool = False,
                     fetcher: Callable[[str], dict[str, Any]] | None = None,
                     include_private: bool = True) -> dict[str, Any]:
    """Check identified authoritative ATS evidence and optionally record it."""
    lead = discovery_index.get_discovery(discovery_id, include_private=include_private)
    if include_private:
        try:
            public_lead = discovery_index.get_discovery(discovery_id, include_private=False)
        except ValueError:
            public_lead = {}
    else:
        public_lead = lead
    candidate = _candidate(lead)
    if candidate is None:
        candidate = _canonical_import_candidate(discovery_id)
    if candidate is None:
        candidate = _indexed_ats_candidate(discovery_id)
    if candidate is None:
        result = {"discovery_id": discovery_id, "status": "unresolved", "candidate_sources": [],
                  "evidence": {"reason": "No direct supported authoritative ATS reference"}}
        if not dry_run:
            _record(result)
        return result
    if dry_run:
        return {"discovery_id": discovery_id, "status": "candidate_match",
                "candidate_sources": [candidate], "authoritative_source": None,
                "evidence": {"reason": "Dry run preview only; no network request or state change was made"}}
    try:
        item = _get_json(candidate["url"], fetcher)
        if not isinstance(item, dict):
            raise _ATSResponseError("invalid_payload")
        returned_id = str(item.get("id") or "")
        if returned_id != candidate["provider_job_id"]:
            raise _ATSResponseError("provider_identity_mismatch")
        # Both public ATS lookups return a single posting object. A 404/absence is
        # not translated to closed: only explicit provider closure can do that.
        explicit_status = str(item.get("status") or item.get("state") or "").casefold()
        explicitly_closed = item.get("active") is False or explicit_status in {"closed", "archived", "inactive"}
        active = not explicitly_closed
        title = item.get("title") or item.get("text")
        if active and (not isinstance(title, str) or not title.strip()):
            raise _ATSResponseError("invalid_posting")
        company = _configured_employer(candidate["provider"], candidate["board"])
        reported_company = item.get("companyName") or item.get("company")
        description = item.get("content") or item.get("descriptionPlain") or item.get("description") or ""
        if candidate["provider"] == "greenhouse":
            from jobpipe.discovery.providers.greenhouse import _clean_text
            description = _clean_text(str(description))
        elif isinstance(description, dict):
            from jobpipe.discovery.providers.lever import _build_description
            description = _build_description(description)
        else:
            from jobpipe.discovery.providers.lever import _strip_html
            description = _strip_html(str(description))
        categories = item.get("categories") or {}
        location = (item.get("location") or {}).get("name") if isinstance(item.get("location"), dict) else categories.get("location")
        remote_type = item.get("workplaceType") or item.get("remote_type")
        if not remote_type:
            place = str(location or "").casefold()
            remote_type = "remote" if "remote" in place else "hybrid" if "hybrid" in place else None
        facts = {"provider": candidate["provider"], "external_id": candidate["provider_job_id"],
                 "title": title, "company": company,
                 "location": location, "remote_type": remote_type,
                 "remote": True if str(remote_type or "").casefold() == "remote" else False if str(remote_type or "").casefold() in {"hybrid", "onsite", "on-site"} else None,
                 "employment_type": categories.get("commitment"),
                 "salary_text": item.get("salaryRange") or item.get("salaryDescription"),
                 "description": description, "source_url": item.get("absolute_url") or item.get("hostedUrl") or public_lead.get("source_url"),
                 "apply_url": item.get("absolute_url") or item.get("applyUrl") or public_lead.get("apply_url")}
        if not company:
            result = {"discovery_id": discovery_id, "status": "candidate_match", "candidate_sources": [candidate],
                      "authoritative_source": {k: candidate[k] for k in ("provider", "provider_job_id", "board")},
                      "evidence": {"reason": "Posting exists on supported ATS, but employer-to-board association is unconfirmed"}}
            if not dry_run:
                _record(result)
            return result
        if reported_company and re.sub(r"[^a-z0-9]", "", str(reported_company).casefold()) != re.sub(r"[^a-z0-9]", "", company.casefold()):
            result = {"discovery_id": discovery_id, "status": "candidate_match", "candidate_sources": [candidate],
                      "authoritative_source": {k: candidate[k] for k in ("provider", "provider_job_id", "board")},
                      "evidence": {"reason": "ATS-reported employer conflicts with the configured board association"}}
            if not dry_run:
                _record(result)
            return result
        facts["availability"] = "open" if active else "closed"
        from jobpipe.assessment.job_requirements import extract_job_requirements
        requirements = extract_job_requirements(facts)
        result = {"discovery_id": discovery_id, "status": "verified_active" if active else "verified_closed",
                  "candidate_sources": [candidate], "authoritative_source": {k: candidate[k] for k in ("provider", "provider_job_id", "board")},
                  "facts": {k: v for k, v in facts.items() if v not in (None, "")},
                  "requirements": {"required_skills": requirements.required_skills,
                                   "preferred_skills": requirements.preferred_skills,
                                   "experience": requirements.experience,
                                   "responsibilities": requirements.responsibilities},
                  "field_provenance": {k: candidate["provider"] for k, v in facts.items() if v not in (None, "")},
                  "evidence": {"method": "authoritative_single_posting_lookup", "provider_response": "posting object",
                               "explicit_availability": explicit_status or ("active=false" if explicitly_closed else "current posting endpoint returned posting")},
                  "verified_at": now_iso(), "stale_after": (datetime.now(timezone.utc) + timedelta(days=STALE_DAYS)).isoformat()}
        if not dry_run:
            _record(result)
        return result
    except Exception as exc:
        error_code, error_evidence = _error_details(exc)
        result = {"discovery_id": discovery_id, "status": "verification_error", "candidate_sources": [candidate],
                  "evidence": error_evidence, "error_code": error_code}
        if not dry_run:
            _record(result)
        return result


def _record(result: dict[str, Any]) -> None:
    attempted_at = now_iso()
    verified_at = result.get("verified_at") if result.get("status") in {"verified_active", "verified_closed"} else None
    timestamp = verified_at or attempted_at
    stale = result.get("stale_after") or (datetime.now(timezone.utc) + timedelta(days=STALE_DAYS)).isoformat()
    with closing(db.connect(mode="rw")) as conn, conn:
        if result.get("status") in {"verified_active", "verified_closed"}:
            facts = dict(result.get("facts") or {})
            if facts:
                provider = facts.get("provider")
                board = (result.get("authoritative_source") or {}).get("board")
                resolved_id, _ = discovery_index.add_observation(
                    conn, facts, source_type="authoritative_verification",
                    source_id=f"{provider}:{board}", document_id=str(facts.get("external_id")),
                    authoritative=True, outcome="accepted" if facts.get("availability") == "open" else None,
                    target_discovery_id=int(result["discovery_id"]))
                result["discovery_id"] = resolved_id
                linked = conn.execute("SELECT canonical_job_id FROM discovered_jobs WHERE id=?",
                                      (int(result["discovery_id"]),)).fetchone()
                canonical_id = linked[0] if linked else None
                if canonical_id:
                    canonical = conn.execute("SELECT provider,external_id FROM jobs WHERE id=?", (canonical_id,)).fetchone()
                    if not canonical or (canonical["provider"] != "manual" and
                        (canonical["provider"], canonical["external_id"]) != (provider, str(facts.get("external_id")))):
                        raise ValueError("Verified provider identity conflicts with the linked canonical job")
                    updates = {key: facts[key] for key in (
                        "title", "company", "location", "remote_type", "employment_type", "salary_text",
                        "description", "source_url", "apply_url", "posted_at") if facts.get(key) not in (None, "")}
                    if facts.get("remote") is not None:
                        updates["remote"] = int(bool(facts["remote"]))
                    if updates:
                        assignments = ",".join(f"{key}=?" for key in updates)
                        conn.execute(f"UPDATE jobs SET {assignments},updated_at=? WHERE id=?",
                                     (*updates.values(), timestamp, canonical_id))
        conn.execute("""INSERT INTO discovery_verification_attempts
            (discovery_id,attempted_at,status,candidate_sources_json,authoritative_source_json,evidence_json,error_code,stale_after,verified_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (result["discovery_id"], attempted_at, result["status"],
            json.dumps(result.get("candidate_sources", []), sort_keys=True),
            json.dumps(result.get("authoritative_source"), sort_keys=True) if result.get("authoritative_source") else None,
            json.dumps({"facts": result.get("facts", {}), "requirements": result.get("requirements", {}),
                        "field_provenance": result.get("field_provenance", {}), **result.get("evidence", {})}, sort_keys=True),
            result.get("error_code"), stale, verified_at))


def status(discovery_id: int) -> dict[str, Any]:
    """Return latest verification evidence and its current staleness state."""
    with closing(db.connect(mode="ro")) as conn:
        discovery_id = discovery_index.resolve_id(conn, discovery_id, include_private=True)
        rows = conn.execute("SELECT * FROM discovery_verification_attempts WHERE discovery_id=? ORDER BY id DESC", (discovery_id,)).fetchall()
    if not rows:
        return {"discovery_id": discovery_id, "status": "unverified", "attempts": []}
    attempts = [dict(r) | {"last_attempted_at": r["attempted_at"],
                           "candidate_sources": json.loads(r["candidate_sources_json"]),
                           "authoritative_source": json.loads(r["authoritative_source_json"]) if r["authoritative_source_json"] else None,
                           "evidence": json.loads(r["evidence_json"])} for r in rows]
    current = dict(attempts[0])
    last_verified = next((row for row in attempts if row.get("verified_at")), None)
    current["last_attempted_at"] = current["attempted_at"]
    current["verified_at"] = last_verified.get("verified_at") if last_verified else None
    if last_verified:
        current["verified_status"] = last_verified["status"]
        current["verified_stale_after"] = last_verified["stale_after"]
    try:
        stale = (datetime.fromisoformat(current["verified_stale_after"]) <= datetime.now(timezone.utc)
                 if last_verified else False)
    except ValueError:
        stale = True
    current["stale"] = stale
    current["attempts"] = attempts
    return current


def batch(limit: int = 20, offset: int = 0, *, dry_run: bool = False,
          deadline_seconds: int = 60) -> dict[str, Any]:
    """Verify a bounded page of discoveries within one wall-clock deadline."""
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000 or not 1 <= deadline_seconds <= 120:
        raise ValueError("limit must be 1..100, offset 0..10000, and deadline 1..120 seconds")
    # Snapshot IDs before processing; stable ID ordering prevents changing status
    # from shifting the candidate window during a resumable batch.
    with closing(db.connect(mode="ro")) as conn:
        rows = conn.execute("SELECT id FROM discovered_jobs WHERE id>? AND id NOT IN (SELECT old_id FROM discovery_redirects) ORDER BY id LIMIT ?", (offset, limit)).fetchall()
    started = time.monotonic()
    items = []
    last_id = offset
    deadline_exceeded = False
    for row in rows:
        if time.monotonic() - started >= deadline_seconds:
            deadline_exceeded = True
            break
        last_id = int(row[0])
        current = status(last_id)
        if not dry_run and current["status"] in {"verified_active", "verified_closed"} and not current.get("stale"):
            items.append({"discovery_id": last_id, "status": current["status"], "reused": True,
                          "verified_at": current.get("verified_at")})
            continue
        items.append(verify_discovery(last_id, dry_run=dry_run))
    return {"items": items, "total": len(items), "next_cursor": last_id if rows else None,
            "deadline_exceeded": deadline_exceeded}


def evidence(discovery_id: int) -> dict[str, Any]:
    """Return retained authoritative attempts for one discovery record."""
    value = status(discovery_id)
    return {"discovery_id": discovery_id, "attempts": value.get("attempts", [])}


def evaluate(discovery_id: int, *, profile: SearchProfile | None = None, include_fit: bool = True) -> dict[str, Any]:
    """Combine verification evidence, fit, eligibility, and readiness for review."""
    """Run the established eligibility, scoring and readiness services on evidence."""
    from jobpipe.assessment.context import scoring_job, selected_profile
    from jobpipe.preparation.readiness import get_application_readiness
    from jobpipe.assessment.eligibility import assess_eligibility, load_applicant
    from jobpipe.assessment.job_requirements import extract_job_requirements

    # Public lookup is deliberate: evaluation never grants access to Gmail-only
    # lead text. Authoritative observations are public and independently sourced.
    current = status(discovery_id)
    try:
        lead = discovery_index.get_discovery(discovery_id, include_private=False)
    except ValueError:
        return {"discovery_id": discovery_id, "title": None, "employer": None,
                "verification_status": current.get("status", "unverified"),
                "verification_stale": current.get("stale", False), "authoritative_source": None,
                "location": None, "remote_type": None,
                "requirements": {"required": [], "preferred": [], "experience": [],
                                 "missing": ["Public discovery evidence is unavailable"]},
                "eligibility": None, "fit": None,
                "application_readiness": {"job_id": None, "submission_readiness": "blocked",
                    "next_action": "inspect_discovery_with_inbox_read_permission"},
                "ready_for_human_review": False, "application_url": None,
                "next_action": "inspect_discovery_with_inbox_read_permission", "canonical_job_id": None}
    evidence_blob = current.get("evidence") or {}
    facts = evidence_blob.get("facts") or {}
    active = current.get("status") == "verified_active" and not current.get("stale", False)
    job = dict(lead)
    job.update(facts)
    for key in ("title", "company", "description", "source_url"):
        job.setdefault(key, "")
    requirements = extract_job_requirements(job)
    missing_requirements = []
    if not str(job.get("description") or "").strip():
        missing_requirements.append("Authoritative job description")
    if not requirements.required_skills and not requirements.preferred_skills and not requirements.experience:
        missing_requirements.append("Explicit required qualifications")

    eligibility_result: dict[str, Any] | None = None
    fit: dict[str, Any] | None = None
    if active:
        applicant, raw = load_applicant()
        profile = profile or selected_profile()
        assessment = assess_eligibility(job, applicant, profile, raw)
        eligibility_result = assessment.model_dump()
        # Missing employer evidence cannot be interpreted as a pass, even if
        # the existing constraint checks found no explicit contradiction.
        if missing_requirements and eligibility_result["status"] == "eligible":
            eligibility_result["status"] = "needs_review"
            eligibility_result["missing_employer_information"] = list(dict.fromkeys(
                [*eligibility_result["missing_employer_information"], *missing_requirements]))
            eligibility_result["recommended_next_action"] = "Clarify the missing authoritative job requirements before asserting eligibility."
        if include_fit:
            from jobpipe.assessment.learning import load_learned_weights
            from jobpipe.assessment.score import score_job_fit_v1
            canonical = lead.get("canonical_job_id")
            scoring = scoring_job(db.get_job(canonical)) if canonical else {
                **job, "primary_role_family": lead.get("role_family"), "canonical_seniority": lead.get("seniority")}
            score, notes = score_job_fit_v1(scoring, learned_weights=load_learned_weights(), profile=profile)
            fit = {"score": score, "notes": notes, "method": "canonical_jobpipe_scorer"}

    canonical_id = lead.get("canonical_job_id")
    if active and canonical_id:
        readiness = get_application_readiness(int(canonical_id))
        # Readiness uses the existing canonical service; eligibility in this
        # evaluation remains tied to the current authoritative posting facts.
        if eligibility_result and eligibility_result["status"] != "eligible":
            readiness = dict(readiness)
            readiness.update(submission_readiness="blocked", next_action="resolve_eligibility_before_preparing")
    else:
        readiness = {"job_id": canonical_id, "submission_readiness": "blocked",
                     "package_status": "not_prepared", "missing_facts": [], "conflicting_facts": [],
                     "employer_uncertainties": missing_requirements,
                     "next_action": "promote_discovery" if active else "verify_current_authoritative_posting"}
    ready = bool(active and eligibility_result and eligibility_result["status"] == "eligible"
                 and readiness.get("submission_readiness") == "ready_for_human_review")
    next_action = "human_review" if ready else (
        eligibility_result.get("recommended_next_action") if eligibility_result and eligibility_result["status"] != "eligible"
        else readiness.get("next_action") or "review_authoritative_evidence")
    return {"discovery_id": discovery_id, "title": job.get("title"), "employer": job.get("company"),
            "verification_status": current.get("status", "unverified"), "verification_stale": current.get("stale", False),
            "verified_at": current.get("verified_at"),
            "authoritative_source": current.get("authoritative_source"), "location": job.get("location"),
            "remote_type": job.get("remote_type"), "requirements": {
                "required": requirements.required_skills, "preferred": requirements.preferred_skills,
                "experience": requirements.experience, "missing": missing_requirements},
            "eligibility": eligibility_result, "fit": fit, "application_readiness": readiness,
            "ready_for_human_review": ready, "application_url": facts.get("apply_url") if active else None,
            "next_action": next_action, "canonical_job_id": canonical_id}


def shortlist(limit: int = 20, offset: int = 0, eligibility_status: str = "all") -> dict[str, Any]:
    """Compatible public review endpoint, using the shared global fit ordering."""
    from jobpipe.workflows.shortlist import search
    result = search(view="all", min_fit=0, max_risk=100, limit=limit, offset=offset,
                    eligibility_status=eligibility_status)
    items = []
    for item in result["items"]:
        evaluated = evaluate(item["discovery_id"])
        items.append({**item, **evaluated, "fit": item["fit"], "application_url": item["application_url"],
                      "next_action": evaluated["next_action"] if evaluated["verification_status"] == "verified_active" else item["next_action"]})
    result["items"] = items
    return result
