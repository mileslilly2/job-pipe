"""Persistent discovery observations. This module never creates applications implicitly."""
from __future__ import annotations

from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import hashlib
import json
import re
import sqlite3
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from jobpipe.assessment.classification import classify_job as classify_canonical_job
from jobpipe.core.persistence.database import connect
from jobpipe.core.persistence.schema import DISCOVERY_SCHEMA
from jobpipe.core.errors import ServiceError
from jobpipe.core.utils import dump_json, now_iso
from jobpipe.discovery.availability import STATUS_SQL
from jobpipe.discovery import dedup as _dedup



def _manual_external_id(data: dict[str, Any]) -> str:
    """Build the historical stable fallback identity for manual job imports."""
    blob = "|".join(str(part or "").strip().lower() for part in (
        data.get("source_url"), data.get("title"), data.get("company"),
        data.get("location"), data.get("description"), data.get("raw_text"),
    ))
    return f"manual:{hashlib.sha1(blob.encode('utf-8')).hexdigest()[:16]}"



def insert_job(data: dict[str, Any], review_status: str | None = None, *, connection: sqlite3.Connection | None = None) -> int:
    """Synchronize one canonical job, tracker row, and discovery observation.

    Args:
        data: Canonical posting fields and optional source/destination evidence.
            ``application_url_unknown`` suppresses the legacy source-URL fallback;
            an empty candidate destination then preserves any matched job's route.
        review_status: Optional initial review state; existing lifecycle state wins
            during an exact or conflict-free identity reuse.
        connection: Optional caller-owned transaction connection.
    Returns:
        Stable canonical job ID, reusing a unique exact identity when available.

    Walkthrough:
        1. Preserve explicit route unknowns instead of copying a posting URL into
           the application destination field.
        2. Resolve exact or existing conflict-free identity before persistence.
        3. Write the canonical job and its discovery observation together.
    """
    timestamp = now_iso()
    provider = str(data.get("provider") or "manual")
    external_id = str(data.get("external_id") or data.get("source_url") or _manual_external_id(data))
    discovered_at = str(data.get("discovered_at") or timestamp)
    remote = data.get("remote")
    if remote is None:
        remote = str(data.get("remote_type") or "").lower() == "remote"
    # 1. A review URL is not an application route when extraction marked it unknown.
    apply_url = str(data.get("apply_url") or (
        "" if data.get("application_url_unknown", data.get("application_destination_unknown"))
        else data.get("source_url") or ""))
    status = review_status or data.get("status") or ("saved" if provider == "manual" else "new")
    payload = {
        "provider": provider,
        "external_id": external_id,
        "source_id": data.get("source_id"),
        "source_url": data.get("source_url", ""),
        "title": data.get("title", ""),
        "company": data.get("company", ""),
        "location": data.get("location", ""),
        "remote": 1 if remote else 0,
        "apply_url": apply_url,
        "posted_at": data.get("posted_at", ""),
        "discovered_at": discovered_at,
        "fit_score": data.get("fit_score"),
        "status": status,
        "remote_type": data.get("remote_type", ""),
        "employment_type": data.get("employment_type", ""),
        "salary_text": data.get("salary_text", ""),
        "description": data.get("description", ""),
        "raw_text": data.get("raw_text", ""),
        "created_at": timestamp,
        "updated_at": timestamp,
    }
    with nullcontext(connection) if connection is not None else closing(connect()) as conn:
        if connection is None:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                return insert_job(data, review_status, connection=conn)
        exact = conn.execute("SELECT id FROM jobs WHERE provider=? AND external_id=?", (provider, external_id)).fetchone()
        reused = existing_job_for_import(conn, data) if exact is None else None
        if reused is not None:
            original = conn.execute("SELECT provider,external_id FROM jobs WHERE id=?", (reused,)).fetchone()
            payload.update(provider=original[0], external_id=original[1])
        cur = conn.execute(
            """
            INSERT INTO jobs (
                provider, external_id, source_id, source_url, title, company, location, remote, apply_url,
                posted_at, discovered_at, fit_score, status, remote_type, employment_type,
                salary_text, description, raw_text, created_at, updated_at
            ) VALUES (
                :provider, :external_id, :source_id, :source_url, :title, :company, :location, :remote, :apply_url,
                :posted_at, :discovered_at, :fit_score, :status, :remote_type, :employment_type,
                :salary_text, :description, :raw_text, :created_at, :updated_at
            )
            ON CONFLICT(provider, external_id) DO UPDATE SET
                source_id = COALESCE(jobs.source_id, excluded.source_id),
                source_url = CASE WHEN excluded.source_url = '' THEN jobs.source_url ELSE excluded.source_url END,
                title = CASE WHEN excluded.title = '' THEN jobs.title ELSE excluded.title END,
                company = CASE WHEN excluded.company = '' THEN jobs.company ELSE excluded.company END,
                location = CASE WHEN excluded.location = '' THEN jobs.location ELSE excluded.location END,
                remote = excluded.remote,
                apply_url = CASE WHEN excluded.apply_url = '' THEN jobs.apply_url ELSE excluded.apply_url END,
                posted_at = CASE WHEN excluded.posted_at = '' THEN jobs.posted_at ELSE excluded.posted_at END,
                discovered_at = CASE WHEN jobs.discovered_at IS NULL OR jobs.discovered_at = '' THEN excluded.discovered_at ELSE jobs.discovered_at END,
                fit_score = excluded.fit_score,
                status = CASE WHEN jobs.status IN ('', 'new') THEN excluded.status ELSE jobs.status END,
                remote_type = CASE WHEN excluded.remote_type = '' THEN jobs.remote_type ELSE excluded.remote_type END,
                employment_type = CASE WHEN excluded.employment_type = '' THEN jobs.employment_type ELSE excluded.employment_type END,
                salary_text = CASE WHEN excluded.salary_text = '' THEN jobs.salary_text ELSE excluded.salary_text END,
                description = CASE WHEN excluded.description = '' THEN jobs.description ELSE excluded.description END,
                raw_text = CASE WHEN excluded.raw_text = '' THEN jobs.raw_text ELSE excluded.raw_text END,
                updated_at = excluded.updated_at
            """,
            payload,
        )
        row = conn.execute(
            "SELECT id FROM jobs WHERE provider = ? AND external_id = ?",
            (payload["provider"], payload["external_id"]),
        ).fetchone()
        job_id = int(row["id"] if row else cur.lastrowid)
        conn.execute(
            """
            INSERT INTO applications (job_id, status, created_at, updated_at)
            VALUES (?, 'saved', ?, ?)
            ON CONFLICT(job_id) DO NOTHING
            """,
            (job_id, timestamp, timestamp),
        )
        existing = conn.execute("SELECT * FROM job_classifications WHERE job_id=?", (job_id,)).fetchone()
        if existing is None or existing["provenance"] != "manual":
            merged = dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
            upsert_classification(job_id, classify_canonical_job(merged), connection=conn)
        canonical = dict(conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        facts = canonical_facts(canonical | {key: data[key] for key in
            ("source_updated_at", "expires_at", "requirements") if key in data})
        previous_source = conn.execute("""SELECT source_id FROM job_observations
            WHERE source_type='canonical_import' AND document_id=? LIMIT 1""", (str(job_id),)).fetchone()
        add_observation(conn, facts, source_type="canonical_import",
                        source_id=previous_source[0] if previous_source else _canonical_source(canonical),
                        document_id=str(job_id), canonical_job_id=job_id)
        if reused is not None:
            add_observation(conn, canonical_facts(data), source_type="manual_import" if provider == "manual" else "canonical_import",
                source_id=data.get("source_id") or "manual:url", document_id=f"{provider}:{external_id}", canonical_job_id=job_id)
    return job_id

def update_job(job_id: int, data: dict[str, Any]) -> None:
    """Update a canonical posting and refresh its discovery observation."""
    data = dict(data)
    data["id"] = job_id
    data["updated_at"] = now_iso()
    assignments = ", ".join(f"{key} = :{key}" for key in data if key != "id")
    with connect() as conn:
        conn.execute(f"UPDATE jobs SET {assignments} WHERE id = :id", data)
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row:
            canonical = dict(row)
            facts = canonical_facts(canonical)
            add_observation(conn, facts, source_type="canonical_import", source_id=_canonical_source(canonical), document_id=str(job_id), canonical_job_id=job_id)

def upsert_classification(job_id: int, classification: Any, provenance: str = "deterministic", *, connection: sqlite3.Connection | None = None) -> None:
    """Persist deterministic or manual classification and refresh its index."""
    with nullcontext(connection) if connection is not None else closing(connect()) as conn:
        if connection is None:
            with conn:
                return upsert_classification(job_id, classification, provenance, connection=conn)
        conn.execute("""INSERT INTO job_classifications (job_id, primary_role_family, secondary_role_families_json, seniority, role_evidence_json, seniority_evidence_json, provenance, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(job_id) DO UPDATE SET primary_role_family=excluded.primary_role_family, secondary_role_families_json=excluded.secondary_role_families_json, seniority=excluded.seniority, role_evidence_json=excluded.role_evidence_json, seniority_evidence_json=excluded.seniority_evidence_json, provenance=excluded.provenance, updated_at=excluded.updated_at""", (job_id, classification.primary_role_family, dump_json(list(classification.secondary_role_families)), classification.seniority, dump_json(list(classification.role_evidence)), dump_json(list(classification.seniority_evidence)), provenance, now_iso()))
        indexed = conn.execute("SELECT id FROM discovered_jobs WHERE canonical_job_id=?", (job_id,)).fetchone()
        if indexed:
            refresh_projection(conn, indexed[0])

def normalize_url(url: str | None) -> str | None:
    """Remove only well-known tracking parameters; preserve identity-bearing components."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        if (parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password
                or any(ch.isspace() or ord(ch) < 33 for ch in parts.netloc)):
            return None
        _ = parts.port
        tracking_keys = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id"}
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in tracking_keys]
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(query, doseq=True), parts.fragment))
    except ValueError:
        return None


def _posting_url(url: str | None) -> str | None:
    """Canonicalize known ATS posting routes while retaining unknown URL semantics."""
    normalized = normalize_url(url)
    if not normalized:
        return None
    parts = urlsplit(normalized)
    host = parts.hostname
    if parts.port not in (None, 443) or parts.scheme != "https":
        return normalized
    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"}:
        match = re.fullmatch(r"/([\w-]+)/jobs/(\d+)/?", parts.path, re.ASCII)
        if match:
            board, posting = match.groups()
            return f"https://boards.greenhouse.io/{board}/jobs/{posting}"
        if parts.path.rstrip("/") == "/embed/job_app":
            query = dict(parse_qsl(parts.query))
            board, posting = query.get("for", ""), query.get("token", "")
            if re.fullmatch(r"[a-zA-Z0-9_-]+", board) and posting.isascii() and posting.isdecimal():
                return f"https://boards.greenhouse.io/{board}/jobs/{posting}"
    if host in {"jobs.lever.co", "jobs.eu.lever.co"}:
        match = re.fullmatch(r"/([a-zA-Z0-9_-]+)/([0-9a-fA-F-]{36})(?:/apply)?/?", parts.path)
        if match:
            board, posting = match.groups()
            if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", posting.lower()):
                return f"https://{host}/{board}/{posting.lower()}"
    return normalized


def _shared_endpoint(url: str) -> bool:
    """Identify common board-wide routes that carry no posting discriminator."""
    parts = urlsplit(url)
    return not parts.query and parts.path.rstrip("/").lower() in {"", "/apply", "/application", "/jobs", "/careers"}


def flag_ambiguous_posting_url(conn: sqlite3.Connection, url: str) -> None:
    """Quarantine a URL shared by multiple positions inside the caller's transaction.

    Existing discovery and application records remain intact; future URL-only
    matches cannot use this ambiguous key until it is explicitly resolved.

    Args:
        conn: Caller-owned SQLite transaction.
        url: The shared posting URL whose identity must be quarantined.
    """
    key = _posting_url(url)
    if key:
        conn.execute("INSERT OR IGNORE INTO discovery_identity_conflicts(kind,value) VALUES('posting_url',?)", (key,))
        conn.execute("DELETE FROM discovery_identities WHERE kind='posting_url' AND value=?", (key,))


def _identity_urls(facts: dict[str, Any]) -> set[str]:
    """Collect posting identities, avoiding generic shared application forms.

    An alternate application URL can identify a posting unless it is a
    common board-wide endpoint. Both original URLs remain available as evidence.
    """
    source = _posting_url(facts.get("source_url"))
    apply = _posting_url(facts.get("apply_url"))
    if source and apply and apply != source:
        if _shared_endpoint(apply):
            return {source}
    return {url for url in (source, apply) if url}


def _identity(provider: str | None, external_id: str | None) -> str | None:
    if provider in {"greenhouse", "lever"} and external_id:
        return f"{provider}:{external_id}"
    return None


def best_application_url(facts: dict[str, Any]) -> str | None:
    """Return an application URL, or a source fallback when its use is permitted."""
    return normalize_url(facts.get("apply_url")) or (None if facts.get("application_url_unknown", facts.get("application_destination_unknown")) else normalize_url(facts.get("source_url")))


def _alert_identity(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in {"www.linkedin.com", "linkedin.com"}:
        import re
        match = re.search(r"/jobs/view/(?:[^/?]*-)?(\d+)(?:/|$)", parts.path)
        return "linkedin:" + match.group(1) if match else None
    return None


def canonical_facts(job: dict[str, Any]) -> dict[str, Any]:
    """Project canonical job fields into the discovery evidence vocabulary."""
    fields = ("provider", "external_id", "title", "company", "location", "remote_type", "employment_type", "salary_text", "description", "source_url", "apply_url", "posted_at", "discovered_at", "source_updated_at", "expires_at", "availability", "requirements")
    facts = {key: job.get(key) for key in fields}
    if job.get("provider") == "greenhouse" and "source_updated_at" not in job:
        # v0.5.1 canonical rows used posted_at for the board update time.
        facts["source_updated_at"] = facts.pop("posted_at", None)
    remote_text = " ".join(str(job.get(key) or "") for key in ("location", "remote_type")).lower()
    workplace = str(job.get("remote_type") or "").lower()
    if workplace in {"onsite", "on-site", "hybrid"}:
        facts["remote"] = False
    elif job.get("remote") == 1 or "remote" in remote_text:
        facts["remote"] = True
    return facts


def _canonical_source(job: dict[str, Any]) -> str:
    """Return source provenance for both new manual imports and legacy jobs."""
    if job.get("source_id"):
        return job["source_id"]
    if job.get("provider") == "manual":
        return "manual:url" if normalize_url(job.get("source_url")) else "manual:text"
    return "canonical:unattributed"


def missing_fields(facts: dict[str, Any]) -> list[str]:
    """List required discovery facts that are blank, including a usable URL."""
    return [key for key in ("title", "company", "location", "description") if not str(facts.get(key) or "").strip()] + (
        [] if best_application_url(facts) else ["application_url"])


def has_application_history(conn: sqlite3.Connection, job_id: int) -> bool:
    """Distinguish generated saved rows from user/application history."""
    if conn.execute("""SELECT 1 FROM applications WHERE job_id=? AND
        (status!='saved' OR coalesce(notes,'')!='' OR applied_at IS NOT NULL OR followup_at IS NOT NULL)""", (job_id,)).fetchone():
        return True
    if conn.execute("SELECT 1 FROM jobs WHERE id=? AND status NOT IN ('new','saved','')", (job_id,)).fetchone():
        return True
    for table in ('feedback', 'application_packets', 'application_execution_sessions'):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            if conn.execute(f"SELECT 1 FROM {table} WHERE job_id=? LIMIT 1", (job_id,)).fetchone():
                return True
    return False


def member_job_ids(conn: sqlite3.Connection, discovery_id: int) -> list[int]:
    """Return sorted canonical jobs represented by this discovery identity."""
    return [int(r[0]) for r in conn.execute("""SELECT job_id FROM discovery_job_members WHERE discovery_id=?
        UNION SELECT canonical_job_id FROM discovered_jobs WHERE id=? AND canonical_job_id IS NOT NULL
        ORDER BY 1""", (discovery_id, discovery_id))]


def resolve_id(conn: sqlite3.Connection, discovery_id: int, *, include_private: bool = False) -> int:
    """Follow an authorized redirect, leaving hidden private redirects opaque."""
    row = conn.execute("SELECT discovery_id FROM discovery_redirects WHERE old_id=? AND (private=0 OR ?=1)",
                       (discovery_id, int(include_private))).fetchone()
    return int(row[0]) if row else discovery_id


def existing_job_for_import(conn: sqlite3.Connection, facts: dict[str, Any]) -> int | None:
    """Reuse a canonical job before an importer can create a second tracker row."""
    if str(facts.get("provider") or "manual") == "manual" and not normalize_url(facts.get("source_url")):
        # Text-only jobs may share a generic form URL; it is not a posting identity.
        return None
    # Step 1: Establish provider identity and inspect only conflict-free normalized URLs.
    ids: set[int] = set()
    provider_key = _identity(facts.get("provider"), facts.get("external_id"))
    keys = [("posting_url", url) for url in sorted(_identity_urls(facts))]
    if provider_key:
        keys.append(("provider", provider_key))
    for kind, value in keys:
        if conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind=? AND value=?", (kind, value)).fetchone():
            continue
        rows = conn.execute("""SELECT d.id,d.canonical_job_id FROM discovery_identities i
            JOIN discovered_jobs d ON d.id=i.discovery_id
            JOIN discovery_public p ON p.discovery_id=d.id
            WHERE i.kind=? AND i.value=? AND d.canonical_job_id IS NOT NULL""", (kind, value))
        for row in rows:
            known = [r[0] for r in conn.execute("SELECT value FROM discovery_identities WHERE kind='provider' AND discovery_id=?", (row[0],))]
            if provider_key and any(k != provider_key and
                                    (k.partition(':')[0] == provider_key.partition(':')[0] or _shared_endpoint(value))
                                    for k in known):
                continue
            ids.add(int(row[1]))
    # Step 2: Reuse only a unique match; ambiguity must not merge unrelated applications.
    return next(iter(ids)) if len(ids) == 1 else None


def _duplicate(conn: sqlite3.Connection, left: int, right: int, evidence: str, private: bool) -> None:
    """Record an unordered duplicate pair without downgrading public evidence."""
    if left != right:
        a, b = sorted((left, right))
        conn.execute("""INSERT INTO discovery_duplicates(left_id,right_id,evidence,private) VALUES(?,?,?,?)
            ON CONFLICT(left_id,right_id) DO UPDATE SET evidence=CASE
                WHEN discovery_duplicates.private=0 AND excluded.private=1 THEN discovery_duplicates.evidence
                WHEN discovery_duplicates.private=excluded.private AND instr(discovery_duplicates.evidence,'conflict')>0
                    THEN discovery_duplicates.evidence ELSE excluded.evidence END,
            private=min(discovery_duplicates.private,excluded.private)""", (a, b, evidence, int(private)))


def add_observation(conn: sqlite3.Connection, facts: dict[str, Any], *, source_type: str,
                    source_id: str, document_id: str, private: bool = False,
                    authoritative: bool = False, outcome: str | None = None,
                    reasons: list[str] | None = None, canonical_job_id: int | None = None,
                    observed_at: str | None = None, target_discovery_id: int | None = None,
                    use_url_identity: bool = True) -> tuple[int, bool]:
    """Add a source observation in the caller's transaction.

    Provider and posting URL keys can attach observations to a stable
    discovery. A private observation can match public evidence without
    contributing to the public projection. Description revisions append
    evidence, while exact reobservations refresh the prior row. Return the
    retained discovery ID and whether a new observation row was inserted.
    Set ``use_url_identity`` false for a page containing multiple positions;
    its URL remains evidence but cannot identify a particular position.
    """
    seen_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    observed_at = observed_at or seen_at
    facts = {k: v for k, v in facts.items() if v is not None and v != ""}
    trusted = authoritative or source_type == "canonical_import"
    provider_key = _identity(facts.get("provider"), facts.get("external_id")) if trusted else None
    # An extracted application destination is observed, not verified, and
    # cannot safely identify a position across channels.
    identity_facts = {"source_url": facts.get("source_url")} if source_type == "external_structured" else facts
    urls = sorted(_identity_urls(identity_facts)) if use_url_identity else []
    # Keep a structured posting URL as observation evidence even when no
    # application destination is known, enabling later exact cross-channel matches.
    url = _posting_url(facts.get("source_url") if source_type == "external_structured" else best_application_url(facts))
    if source_type == "canonical_import" and not provider_key and not normalize_url(facts.get("source_url")):
        urls = []
    alert_key = _alert_identity(url) if private else None
    # 1. Collect strong identities and preserve explicit canonical links.
    ids: set[int] = set()
    conflicts: set[int] = set()
    anchor_id = None
    if target_discovery_id is not None:
        target_discovery_id = resolve_id(conn, target_discovery_id, include_private=private or authoritative)
        if not conn.execute("SELECT 1 FROM discovered_jobs WHERE id=?", (target_discovery_id,)).fetchone():
            raise ValueError("Target discovery does not exist")
        ids.add(target_discovery_id)
        anchor_id = target_discovery_id
    if canonical_job_id is not None:
        row = conn.execute("""SELECT discovery_id FROM discovery_job_members WHERE job_id=?
            UNION SELECT id FROM discovered_jobs WHERE canonical_job_id=?""", (canonical_job_id, canonical_job_id)).fetchone()
        if row:
            ids.add(row[0])
            anchor_id = row[0]
    for kind, value in [("provider", provider_key), ("alert_posting", alert_key), *[("posting_url", u) for u in urls]]:
        if kind == "posting_url" and source_type == "canonical_import" and provider_key:
            continue
        if kind == "posting_url" and value and conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind=? AND value=?", (kind, value)).fetchone():
            continue
        if value:
            row = conn.execute("SELECT discovery_id FROM discovery_identities WHERE kind=? AND value=?", (kind, value)).fetchone()
            if row:
                if kind == "posting_url":
                    known_providers = {r[0] for r in conn.execute("SELECT value FROM discovery_identities WHERE kind='provider' AND discovery_id=?", (row[0],))}
                    mismatch = bool(provider_key and any(k != provider_key and
                        (k.partition(':')[0] == provider_key.partition(':')[0] or _shared_endpoint(value)) for k in known_providers))
                    jobs = member_job_ids(conn, row[0])
                    history_conflict = (canonical_job_id is not None and canonical_job_id not in jobs
                        and has_application_history(conn, canonical_job_id)
                        and any(has_application_history(conn, jid) for jid in jobs))
                    if history_conflict:
                        conflicts.add(row[0])
                        continue
                    if mismatch:
                        conflicts.add(row[0])
                        conn.execute("INSERT OR IGNORE INTO discovery_identity_conflicts(kind,value) VALUES(?,?)", (kind, value))
                        conn.execute("DELETE FROM discovery_identities WHERE kind=? AND value=?", (kind, value))
                        continue
                ids.add(row[0])
    # 2. Reconcile prior URL observations, including email-first discoveries.
    private_candidates: set[int] = set()
    for posting_url in urls if trusted else []:
        if conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind='posting_url' AND value=?", (posting_url,)).fetchone():
            continue
        # A provider observation or explicit local import may establish a URL;
        # an email observation can only match one established by those sources.
        candidates = {r[0] for r in conn.execute("SELECT DISTINCT discovery_id FROM job_observations WHERE source_url=? AND coalesce(json_extract(facts_json,'$.posting_url_identity_safe'),1)=1", (posting_url,))} - conflicts
        for candidate in sorted(candidates - ids):
            known = {r[0] for r in conn.execute("SELECT value FROM discovery_identities WHERE kind='provider' AND discovery_id=?", (candidate,))}
            if provider_key and any(key != provider_key and (key.partition(':')[0] == provider_key.partition(':')[0] or _shared_endpoint(posting_url)) for key in known):
                conflicts.add(candidate)
                continue
            if not ids:
                if not private and not conn.execute("SELECT 1 FROM discovery_public WHERE discovery_id=?", (candidate,)).fetchone():
                    private_candidates.add(candidate)
                else:
                    ids.add(candidate)
                continue
            target = next(iter(ids)) if len(ids) == 1 else None
            if target is not None and _merge_discoveries(conn, target, candidate):
                continue
            a, b = sorted((candidate, target)) if target is not None else (candidate, candidate)
            if a != b:
                conn.execute("INSERT OR IGNORE INTO discovery_duplicates(left_id,right_id,evidence,private) VALUES(?,?,?,1)",
                             (a, b, "matching posting URL conflicts with existing identity"))
    if len(ids) > 1:
        def preference(did: int) -> tuple:
            """Prefer a discovery with application history as the merge survivor."""
            jobs = member_job_ids(conn, did)
            history = any(has_application_history(conn, jid) for jid in jobs)
            return (not history, history and did != anchor_id, not bool(jobs), did)
        target = min(ids, key=preference)
        for other in sorted(ids - {target}):
            if not _merge_discoveries(conn, target, other):
                conflicts.add(other)
        ids = {target}
    if ids:
        discovery_id = ids.pop()
    else:
        # The high-water mark survives purged observations and redirects.
        conn.execute("UPDATE discovery_id_sequence SET last_id=last_id+1 WHERE singleton=1")
        discovery_id = int(conn.execute("SELECT last_id FROM discovery_id_sequence WHERE singleton=1").fetchone()[0])
        conn.execute("INSERT INTO discovered_jobs(id,canonical_job_id,created_at) VALUES(?,?,?)", (discovery_id, canonical_job_id, observed_at))
    for candidate in sorted(private_candidates):
        if not _merge_discoveries(conn, discovery_id, candidate):
            _duplicate(conn, discovery_id, candidate, "matching posting URL conflicts with existing identity", True)
    for other in conflicts:
        if other != discovery_id:
            a, b = sorted((other, discovery_id))
            _duplicate(conn, a, b, "strong identity conflict; preserve separate records and application history", private)
    if canonical_job_id is not None:
        conn.execute("INSERT OR IGNORE INTO discovery_job_members(job_id,discovery_id) VALUES(?,?)", (canonical_job_id, discovery_id))
        jobs = member_job_ids(conn, discovery_id)
        primary = min(jobs, key=lambda jid: (not has_application_history(conn, jid), jid))
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=? WHERE id=?", (primary, discovery_id))
    # 3. Publish authoritative identity keys, then store the evidence and rebuild
    # visibility-scoped projections. Email URLs never establish public keys.
    if authoritative or source_type in {"canonical_import", "external_structured"}:
        for kind, value in [("provider", provider_key), *[("posting_url", u) for u in urls]]:
            ambiguous = kind == "posting_url" and value and conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind=? AND value=?", (kind, value)).fetchone()
            if value and not ambiguous and (authoritative or kind == "provider" or not provider_key):
                conn.execute("INSERT OR IGNORE INTO discovery_identities(kind,value,discovery_id) VALUES(?,?,?)", (kind, value, discovery_id))
    if alert_key:
        conn.execute("INSERT OR IGNORE INTO discovery_identities(kind,value,discovery_id) VALUES('alert_posting',?,?)", (alert_key, discovery_id))
    blob = json.dumps(facts, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    fingerprint = hashlib.sha256((blob + json.dumps([outcome, reasons], sort_keys=True)).encode()).hexdigest()
    previous = conn.execute("SELECT id,discovery_id FROM job_observations WHERE source_type=? AND source_id=? AND document_id=? AND fingerprint=?", (source_type, source_id, document_id, fingerprint)).fetchone()
    if previous:
        if previous[1] != discovery_id:
            raise ValueError("Observation identity conflicts with existing discovery")
        conn.execute("UPDATE job_observations SET last_seen_at=? WHERE id=?", (seen_at, previous[0]))
    else:
        conn.execute("""INSERT INTO job_observations(discovery_id,source_type,source_id,document_id,source_url,observed_at,last_seen_at,fingerprint,facts_json,outcome,reasons_json,private,authoritative)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (discovery_id, source_type, source_id, document_id, url, observed_at, seen_at, fingerprint, blob, outcome, json.dumps(reasons or []), int(private), int(authoritative)))
    refresh_projection(conn, discovery_id)
    if previous is None:
        _possible_duplicates(conn, discovery_id, facts, private)
    return int(discovery_id), previous is None


