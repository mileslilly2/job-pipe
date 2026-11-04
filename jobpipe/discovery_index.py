"""Persistent discovery observations. This module never creates applications implicitly."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import hashlib
import json
import sqlite3
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .classification import classify_job

DISCOVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovered_jobs (
 id INTEGER PRIMARY KEY, canonical_job_id INTEGER UNIQUE REFERENCES jobs(id), created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_observations (
 id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),
 source_type TEXT NOT NULL, source_id TEXT NOT NULL, document_id TEXT NOT NULL,
 source_url TEXT, observed_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
 fingerprint TEXT NOT NULL, facts_json TEXT NOT NULL, outcome TEXT, reasons_json TEXT,
 private INTEGER NOT NULL DEFAULT 0, authoritative INTEGER NOT NULL DEFAULT 0,
 UNIQUE(source_type,source_id,document_id,fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_observation_job ON job_observations(discovery_id,private);
CREATE TABLE IF NOT EXISTS discovery_identities (
 kind TEXT NOT NULL, value TEXT NOT NULL, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),
 PRIMARY KEY(kind,value)
);
CREATE TABLE IF NOT EXISTS discovery_identity_conflicts (
 kind TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(kind,value)
);
CREATE TABLE IF NOT EXISTS discovery_redirects (
 old_id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id), private INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS discovery_duplicates (
 left_id INTEGER NOT NULL, right_id INTEGER NOT NULL, evidence TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(left_id,right_id)
);
CREATE TABLE IF NOT EXISTS discovery_public (
 discovery_id INTEGER PRIMARY KEY, title TEXT, company TEXT, description TEXT, metadata TEXT, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS discovery_private (
 discovery_id INTEGER PRIMARY KEY, title TEXT, company TEXT, description TEXT, metadata TEXT, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_discovery_public_company ON discovery_public(lower(company));
CREATE INDEX IF NOT EXISTS idx_discovery_private_company ON discovery_private(lower(company));
CREATE VIRTUAL TABLE IF NOT EXISTS discovery_public_fts USING fts5(title,company,description,metadata,content='discovery_public',content_rowid='discovery_id');
CREATE VIRTUAL TABLE IF NOT EXISTS discovery_private_fts USING fts5(title,company,description,metadata,content='discovery_private',content_rowid='discovery_id');
CREATE TRIGGER IF NOT EXISTS discovery_public_ai AFTER INSERT ON discovery_public BEGIN
 INSERT INTO discovery_public_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;
CREATE TRIGGER IF NOT EXISTS discovery_public_ad AFTER DELETE ON discovery_public BEGIN
 INSERT INTO discovery_public_fts(discovery_public_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata); END;
CREATE TRIGGER IF NOT EXISTS discovery_public_au AFTER UPDATE ON discovery_public BEGIN
 INSERT INTO discovery_public_fts(discovery_public_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata);
 INSERT INTO discovery_public_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;
CREATE TRIGGER IF NOT EXISTS discovery_private_ai AFTER INSERT ON discovery_private BEGIN
 INSERT INTO discovery_private_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;
CREATE TRIGGER IF NOT EXISTS discovery_private_ad AFTER DELETE ON discovery_private BEGIN
 INSERT INTO discovery_private_fts(discovery_private_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata); END;
CREATE TRIGGER IF NOT EXISTS discovery_private_au AFTER UPDATE ON discovery_private BEGIN
 INSERT INTO discovery_private_fts(discovery_private_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata);
 INSERT INTO discovery_private_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;
CREATE TABLE IF NOT EXISTS inbox_account (
 id INTEGER PRIMARY KEY CHECK(id=1), account_ref TEXT, history_id TEXT, last_success TEXT,
 status TEXT NOT NULL DEFAULT 'disconnected', error TEXT, query TEXT, labels_json TEXT,
 pending_json TEXT, counts_json TEXT, scope_hash TEXT
);
CREATE TABLE IF NOT EXISTS inbox_messages (
 account_ref TEXT NOT NULL, message_id TEXT NOT NULL, thread_id TEXT, received_at TEXT,
 sender TEXT, subject TEXT, classification TEXT, evidence_json TEXT, suppressed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(account_ref,message_id)
);
CREATE TABLE IF NOT EXISTS inbox_events (
 id INTEGER PRIMARY KEY, account_ref TEXT NOT NULL, message_id TEXT NOT NULL,
 event_type TEXT NOT NULL, candidate_job_id INTEGER REFERENCES jobs(id),
 evidence_json TEXT NOT NULL, confidence TEXT NOT NULL, received_at TEXT,
 review_status TEXT NOT NULL DEFAULT 'pending', UNIQUE(account_ref,message_id,event_type)
);
CREATE TABLE IF NOT EXISTS discovery_verification_attempts (
 id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),
 attempted_at TEXT NOT NULL, status TEXT NOT NULL, candidate_sources_json TEXT NOT NULL,
 authoritative_source_json TEXT, evidence_json TEXT NOT NULL, error_code TEXT,
 stale_after TEXT NOT NULL, verified_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_verification_latest ON discovery_verification_attempts(discovery_id,id DESC);
"""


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