def _merge_discoveries(conn: sqlite3.Connection, target: int, other: int) -> bool:
    """Merge only when neither canonical nor provider identities conflict."""
    if target == other:
        return True
    jobs = sorted(set(member_job_ids(conn, target) + member_job_ids(conn, other)))
    providers = [r[0] for r in conn.execute("SELECT value FROM discovery_identities WHERE kind='provider' AND discovery_id IN (?,?)", (target, other))]
    by_provider: dict[str, set[str]] = {}
    for value in providers:
        provider, _, ext = value.partition(":")
        by_provider.setdefault(provider, set()).add(ext)
    if sum(has_application_history(conn, jid) for jid in jobs) > 1 or any(len(values) > 1 for values in by_provider.values()):
        return False
    private_only = not bool(conn.execute("SELECT 1 FROM job_observations WHERE discovery_id=? AND private=0", (other,)).fetchone())
    for jid in jobs:
        conn.execute("INSERT OR IGNORE INTO discovery_job_members(job_id,discovery_id) VALUES(?,?)", (jid, target))
    conn.execute("UPDATE discovery_job_members SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE job_observations SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE discovery_identities SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE discovery_verification_attempts SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE discovery_link_reports SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE discovery_redirects SET discovery_id=? WHERE discovery_id=?", (target, other))
    duplicate_links = conn.execute("SELECT * FROM discovery_duplicates WHERE left_id=? OR right_id=?", (other, other)).fetchall()
    conn.execute("DELETE FROM discovery_duplicates WHERE left_id=? OR right_id=?", (other, other))
    for link in duplicate_links:
        peer = link['right_id'] if link['left_id'] == other else link['left_id']
        _duplicate(conn, target, peer, link['evidence'], bool(link['private']))
    conn.execute("DELETE FROM discovery_public WHERE discovery_id=?", (other,))
    conn.execute("DELETE FROM discovery_private WHERE discovery_id=?", (other,))
    sessions = conn.execute("SELECT 1 FROM sqlite_master WHERE name='application_execution_sessions'").fetchone()
    referenced = sessions and conn.execute("SELECT 1 FROM application_execution_sessions WHERE discovery_id=?", (other,)).fetchone()
    if referenced:
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=NULL WHERE id=?", (other,))
    else:
        conn.execute("DELETE FROM discovered_jobs WHERE id=?", (other,))
    conn.execute("INSERT OR REPLACE INTO discovery_redirects(old_id,discovery_id,private) VALUES(?,?,?)", (other, target, int(private_only)))
    if jobs:
        primary = min(jobs, key=lambda jid: (not has_application_history(conn, jid), jid))
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=? WHERE id=?", (primary, target))
    refresh_projection(conn, target)
    return True


def _possible_duplicates(conn: sqlite3.Connection, discovery_id: int, facts: dict[str, Any], private: bool) -> None:
    company = str(facts.get("company") or "").strip().casefold()
    title = str(facts.get("title") or "").strip().casefold()
    if not company or not title:
        return
    table = "discovery_private" if private else "discovery_public"
    matched = 0
    for row in conn.execute(f"SELECT discovery_id,title,company FROM {table} WHERE discovery_id != ? AND lower(company)=? ORDER BY discovery_id LIMIT 40", (discovery_id, company)):
        if row[1] and SequenceMatcher(None, title, row[1].strip().casefold()).ratio() >= .85:
            a, b = sorted((discovery_id, row[0]))
            conn.execute("""INSERT INTO discovery_duplicates(left_id,right_id,evidence,private) VALUES(?,?,?,?)
                ON CONFLICT(left_id,right_id) DO UPDATE SET private=min(private,excluded.private)""",
                (a, b, "similar company and title; identity unconfirmed", int(private)))
            matched += 1
            if matched == 20:
                break
    if not private and matched < 20:
        # Email-first suggestions are visible only to authorized inbox readers.
        for row in conn.execute("""SELECT d.discovery_id,d.title FROM (
            SELECT discovery_id,title FROM discovery_private WHERE discovery_id!=? AND lower(company)=?
            ORDER BY discovery_id LIMIT 40) d
            WHERE NOT EXISTS (SELECT 1 FROM discovery_public p WHERE p.discovery_id=d.discovery_id)
            ORDER BY d.discovery_id""", (discovery_id, company)):
            if row[1] and SequenceMatcher(None, title, row[1].strip().casefold()).ratio() >= .85:
                a, b = sorted((discovery_id, row[0]))
                conn.execute("INSERT OR IGNORE INTO discovery_duplicates(left_id,right_id,evidence,private) VALUES(?,?,?,1)",
                    (a, b, "similar company and title; identity unconfirmed"))
                matched += 1
                if matched == 20:
                    break
    if matched >= 20:
        return
    # 3. Additional cross-channel review hints: normalized employer suffixes,
    #    canonical URL/requisition identifiers, and location compatibility.
    #    These never merge records and never replace the established evidence.
    new_profile = _dedup.opportunity_profile(facts)
    company_key = _dedup.normalize_company(facts.get("company"))
    first_token = company_key.split(" ", 1)[0] if company_key else ""
    if not first_token and not new_profile.get("requisition_ids"):
        return
    candidates = conn.execute(
        f"""SELECT discovery_id,title,company,payload FROM {table}
            WHERE discovery_id != ? AND
              (lower(company) LIKE ? OR lower(json_extract(payload,'$.company')) LIKE ?)
            ORDER BY discovery_id LIMIT 80""",
        (discovery_id, f"%{first_token}%", f"%{first_token}%"),
    ).fetchall()
    for candidate in candidates:
        try:
            payload = json.loads(candidate["payload"])
        except (TypeError, ValueError):
            continue
        candidate_profile = _dedup.opportunity_profile(payload)
        result = _dedup.match_opportunity_profiles(new_profile, candidate_profile)
        if result["strength"] not in {"strong", "potential"}:
            continue
        evidence = _dedup.review_evidence(new_profile, candidate_profile)
        a, b = sorted((discovery_id, int(candidate["discovery_id"])))
        conn.execute("""INSERT OR IGNORE INTO discovery_duplicates(left_id,right_id,evidence,private)
            VALUES(?,?,?,?)""", (a, b, evidence, int(private)))
        matched += 1
        if matched == 20:
            break