def _identity(provider: str | None, external_id: str | None) -> str | None:
    if provider in {"greenhouse", "lever"} and external_id:
        return f"{provider}:{external_id}"
    return None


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
    fields = ("provider", "external_id", "title", "company", "location", "remote_type", "employment_type", "salary_text", "description", "source_url", "apply_url", "posted_at", "discovered_at")
    facts = {key: job.get(key) for key in fields}
    if job.get("provider") == "greenhouse":
        facts["source_updated_at"] = facts.pop("posted_at")
    remote_text = " ".join(str(job.get(key) or "") for key in ("location", "remote_type")).lower()
    if "remote" in remote_text:
        facts["remote"] = True
    elif str(job.get("remote_type") or "").lower() in {"onsite", "on-site", "hybrid"}:
        facts["remote"] = False
    return facts


def add_observation(conn: sqlite3.Connection, facts: dict[str, Any], *, source_type: str,
                    source_id: str, document_id: str, private: bool = False,
                    authoritative: bool = False, outcome: str | None = None,
                    reasons: list[str] | None = None, canonical_job_id: int | None = None,
                    observed_at: str | None = None, target_discovery_id: int | None = None) -> tuple[int, bool]:
    """Add a sourced observation using strong identity only; caller owns transaction."""
    seen_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    observed_at = observed_at or seen_at
    facts = {k: v for k, v in facts.items() if v is not None and v != ""}
    provider_key = _identity(facts.get("provider"), facts.get("external_id"))
    url = normalize_url(facts.get("apply_url") or facts.get("source_url"))
    alert_key = _alert_identity(url) if private else None
    ids: set[int] = set()
    conflicts: set[int] = set()
    if target_discovery_id is not None:
        if not conn.execute("SELECT 1 FROM discovered_jobs WHERE id=?", (target_discovery_id,)).fetchone():
            raise ValueError("Target discovery does not exist")
        ids.add(target_discovery_id)
    if canonical_job_id is not None:
        row = conn.execute("SELECT id FROM discovered_jobs WHERE canonical_job_id=?", (canonical_job_id,)).fetchone()
        if row:
            ids.add(row[0])
    for kind, value in (("provider", provider_key), ("posting_url", url), ("alert_posting", alert_key)):
        if kind == "posting_url" and source_type == "canonical_import" and provider_key:
            continue
        if kind == "posting_url" and value and conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind=? AND value=?", (kind, value)).fetchone():
            continue
        if value:
            row = conn.execute("SELECT discovery_id FROM discovery_identities WHERE kind=? AND value=?", (kind, value)).fetchone()
            if row:
                if kind == "posting_url":
                    linked = conn.execute("SELECT canonical_job_id FROM discovered_jobs WHERE id=?", (row[0],)).fetchone()
                    known_providers = {r[0] for r in conn.execute("SELECT value FROM discovery_identities WHERE kind='provider' AND discovery_id=?", (row[0],))}
                    mismatch = (canonical_job_id is not None and linked and linked[0] is not None and linked[0] != canonical_job_id)
                    mismatch = mismatch or bool(provider_key and known_providers and provider_key not in known_providers)
                    if mismatch:
                        conflicts.add(row[0])
                        conn.execute("INSERT OR IGNORE INTO discovery_identity_conflicts(kind,value) VALUES(?,?)", (kind, value))
                        conn.execute("DELETE FROM discovery_identities WHERE kind=? AND value=?", (kind, value))
                        continue
                ids.add(row[0])
    if authoritative and url and not conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind='posting_url' AND value=?", (url,)).fetchone():
        # Exact URL equality is strong only after a trusted ATS observation confirms it.
        candidates = {r[0] for r in conn.execute("SELECT DISTINCT discovery_id FROM job_observations WHERE private=1 AND source_url=?", (url,))}
        for candidate in sorted(candidates - ids):
            if not ids:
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
        raise ValueError("Conflicting strong discovery identities require review")
    if ids:
        discovery_id = ids.pop()
    else:
        discovery_id = conn.execute("INSERT INTO discovered_jobs(canonical_job_id,created_at) VALUES(?,?)", (canonical_job_id, observed_at)).lastrowid
    for other in conflicts:
        if other != discovery_id:
            a, b = sorted((other, discovery_id))
            conn.execute("INSERT OR IGNORE INTO discovery_duplicates(left_id,right_id,evidence,private) VALUES(?,?,?,?)", (a, b, "posting URL conflicts with provider or canonical identity", int(private)))
    if canonical_job_id is not None:
        current = conn.execute("SELECT canonical_job_id FROM discovered_jobs WHERE id=?", (discovery_id,)).fetchone()[0]
        if current is not None and current != canonical_job_id:
            raise ValueError("Discovery is linked to a different canonical job")
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=? WHERE id=?", (canonical_job_id, discovery_id))
    # Email URLs may match an existing authoritative URL but cannot establish one.
    if authoritative or source_type == "canonical_import":
        for kind, value in (("provider", provider_key), ("posting_url", url)):
            ambiguous = kind == "posting_url" and value and conn.execute("SELECT 1 FROM discovery_identity_conflicts WHERE kind=? AND value=?", (kind, value)).fetchone()
            if value and not ambiguous and (authoritative or kind == "provider"):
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
    _possible_duplicates(conn, discovery_id, facts, private)
    return int(discovery_id), previous is None