def _earliest_timestamp(values: list[str]) -> str:
    parsed: list[tuple[datetime, str]] = []
    for value in values:
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if timestamp.tzinfo is not None:
                parsed.append((timestamp, value))
        except (ValueError, AttributeError):
            pass
    return min(parsed, key=lambda item: item[0])[1] if parsed else min(values)


def refresh_projection(conn: sqlite3.Connection, discovery_id: int) -> None:
    """Refresh both visibility scopes from retained evidence without refetching.

    When there is no private evidence, reuse the computed public values. FTS
    triggers update tokens only when indexed text changes.
    """
    # 1. Read the evidence once and derive the two visibility scopes.
    all_rows = conn.execute("""SELECT * FROM job_observations WHERE discovery_id=?
        ORDER BY authoritative DESC, last_seen_at DESC,id DESC""", (discovery_id,)).fetchall()
    public_rows = [row for row in all_rows if not row["private"]]
    public_projection = None
    for table, rows in (("discovery_public", public_rows), ("discovery_private", all_rows)):
        if table == "discovery_private" and len(public_rows) == len(all_rows) and public_projection:
            _write_projection(conn, table, public_projection)
            continue
        if not rows:
            conn.execute(f"DELETE FROM {table} WHERE discovery_id=?", (discovery_id,))
            continue
        # 2. Resolve facts in priority order so every value retains provenance.
        facts: dict[str, Any] = {}
        provenance: dict[str, str] = {}
        observations = [(row, json.loads(row["facts_json"])) for row in rows]
        for row, observed in observations:
            # A newer structured observation can explicitly leave remote work
            # unresolved; do not silently reuse an older positive remote flag.
            if observed.get("remote_evidence_unknown") and "remote" not in facts:
                facts["remote"] = None
                provenance["remote"] = row["source_id"]
            for key, value in observed.items():
                if key not in facts and value not in (None, ""):
                    facts[key] = value
                    provenance[key] = row["source_id"]
        classification = classify_canonical_job(facts)
        role_family = classification.primary_role_family
        secondary_roles = list(classification.secondary_role_families)
        seniority = classification.seniority
        canonical = conn.execute("SELECT canonical_job_id FROM discovered_jobs WHERE id=?", (discovery_id,)).fetchone()[0]
        manual = conn.execute("SELECT * FROM job_classifications WHERE job_id=? AND provenance='manual'", (canonical,)).fetchone() if canonical else None
        if manual:
            role_family = manual["primary_role_family"]
            secondary_roles = json.loads(manual["secondary_role_families_json"])
            seniority = manual["seniority"]
        official = next((r for r in rows if r["authoritative"]), None)
        verified_last = max((r["last_seen_at"] for r in rows if r["authoritative"]), default=None)
        latest = max(r["last_seen_at"] for r in rows)
        status = "unverified"
        if official:
            try:
                last = datetime.fromisoformat(verified_last.replace("Z", "+00:00"))
                status = "stale" if datetime.now(timezone.utc) - last > timedelta(days=30) else "open"
            except ValueError:
                status = "unverified"
            explicit_status = json.loads(official["facts_json"]).get("availability")
            if explicit_status in {"closed", "unavailable", "expired", "discovered", "unverified"}:
                status = explicit_status
        if official is None and facts.get("availability") in {"closed", "expired"}:
            status = facts["availability"]
        # Expiry is a lifecycle claim. Retain the most recent explicit date from
        # ATS evidence if present. A local import can set it on an unverified job.
        dates = [(row, observed["expires_at"]) for row, observed in observations
                 if observed.get("expires_at") and (row["authoritative"] or
                    (official is None and row["source_type"] in {"canonical_import", "external_structured"}))]
        if dates:
            date_row, expiry = dates[0]
            facts["expires_at"] = expiry
            provenance["expires_at"] = date_row["source_id"]
        else:
            facts.pop("expires_at", None)
            provenance.pop("expires_at", None)
        if "remote" not in facts and isinstance(facts.get("remote_type"), str):
            style = facts["remote_type"].casefold()
            if style in {"remote", "onsite", "on-site", "hybrid"}:
                facts["remote"] = style == "remote"
                provenance["remote"] = provenance["remote_type"]
        verification = next((r for r in rows if r["source_type"] == "authoritative_verification"), None)
        first_observed = _earliest_timestamp([r["observed_at"] for r in rows])
        discovered = facts.get("discovered_at")
        first_discovered = _earliest_timestamp([first_observed, str(discovered)]) if discovered else first_observed
        result = facts | {"discovery_id": discovery_id, "canonical_job_id": canonical,
            "first_observed": first_observed, "last_observed": latest,
            "first_discovered": first_discovered,
            "verification_status": "employer_observed" if official else "unverified", "discovery_status": status,
            "directly_verified_at": verification["last_seen_at"] if verification else None,
            "verified_last_observed": verified_last,
            "role_family": role_family, "secondary_role_families": secondary_roles, "seniority": seniority,
            "classification_provenance": "manual" if manual else "deterministic",
            "filter_outcome": next((r["outcome"] for r in rows if r["outcome"]), None),
            "filter_reasons": json.loads(next((r["reasons_json"] for r in rows if r["outcome"]), "[]")),
            "sources": sorted({r["source_id"] for r in rows}), "field_provenance": provenance,
            "missing_fields": missing_fields(facts), "application_url": best_application_url(facts),
            "classification_evidence": list(classification.role_evidence) if not manual else json.loads(manual["role_evidence_json"])}
        # 3. Project searchable text independently of volatile timestamps.
        metadata = " ".join(str(result.get(k) or "") for k in (
            "location", "remote_type", "employment_type", "salary_text", "requirements",
            "role_family", "seniority", "filter_reasons", "sources"))
        metadata += " " + " ".join(sorted({row["source_type"] for row in rows}))
        for row, observed in observations:
            keys = ("source_url", "apply_url")
            if row["private"]:
                # Authorized supplemental facts can match FTS without overriding ATS evidence.
                keys += ("title", "company", "description", "location", "employment_type", "salary_text", "requirements")
            metadata += " " + " ".join(str(observed.get(key) or "") for key in keys)
        projection = (discovery_id, result.get("title"), result.get("company"), result.get("description"), metadata, json.dumps(result))
        _write_projection(conn, table, projection)
        if table == "discovery_public":
            public_projection = projection