def _merge_discoveries(conn: sqlite3.Connection, target: int, other: int) -> bool:
    """Merge only when neither canonical nor provider identities conflict."""
    if target == other:
        return True
    jobs = [r[0] for r in conn.execute("SELECT canonical_job_id FROM discovered_jobs WHERE id IN (?,?) AND canonical_job_id IS NOT NULL", (target, other))]
    providers = [r[0] for r in conn.execute("SELECT value FROM discovery_identities WHERE kind='provider' AND discovery_id IN (?,?)", (target, other))]
    by_provider: dict[str, set[str]] = {}
    for value in providers:
        provider, _, ext = value.partition(":")
        by_provider.setdefault(provider, set()).add(ext)
    if len(set(jobs)) > 1 or any(len(values) > 1 for values in by_provider.values()):
        return False
    private_only = not bool(conn.execute("SELECT 1 FROM job_observations WHERE discovery_id=? AND private=0", (other,)).fetchone())
    conn.execute("UPDATE job_observations SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE discovery_identities SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("UPDATE discovery_redirects SET discovery_id=? WHERE discovery_id=?", (target, other))
    conn.execute("DELETE FROM discovery_duplicates WHERE left_id=? OR right_id=?", (other, other))
    conn.execute("DELETE FROM discovery_public WHERE discovery_id=?", (other,))
    conn.execute("DELETE FROM discovery_private WHERE discovery_id=?", (other,))
    conn.execute("DELETE FROM discovered_jobs WHERE id=?", (other,))
    conn.execute("INSERT OR REPLACE INTO discovery_redirects(old_id,discovery_id,private) VALUES(?,?,?)", (other, target, int(private_only)))
    if jobs:
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=? WHERE id=?", (jobs[0], target))
    refresh_projection(conn, target)
    return True


def _possible_duplicates(conn: sqlite3.Connection, discovery_id: int, facts: dict[str, Any], private: bool) -> None:
    company = str(facts.get("company") or "").strip().casefold()
    title = str(facts.get("title") or "").strip().casefold()
    if not company or not title:
        return
    table = "discovery_private" if private else "discovery_public"
    matched = 0
    for row in conn.execute(f"SELECT discovery_id,title,company FROM {table} WHERE discovery_id != ? AND lower(company)=? ORDER BY discovery_id", (discovery_id, company)):
        if row[1] and SequenceMatcher(None, title, row[1].strip().casefold()).ratio() >= .85:
            a, b = sorted((discovery_id, row[0]))
            conn.execute("""INSERT INTO discovery_duplicates(left_id,right_id,evidence,private) VALUES(?,?,?,?)
                ON CONFLICT(left_id,right_id) DO UPDATE SET private=min(private,excluded.private)""",
                (a, b, "similar company and title; identity unconfirmed", int(private)))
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
    for private, table in ((False, "discovery_public"), (True, "discovery_private")):
        rows = conn.execute("SELECT * FROM job_observations WHERE discovery_id=? AND (private=0 OR ?=1) ORDER BY authoritative DESC, last_seen_at DESC,id DESC", (discovery_id, int(private))).fetchall()
        if not rows:
            conn.execute(f"DELETE FROM {table} WHERE discovery_id=?", (discovery_id,))
            continue
        # Fill individual facts in priority order and keep the source of each value.
        facts: dict[str, Any] = {}
        provenance: dict[str, str] = {}
        for row in rows:
            for key, value in json.loads(row["facts_json"]).items():
                if key not in facts and value not in (None, ""):
                    facts[key] = value
                    provenance[key] = row["source_id"]
        classification = classify_job(facts)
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
            if explicit_status in {"closed", "unavailable", "discovered", "unverified"}:
                status = explicit_status
        first_observed = _earliest_timestamp([r["observed_at"] for r in rows])
        discovered = facts.get("discovered_at")
        first_discovered = _earliest_timestamp([first_observed, str(discovered)]) if discovered else first_observed
        result = facts | {"discovery_id": discovery_id, "canonical_job_id": canonical,
            "first_observed": first_observed, "last_observed": latest,
            "first_discovered": first_discovered,
            "verification_status": "employer_observed" if official else "unverified", "discovery_status": status,
            "verified_last_observed": verified_last,
            "role_family": role_family, "secondary_role_families": secondary_roles, "seniority": seniority,
            "classification_provenance": "manual" if manual else "deterministic",
            "filter_outcome": next((r["outcome"] for r in rows if r["outcome"]), None),
            "filter_reasons": json.loads(next((r["reasons_json"] for r in rows if r["outcome"]), "[]")),
            "sources": sorted({r["source_id"] for r in rows}), "field_provenance": provenance}
        metadata = " ".join(str(result.get(k) or "") for k in ("location", "remote_type", "employment_type", "role_family", "seniority", "filter_reasons"))
        if private:
            # Search authorized supplemental job facts without promoting them over ATS facts.
            for row in rows:
                if row["private"]:
                    supplemental = json.loads(row["facts_json"])
                    metadata += " " + " ".join(str(supplemental.get(key) or "") for key in
                                               ("title", "company", "description", "location", "employment_type", "salary_text"))
        conn.execute(f"""INSERT INTO {table}(discovery_id,title,company,description,metadata,payload) VALUES(?,?,?,?,?,?)
            ON CONFLICT(discovery_id) DO UPDATE SET title=excluded.title,company=excluded.company,description=excluded.description,metadata=excluded.metadata,payload=excluded.payload""",
            (discovery_id, result.get("title"), result.get("company"), result.get("description"), metadata, json.dumps(result)))


def backfill_canonical(conn: sqlite3.Connection) -> None:
    for row in conn.execute("SELECT * FROM jobs WHERE id NOT IN (SELECT canonical_job_id FROM discovered_jobs WHERE canonical_job_id IS NOT NULL)").fetchall():
        facts = canonical_facts(dict(row))
        add_observation(conn, facts, source_type="canonical_import", source_id=row["source_id"] or "canonical:unattributed", document_id=str(row["id"]), canonical_job_id=row["id"])


def search(*, query: str | None = None, company: str | None = None, role_family: str | None = None,
           source: str | None = None, remote: bool | None = None, location: str | None = None,
           employment_type: str | None = None, discovery_status: str | None = None,
           filter_outcome: str | None = None, date_from: str | None = None, date_to: str | None = None,
           limit: int = 20, offset: int = 0, include_private: bool = False,
           sort_by: str = "relevance", include_eligibility: bool = False) -> dict[str, Any]:
    from . import db
    from .services import ServiceError
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000 or sort_by not in {"relevance", "recent", "fit"}:
        raise ServiceError("invalid_arguments", "Invalid pagination or sort order.")
    try:
        from datetime import date
        start = date.fromisoformat(date_from) if date_from else None
        end = date.fromisoformat(date_to) if date_to else None
        if start and end and start > end:
            raise ValueError("date range reversed")
    except ValueError as exc:
        raise ServiceError("invalid_arguments", "Date range must contain valid ordered ISO dates.") from exc
    table = "discovery_private" if include_private else "discovery_public"
    fts = table + "_fts"
    where, values = [], []
    if query:
        where.append(f"{fts} MATCH ?")
        values.append(query)
    for path, value in (("company", company), ("role_family", role_family), ("filter_outcome", filter_outcome), ("employment_type", employment_type)):
        if value is not None:
            where.append("lower(json_extract(p.payload, ?)) = lower(?)")
            values += ["$." + path, value]
    if discovery_status:
        where.append("""(CASE WHEN json_extract(p.payload,'$.verification_status')='employer_observed'
            AND json_extract(p.payload,'$.discovery_status') IN ('open','stale')
            AND julianday(json_extract(p.payload,'$.verified_last_observed')) < julianday('now','-30 days')
            THEN 'stale' ELSE json_extract(p.payload,'$.discovery_status') END) = ?""")
        values.append(discovery_status)
    if source:
        where.append("EXISTS (SELECT 1 FROM json_each(p.payload,'$.sources') WHERE value=?)")
        values.append(source)
    if location:
        where.append("instr(lower(COALESCE(json_extract(p.payload,'$.location'),'')),lower(?)) > 0")
        values.append(location)
    if remote is not None:
        where.append("json_extract(p.payload,'$.remote') = ?")
        values.append(int(remote))
    for op, value in ((">=", date_from), ("<=", date_to)):
        if value:
            where.append(f"substr(json_extract(p.payload,'$.last_observed'),1,10) {op} ?")
            values.append(value)
    sql_from = f" FROM {table} p" + (f" JOIN {fts} ON {fts}.rowid=p.discovery_id" if query else "")
    clause = " WHERE " + " AND ".join(where) if where else ""
    order = f"bm25({fts}), p.discovery_id" if query and sort_by == "relevance" else "json_extract(p.payload,'$.last_observed') DESC,p.discovery_id"
    try:
        with closing(db.connect(mode="ro")) as conn:
            total = conn.execute("SELECT count(*)" + sql_from + clause, values).fetchone()[0]
            if sort_by == "fit":
                import heapq
                from .learn import load_learned_weights
                from .score import score_job_fit_v1
                from .services import selected_profile
                profile, weights = selected_profile(), load_learned_weights()
                def scored():
                    for row in conn.execute("SELECT p.payload" + sql_from + clause, values):
                        item = _availability(json.loads(row[0]))
                        item["primary_role_family"] = item["role_family"]
                        item["canonical_seniority"] = item["seniority"]
                        item["fit_score"], _ = score_job_fit_v1(item, learned_weights=weights, profile=profile)
                        yield item
                ranked = heapq.nsmallest(offset + limit, scored(), key=lambda item: (-item["fit_score"], item["discovery_id"]))
                items = ranked[offset:offset + limit]
            else:
                rows = conn.execute("SELECT p.payload" + sql_from + clause + f" ORDER BY {order} LIMIT ? OFFSET ?", [*values, limit, offset]).fetchall()
                items = [_availability(json.loads(row[0])) for row in rows]
    except sqlite3.OperationalError as exc:
        if query:
            raise ServiceError("invalid_arguments", "Invalid FTS query; use words or quoted phrases.") from exc
        raise
    if include_eligibility:
        from .eligibility import assess_eligibility, load_applicant
        from .services import selected_profile
        applicant, raw = load_applicant()
        profile = selected_profile()
        for item in items:
            item["eligibility"] = assess_eligibility(item, applicant, profile, raw).model_dump()
    return {"items": items, "total": total, "limit": limit, "offset": offset,
            "next_offset": offset + limit if offset + limit < total else None}


def get_discovery(discovery_id: int, *, include_private: bool = False) -> dict[str, Any]:
    from . import db
    from .services import ServiceError
    table = "discovery_private" if include_private else "discovery_public"
    redirect = db.fetch_one("SELECT discovery_id FROM discovery_redirects WHERE old_id=? AND (private=0 OR ?=1)", (discovery_id, int(include_private)))
    if redirect:
        discovery_id = redirect[0]
    row = db.fetch_one(f"SELECT payload FROM {table} WHERE discovery_id=?", (discovery_id,))
    if not row:
        raise ServiceError("unknown_job", "Discovery not found or not visible with current permissions.")
    return _availability(json.loads(row[0]))


def _availability(value: dict[str, Any]) -> dict[str, Any]:
    timestamp = value.get("verified_last_observed")
    if value.get("verification_status") == "employer_observed" and value.get("discovery_status") in {"open", "stale"} and timestamp:
        try:
            observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - observed > timedelta(days=30):
                value["discovery_status"] = "stale"
            else:
                value["discovery_status"] = "open"
        except (ValueError, TypeError):
            value["discovery_status"] = "unverified"
    return value


def get_evidence(discovery_id: int, *, include_private: bool = False, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    from . import db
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
    return {"items": items, "total": total, "limit": limit, "offset": offset, "next_offset": offset + limit if offset + limit < total else None, "possible_duplicates": duplicates, "possible_duplicates_truncated": len(links) > 100, "conflicts": conflicts, "conflicts_truncated": total > 1000}


def reindex() -> dict[str, str]:
    from . import db
    with closing(db.connect(mode="rw")) as conn, conn:
        for table in ("discovery_public_fts", "discovery_private_fts"):
            conn.execute(f"INSERT INTO {table}({table}) VALUES('rebuild')")
            conn.execute(f"INSERT INTO {table}({table},rank) VALUES('integrity-check',1)")
    return {"status": "ok"}


def check() -> dict[str, str]:
    from . import db
    with closing(db.connect(mode="rw")) as conn, conn:
        for table in ("discovery_public_fts", "discovery_private_fts"):
            conn.execute(f"INSERT INTO {table}({table},rank) VALUES('integrity-check',1)")
    return {"status": "ok"}


def promote(discovery_id: int) -> dict[str, Any]:
    from . import db
    from .services import ServiceError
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
        job_id = existing[0] if existing else db.insert_job(facts | {"source_id": obs["source_id"]}, review_status="new", connection=conn)
        conn.execute("UPDATE discovered_jobs SET canonical_job_id=? WHERE id=?", (job_id, discovery_id))
        refresh_projection(conn, discovery_id)
        return {"discovery_id": discovery_id, "job_id": job_id, "created": existing is None}