def _write_projection(conn: sqlite3.Connection, table: str, projection: tuple[Any, ...]) -> None:
    """Update the selected internal projection only when its values changed."""
    conn.execute(f"""INSERT INTO {table}(discovery_id,title,company,description,metadata,payload) VALUES(?,?,?,?,?,?)
        ON CONFLICT(discovery_id) DO UPDATE SET title=excluded.title,company=excluded.company,
            description=excluded.description,metadata=excluded.metadata,payload=excluded.payload
        WHERE {table}.payload IS NOT excluded.payload OR {table}.metadata IS NOT excluded.metadata
            OR {table}.title IS NOT excluded.title OR {table}.company IS NOT excluded.company
            OR {table}.description IS NOT excluded.description""", projection)


def reconcile_existing(conn: sqlite3.Connection) -> None:
    """Group legacy observations without pretending they were fetched again."""
    # Step 1: Build candidate groups from stable provider and posting URL identities.
    groups: dict[tuple[str, str], set[int]] = {}
    established: set[tuple[str, str]] = set()
    for row in conn.execute("SELECT discovery_id,source_type,authoritative,private,facts_json FROM job_observations"):
        facts = json.loads(row["facts_json"])
        trusted = bool(row["authoritative"]) or row["source_type"] == "canonical_import"
        provider = _identity(facts.get("provider"), facts.get("external_id")) if trusted else None
        if provider:
            key = ("provider", provider)
            established.add(key)
            groups.setdefault(key, set()).add(row["discovery_id"])
        if row["source_type"] == "canonical_import" and not provider and not normalize_url(facts.get("source_url")):
            continue
        for url in _identity_urls(facts):
            key = ("posting_url", url)
            groups.setdefault(key, set()).add(row["discovery_id"])
            if row["authoritative"] or (row["source_type"] == "canonical_import" and not provider and not row["private"]):
                established.add(key)
    # Step 2: Merge only established identities, preserving conflicts as separate records.
    for key in sorted(established):
        if conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind=? AND value=?", key).fetchone():
            continue
        if key[0] == "posting_url" and _shared_endpoint(key[1]) and len(groups[key]) > 1:
            continue
        ids = {resolve_id(conn, did, include_private=True) for did in groups[key]}
        def preference(did: int) -> tuple:
            """Keep linked canonical jobs on the surviving discovery identity."""
            jobs = member_job_ids(conn, did)
            return (not any(has_application_history(conn, jid) for jid in jobs), not bool(jobs), did)
        target = min(ids, key=preference) if len(ids) > 1 else next(iter(ids))
        conflicted = False
        for other in sorted(ids - {target}):
            if not _merge_discoveries(conn, target, other):
                conflicted = True
                public = all(conn.execute("SELECT 1 FROM discovery_public WHERE discovery_id=?", (did,)).fetchone() for did in (target, other))
                _duplicate(conn, target, other, "strong identity conflict; preserve separate records and application history", not public)
        if not conflicted:
            conn.execute("INSERT OR IGNORE INTO discovery_identities(kind,value,discovery_id) VALUES(?,?,?)", (*key, target))



def backfill_canonical(conn: sqlite3.Connection) -> None:
    """Reconcile existing canonical jobs into the current discovery index."""
    conn.execute("""INSERT OR IGNORE INTO discovery_job_members(job_id,discovery_id)
        SELECT canonical_job_id,id FROM discovered_jobs WHERE canonical_job_id IS NOT NULL""")
    for row in conn.execute("SELECT * FROM jobs WHERE id NOT IN (SELECT job_id FROM discovery_job_members)").fetchall():
        facts = canonical_facts(dict(row))
        add_observation(conn, facts, source_type="canonical_import", source_id=_canonical_source(dict(row)), document_id=str(row["id"]), canonical_job_id=row["id"])
    reconcile_existing(conn)
    for row in conn.execute("SELECT id FROM discovered_jobs WHERE id NOT IN (SELECT old_id FROM discovery_redirects)").fetchall():
        refresh_projection(conn, row[0])


def search(*, query: str | None = None, company: str | None = None, role_family: str | None = None,
           source: str | None = None, remote: bool | None = None, location: str | None = None,
           employment_type: str | None = None, discovery_status: str | None = None,
           filter_outcome: str | None = None, date_from: str | None = None, date_to: str | None = None,
           limit: int = 20, offset: int = 0, include_private: bool = False,
           sort_by: str = "relevance", include_eligibility: bool = False,
           title: str | None = None, skill: str | None = None, posted_since: str | None = None,
           application_status: str | None = None, min_fit: int | None = None,
           shortlist: bool = False, remote_country: str | None = None) -> dict[str, Any]:
    """Return one page of visible opportunities using combined AND filters.

    FTS accepts SQLite expressions. Skill uses a literal phrase in the title
    and description. Remote country uses explicit geography in work-location
    metadata. Date bounds are inclusive UTC calendar dates. The
    shortlist requires a usable application or explicit review link and excludes
    terminal/uncertainly stale postings and applications past saved. Unverified
    review links are never labelled application destinations. Local leads remain
    reviewable. Fit ranking evaluates all matches with one active configuration
    snapshot and uses discovery ID to break ties. Eligibility is computed only
    for the returned page when requested.
    """
    from datetime import date
    from heapq import nsmallest

    if (not 1 <= limit <= 100 or offset < 0 or sort_by not in {"relevance", "recent", "fit"}
            or (min_fit is not None and not 0 <= min_fit <= 100)):
        raise ServiceError("invalid_arguments", "Invalid pagination, sort order, or fit threshold.")
    try:
        start, end, posted = [date.fromisoformat(value).isoformat() if value else None
                              for value in (date_from, date_to, posted_since)]
        if start and end and start > end:
            raise ValueError("date range reversed")
    except ValueError as exc:
        raise ServiceError("invalid_arguments", "Date range must contain valid ordered ISO dates.") from exc
    if remote_country and not re.fullmatch(r"[a-zA-Z]{2}", remote_country):
        raise ServiceError("invalid_arguments", "Remote country must be a two-letter country code.")
    # 1. Compile independent filters for this visibility scope.
    if shortlist:
        sort_by = "fit"
    table = "discovery_private" if include_private else "discovery_public"
    fts = table + "_fts"
    where, values = [], []
    terms = [query] if query else []
    if skill and skill.strip():
        phrase = skill.strip().replace('"', '""')
        terms.append(f'{{title description}} : "{phrase}"')
    if terms:
        where.append(f"{fts} MATCH ?")
        values.append(" AND ".join(f"({term})" for term in terms))
    for path, value in (("role_family", role_family), ("filter_outcome", filter_outcome), ("employment_type", employment_type)):
        if value is not None:
            where.append(f"lower(json_extract(p.payload,'$.{path}')) = lower(?)")
            values.append(value)
    if company is not None:
        where.append("lower(p.company) = lower(?)")
        values.append(company)
    if discovery_status:
        where.append(f"({STATUS_SQL}) = ?")
        values.append(discovery_status)
    if source:
        where.append("""EXISTS (SELECT 1 FROM job_observations o WHERE o.discovery_id=p.discovery_id
            AND o.source_id=? AND (o.private=0 OR ?=1))""")
        values += [source, int(include_private)]
    for expression, value in (("p.title", title), ("json_extract(p.payload,'$.location')", location)):
        if value:
            where.append(f"instr(lower(coalesce({expression},'')),lower(?)) > 0")
            values.append(value)
    if remote is not None:
        where.append("json_extract(p.payload,'$.remote') = ?")
        values.append(int(remote))
    if remote_country:
        where.append("""json_extract(p.payload,'$.remote') = 1
            AND listed_country(json_extract(p.payload,'$.location'), ?)""")
        values.append(remote_country.upper())
    if application_status:
        where.append("coalesce(a.status,'untracked') = ?")
        values.append(application_status)
    for field, op, value in (("last_observed", ">=", start), ("last_observed", "<=", end), ("posted_at", ">=", posted)):
        if value:
            where.append(f"date(json_extract(p.payload,'$.{field}')) {op} ?")
            values.append(value)
    if shortlist:
        where += [f"({STATUS_SQL}) IN ('open','unverified','discovered')", "p.title IS NOT NULL", "p.company IS NOT NULL",
                  "coalesce(json_extract(p.payload,'$.application_url'), json_extract(p.payload,'$.review_url')) IS NOT NULL",
                  "(a.status IS NULL OR a.status IN ('saved','analyzed','ready_to_apply'))",
                  "coalesce(j.status,'new') NOT IN ('skipped','ignored','archived','rejected','applied','interview','offer')",
                  """coalesce((SELECT r.status FROM discovery_link_reports r WHERE r.discovery_id=p.discovery_id
                      AND r.url=coalesce(json_extract(p.payload,'$.application_url'), json_extract(p.payload,'$.review_url')) AND (r.private=0 OR ?=1)
                      ORDER BY r.id DESC LIMIT 1),'unknown') != 'dead'"""]
        values.append(int(include_private))

    # 2. Drive MATCH from FTS when a query exists. CROSS JOIN prevents SQLite from
    # restarting the virtual-table scan for every row selected by other filters.
    relation = f"{table} p"
    if terms:
        relation = f"{fts} CROSS JOIN {relation} ON p.discovery_id={fts}.rowid"
    relation += """ LEFT JOIN discovered_jobs d ON d.id=p.discovery_id
        LEFT JOIN applications a ON a.job_id=d.canonical_job_id
        LEFT JOIN jobs j ON j.id=d.canonical_job_id"""
    clause = f" FROM {relation}" + (" WHERE " + " AND ".join(where) if where else "")
    order = f"bm25({fts}), p.discovery_id" if terms and sort_by == "relevance" else "json_extract(p.payload,'$.last_observed') DESC,p.discovery_id"
    columns = f"SELECT p.payload, ({STATUS_SQL}), a.status"
    scored = sort_by == "fit" or min_fit is not None
    try:
        with closing(connect(mode="ro")) as conn:
            if remote_country:
                from jobpipe.assessment.eligibility import location_in_country
                conn.create_function("listed_country", 2, location_in_country, deterministic=True)
            conn.execute("BEGIN")
            if scored:
                from jobpipe.assessment.context import selected_profile
                from jobpipe.assessment.knowledge import load_knowledge
                from jobpipe.assessment.learning import load_learned_weights
                from jobpipe.assessment.score import score_job_fit_v1

                profile, catalog, weights = selected_profile(), load_knowledge(), load_learned_weights()
                matched = 0

                def candidates():
                    """Evaluate current fit once per match and count filtered results."""
                    nonlocal matched
                    ordering = "" if sort_by == "fit" else f" ORDER BY {order}"
                    for row in conn.execute(columns + clause + ordering, values):
                        item = _search_item(row)
                        score, reasons = score_job_fit_v1(
                            _scoring_facts(item), learned_weights=weights, profile=profile, catalog=catalog)
                        if min_fit is None or score >= min_fit:
                            matched += 1
                            yield item | {"fit_score": score, "fit_reasons": reasons}

                if sort_by == "fit":
                    ranked = nsmallest(offset + limit, candidates(), key=lambda item: (-item["fit_score"], item["discovery_id"]))
                    items = ranked[offset:]
                else:
                    items = [item for position, item in enumerate(candidates()) if offset <= position < offset + limit]
                total = matched
            else:
                total = conn.execute("SELECT count(*)" + clause, values).fetchone()[0]
                rows = conn.execute(columns + clause + f" ORDER BY {order} LIMIT ? OFFSET ?", [*values, limit, offset])
                items = [_search_item(row) for row in rows]
    except sqlite3.OperationalError as exc:
        if terms and str(exc).startswith(("fts5:", "unterminated string", "no such column:")):
            raise ServiceError("invalid_arguments", "Invalid FTS query; use words or quoted phrases.") from exc
        raise
    # 3. Enrich only the returned page with applicant-dependent and handoff details.
    if include_eligibility:
        from jobpipe.assessment.eligibility import assess_eligibility, load_applicant
        from jobpipe.assessment.context import selected_profile
        applicant, raw = load_applicant()
        if not scored:
            profile = selected_profile()
        for item in items:
            item["eligibility"] = assess_eligibility(item, applicant, profile, raw).model_dump()
    for item in items:
        _application_details(item)
    return {"items": items, "total": total, "limit": limit, "offset": offset,
            "next_offset": offset + limit if offset + limit < total else None}


def _scoring_facts(item: dict[str, Any]) -> dict[str, Any]:
    """Share canonical classification field names with the fit scorer."""
    return item | {"primary_role_family": item["role_family"], "canonical_seniority": item["seniority"]}


def _search_item(row: sqlite3.Row) -> dict[str, Any]:
    """Combine indexed facts with current lifecycle state from the read snapshot."""
    return json.loads(row[0]) | {"discovery_status": row[1], "application_status": row[2]}


def _application_details(item: dict[str, Any]) -> None:
    """Add application routing and posting requirements to one visible result."""
    from dataclasses import asdict
    from jobpipe.assessment.job_requirements import extract_job_requirements

    url = item.get("application_url")
    target = urlsplit(url) if url else None
    greenhouse = (target and target.scheme == "https"
                  and target.hostname in {"boards.greenhouse.io", "job-boards.greenhouse.io"}
                  and target.port in (None, 443)
                  and re.fullmatch(r"/[a-zA-Z0-9_-]+/jobs/[0-9]+/?", target.path)
                  and item.get("provider") == "greenhouse")
    item["application_method"] = "supervised_greenhouse" if greenhouse else "manual" if url else "unknown"
    item["job_id"] = item["canonical_job_id"]
    item["requires_availability_check"] = item["discovery_status"] != "open"
    for field in ("title", "company", "description", "location", "remote", "remote_type", "employment_type",
                  "salary_text", "source_url", "apply_url", "posted_at", "source_updated_at", "expires_at", "requirements"):
        item.setdefault(field, None)
    item["extracted_requirements"] = asdict(extract_job_requirements(_scoring_facts(item)))


def get_discovery(discovery_id: int, *, include_private: bool = False) -> dict[str, Any]:
    """Return one visible discovery with live application and availability state."""
    table = "discovery_private" if include_private else "discovery_public"
    with closing(connect(mode="ro")) as conn:
        discovery_id = resolve_id(conn, discovery_id, include_private=include_private)
        row = conn.execute(f"""SELECT p.payload, ({STATUS_SQL}), a.status FROM {table} p
            JOIN discovered_jobs d ON d.id=p.discovery_id
            LEFT JOIN applications a ON a.job_id=d.canonical_job_id WHERE p.discovery_id=?""", (discovery_id,)).fetchone()
    if not row:
        raise ServiceError("unknown_job", "Discovery not found or not visible with current permissions.")
    item = _search_item(row)
    _application_details(item)
    return item


def _availability(value: dict[str, Any]) -> dict[str, Any]:
    """Refresh a detached projection for callers of the transitional helper."""
    with closing(sqlite3.connect(":memory:")) as conn:
        status = conn.execute(f"SELECT ({STATUS_SQL}) FROM (SELECT ? AS payload) p",
                              (json.dumps(value),)).fetchone()[0]
    value["discovery_status"] = status
    value["missing_fields"] = missing_fields(value)
    return value


def get_evidence(discovery_id: int, *, include_private: bool = False, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Return one page of retained observations and duplicate-link evidence."""
    import jobpipe.core.persistence as db
    discovery_id = get_discovery(discovery_id, include_private=include_private)["discovery_id"]
    rows = db.fetch_all("SELECT * FROM job_observations WHERE discovery_id=? AND (private=0 OR ?=1) ORDER BY id LIMIT ? OFFSET ?", (discovery_id, int(include_private), limit, offset))
    items = [{"observation_id": r["id"], "source_type": r["source_type"], "source_id": r["source_id"], "document_id": r["document_id"], "source_url": r["source_url"], "observed_at": r["observed_at"], "last_seen_at": r["last_seen_at"], "facts": json.loads(r["facts_json"]), "authoritative": bool(r["authoritative"]), "filter_outcome": r["outcome"], "reasons": json.loads(r["reasons_json"] or "[]")} for r in rows]
    total = db.fetch_one("SELECT count(*) FROM job_observations WHERE discovery_id=? AND (private=0 OR ?=1)", (discovery_id, int(include_private)))[0]
    table = "discovery_private" if include_private else "discovery_public"
    links = db.fetch_all(f"""SELECT d.left_id,d.right_id,d.evidence FROM discovery_duplicates d
        JOIN {table} a ON a.discovery_id=d.left_id JOIN {table} b ON b.discovery_id=d.right_id
        WHERE (d.left_id=? OR d.right_id=?) AND (d.private=0 OR ?=1) ORDER BY d.left_id,d.right_id LIMIT 101""",
        (discovery_id, discovery_id, int(include_private)))
    duplicates = [{"discovery_id": r["right_id"] if r["left_id"] == discovery_id else r["left_id"], "evidence": r["evidence"]} for r in links[:100]]
    variations: dict[str, dict[str, list[str]]] = {}
    observed = db.fetch_all("SELECT source_id,facts_json FROM job_observations WHERE discovery_id=? AND (private=0 OR ?=1) ORDER BY id DESC LIMIT 1000", (discovery_id, int(include_private)))
    for row in observed:
        facts = json.loads(row["facts_json"])
        for key in ("title", "company", "location", "remote_type", "employment_type", "salary_text", "apply_url"):
            value = facts.get(key)
            if value not in (None, ""):
                variations.setdefault(key, {}).setdefault(str(value), []).append(row["source_id"])
    conflicts = [{"field": key, "values": [{"value": value, "sources": sorted(set(sources))} for value, sources in sorted(values.items())]} for key, values in variations.items() if len(values) > 1]
    reports = db.fetch_all("""SELECT url,status,note,reported_at FROM discovery_link_reports
        WHERE discovery_id=? AND (private=0 OR ?=1) ORDER BY id DESC LIMIT 100""", (discovery_id, int(include_private)))
    return {"items": items, "total": total, "limit": limit, "offset": offset, "next_offset": offset + limit if offset + limit < total else None, "possible_duplicates": duplicates, "possible_duplicates_truncated": len(links) > 100, "conflicts": conflicts, "conflicts_truncated": total > 1000,
            "link_reports": [dict(r) for r in reports]}


def reindex() -> dict[str, str]:
    """Reconcile projections and rebuild both existing FTS indexes."""
    import jobpipe.core.persistence as db
    with closing(db.connect(mode="rw")) as conn, conn:
        reconcile_existing(conn)
        for row in conn.execute("SELECT id FROM discovered_jobs WHERE id NOT IN (SELECT old_id FROM discovery_redirects)").fetchall():
            refresh_projection(conn, row[0])
        for table in ("discovery_public_fts", "discovery_private_fts"):
            conn.execute(f"INSERT INTO {table}({table}) VALUES('rebuild')")
            conn.execute(f"INSERT INTO {table}({table},rank) VALUES('integrity-check',1)")
    return {"status": "ok"}


def check() -> dict[str, str]:
    """Check full-text index integrity without promoting or modifying jobs."""
    import jobpipe.core.persistence as db
    with closing(db.connect(mode="rw")) as conn, conn:
        for table in ("discovery_public_fts", "discovery_private_fts"):
            conn.execute(f"INSERT INTO {table}({table},rank) VALUES('integrity-check',1)")
    return {"status": "ok"}


def promote(discovery_id: int) -> dict[str, Any]:
    """Promote identified authoritative evidence through the existing safeguards."""
    import jobpipe.core.persistence as db
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        redirect = conn.execute("SELECT discovery_id FROM discovery_redirects WHERE old_id=? AND private=0", (discovery_id,)).fetchone()
        if redirect:
            discovery_id = redirect[0]
        row = conn.execute("SELECT j.canonical_job_id FROM discovered_jobs j JOIN discovery_public p ON p.discovery_id=j.id WHERE j.id=?", (discovery_id,)).fetchone()
        if not row:
            raise ServiceError("unknown_job", "Discovery not found.")
        if row[0]:
            return {"discovery_id": discovery_id, "job_id": row[0], "created": False}
        obs = conn.execute("SELECT * FROM job_observations WHERE discovery_id=? AND authoritative=1 ORDER BY observed_at DESC,id DESC LIMIT 1", (discovery_id,)).fetchone()
        if not obs:
            raise ServiceError("invalid_state_transition", "Promotion requires an authoritative ATS observation.")
        facts = json.loads(obs["facts_json"])
        if facts.get("availability") == "closed":
            raise ServiceError("invalid_state_transition", "Closed postings cannot be promoted for application review.")
        if not all(facts.get(k) for k in ("provider", "external_id", "title", "company", "apply_url")) or not normalize_url(facts.get("apply_url")):
            raise ServiceError("invalid_state_transition", "Posting identity, employer, title and application URL are required.")
        existing = conn.execute("SELECT id FROM jobs WHERE provider=? AND external_id=?", (facts["provider"], facts["external_id"])).fetchone()
        job_id = existing[0] if existing else insert_job(facts | {"source_id": obs["source_id"]}, review_status="new", connection=conn)
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=? WHERE id=?", (job_id, discovery_id))
        refresh_projection(conn, discovery_id)
        return {"discovery_id": discovery_id, "job_id": job_id, "created": existing is None}
