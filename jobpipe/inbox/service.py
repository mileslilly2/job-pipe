"""Read-only Gmail synchronization with resumable, bounded local processing."""
from __future__ import annotations

from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any

try:
    import fcntl
except ImportError:  # The optional inbox connector requires POSIX locking.
    fcntl = None

import jobpipe.core.persistence as db
from jobpipe.discovery.index import _alert_identity, _possible_duplicates, add_observation, normalize_url, refresh_projection
from jobpipe.inbox.extraction import extract, normalize_card
from jobpipe.core.utils import now_iso, root_dir

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
DEFAULT_QUERY = '({"job alert" "jobs for you" "your application" "thank you for applying" "received your application" "interview" "assessment" "recruiter" "freelance opportunity"})'
EVENT_TYPES = {"application_confirmation", "assessment_invitation", "interview_invitation", "rejection", "offer", "followup_request"}
_workers: set[Any] = set()
_workers_lock = threading.Lock()


def _error(code: str, message: str) -> Exception:
    from jobpipe.core.errors import ServiceError
    return ServiceError(code, message)


@contextmanager
def _inbox_lock():
    if fcntl is None:
        raise _error("configuration_error", "Gmail inbox operations require POSIX file locking on this platform.")
    lock_path = root_dir() / "data" / ".inbox.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _error("operation_in_progress", "An inbox operation is already running.") from exc
        yield
    finally:
        os.close(fd)


def _locked(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        with _inbox_lock():
            return function(*args, **kwargs)
    return wrapper


def credential_path() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    workspace_id = hashlib.sha256(str(root_dir().resolve()).encode()).hexdigest()[:24]
    return base / "jobpipe" / "gmail" / (workspace_id + ".json")


def _secure_parent(path: Path) -> None:
    if os.name != "posix":
        raise _error("configuration_error", "Protected Gmail credential storage requires POSIX file permissions.")
    for parent in (path.parent.parent, path.parent):
        if parent.is_symlink():
            raise _error("configuration_error", "Credential directory must not be a symbolic link.")
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o077:
            raise _error("configuration_error", "Credential directory must be owned by the current user and mode 0700.")
    if path.is_symlink():
        raise _error("configuration_error", "Credential file must not be a symbolic link.")


def _write_credentials(value: str) -> None:
    path = credential_path()
    _secure_parent(path)
    fd, name = tempfile.mkstemp(prefix=".token-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _load_credentials() -> Any:
    path = credential_path()
    if os.name != "posix":
        raise _error("configuration_error", "Protected Gmail credential storage requires POSIX file permissions.")
    for parent in (path.parent.parent, path.parent):
        if not parent.is_dir() or parent.is_symlink() or parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o077:
            raise _error("configuration_error", "Gmail credential directory is missing or is not private.")
    if not path.is_file() or path.is_symlink():
        raise _error("configuration_error", "Gmail is not connected. Run `jobpipe inbox connect` locally.")
    try:
        from google.oauth2.credentials import Credentials
    except ImportError as exc:
        raise _error("configuration_error", "Install the optional inbox dependencies with `pip install -e '.[inbox]'`.") from exc
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 1024 * 1024:
            raise _error("configuration_error", "Gmail credential file must be private and owned by the current user.")
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            fd = -1
            payload = json.load(stream)
        return Credentials.from_authorized_user_info(payload, [SCOPE])
    finally:
        if fd >= 0:
            os.close(fd)


@_locked
def connect(client_secrets: Path) -> dict[str, Any]:
    """Only the local CLI calls the interactive OAuth consent flow."""
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise _error("configuration_error", "Install the optional inbox dependencies with `pip install -e '.[inbox]'`.") from exc
    if not client_secrets.is_file() or client_secrets.is_symlink():
        raise _error("configuration_error", "OAuth desktop client file must be an existing regular file.")
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), [SCOPE], autogenerate_code_verifier=True)
        credentials = flow.run_local_server(host="127.0.0.1", port=0, open_browser=True, timeout_seconds=120)
    except Exception:
        raise _error("configuration_error", "Google OAuth connection failed; check the desktop client configuration and retry.") from None
    try:
        if not credentials.refresh_token:
            raise _error("configuration_error", "Google did not provide an offline refresh token; reconnect with consent.")
        provider = GmailProvider(credentials)
        profile = provider.profile()
        account_ref = hashlib.sha256(profile["emailAddress"].strip().lower().encode()).hexdigest()
        with closing(db.connect(mode="rw")) as conn, conn:
            current = conn.execute("SELECT account_ref FROM inbox_account WHERE id=1").fetchone()
            if current and current[0] and current[0] != account_ref:
                raise _error("invalid_state_transition", "A different account is configured; purge its local inbox data before connecting another account.")
            _write_credentials(credentials.to_json())
            conn.execute("""INSERT INTO inbox_account(id,account_ref,status,query,labels_json) VALUES(1,?,'connected',?,'[]')
                ON CONFLICT(id) DO UPDATE SET account_ref=excluded.account_ref,status='connected',error=NULL""", (account_ref, DEFAULT_QUERY))
    except Exception as exc:
        if hasattr(exc, "code"):
            raise
        raise _error("configuration_error", "Gmail connection could not be stored securely; check local setup.") from None
    return {"connected": True, "scope": SCOPE}


class GmailProvider:
    """Fixed Gmail read endpoints; no arbitrary URL or mailbox mutation interface."""
    def __init__(self, credentials: Any) -> None:
        try:
            import httplib2
            from google_auth_httplib2 import AuthorizedHttp
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise _error("configuration_error", "Install the optional inbox dependencies with `pip install -e '.[inbox]'`.") from exc
        self.credentials = credentials
        self.api = build("gmail", "v1", http=AuthorizedHttp(credentials, http=httplib2.Http(timeout=15)), cache_discovery=False, static_discovery=True)

    def _execute(self, request: Any) -> Any:
        for attempt in range(4):
            try:
                return request.execute(num_retries=0)
            except Exception as exc:
                status = getattr(getattr(exc, "resp", None), "status", None)
                if status == 404:
                    raise
                rate_limited = False
                if status == 403:
                    try:
                        body = json.loads(getattr(exc, "content", b"{}"))
                        rate_limited = any(item.get("reason") in {"rateLimitExceeded", "userRateLimitExceeded"} for item in body.get("error", {}).get("errors", []))
                    except (ValueError, TypeError, AttributeError):
                        pass
                if (status in (401, 403) and not rate_limited) or type(exc).__name__ == "RefreshError":
                    error = _error("configuration_error", "Gmail authorization is expired or revoked; reconnect locally.")
                    error.inbox_error = "authorization_error"
                    raise error from exc
                transient = status in (429, 500, 502, 503, 504) or rate_limited or isinstance(exc, (TimeoutError, OSError))
                if not transient or attempt == 3:
                    raise _error("configuration_error", "Gmail request failed; check connection and authorization.") from exc
                time.sleep(min(2 ** attempt, 4))
        raise AssertionError("unreachable")

    def profile(self) -> dict[str, Any]:
        return self._execute(self.api.users().getProfile(userId="me"))

    def list_messages(self, query: str, labels: list[str], page_token: str | None) -> dict[str, Any]:
        return self._execute(self.api.users().messages().list(userId="me", q=query, labelIds=labels or None, maxResults=100, pageToken=page_token))

    def get_message(self, message_id: str) -> dict[str, Any]:
        # Gmail omits attachment bodies in FULL, but bound message size before fetching it.
        metadata = self._execute(self.api.users().messages().get(userId="me", id=message_id, format="metadata", metadataHeaders=["From", "Subject"]))
        if int(metadata.get("sizeEstimate") or 0) > 2 * 1024 * 1024:
            metadata["jobpipe_limited"] = True
            return metadata
        return self._execute(self.api.users().messages().get(userId="me", id=message_id, format="full"))

    def history(self, history_id: str, page_token: str | None = None) -> dict[str, Any]:
        return self._execute(self.api.users().history().list(userId="me", startHistoryId=history_id, pageToken=page_token, maxResults=100))


@_locked
def disconnect() -> dict[str, Any]:
    path = credential_path()
    revoked = False
    if path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise _error("configuration_error", "Credential directory must not be a symbolic link.")
    if path.is_symlink():
        path.unlink()
    elif path.is_file():
        try:
            from urllib.parse import urlencode
            from urllib.request import Request, urlopen
            credentials = _load_credentials()
            token = credentials.refresh_token or credentials.token
            if token:
                request = Request("https://oauth2.googleapis.com/revoke", data=urlencode({"token": token}).encode(), method="POST")
                with urlopen(request, timeout=10) as response:
                    revoked = response.status == 200
        except Exception:
            revoked = False
        path.unlink()
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("UPDATE inbox_account SET status='disconnected',error=NULL WHERE id=1")
    return {"connected": False, "revoked": revoked}


def status() -> dict[str, Any]:
    """Return sanitized connection, checkpoint, and synchronization status.

    Returns:
        A mapping with connection state, latest success time, cursor state,
        aggregate counts, and a bounded error code. Credential contents are
        never included.
    """
    row = db.fetch_one("SELECT account_ref,history_id,last_success,status,error,pending_json,counts_json FROM inbox_account WHERE id=1")
    if not row:
        return {"connected": False, "last_success": None, "cursor_status": "not_initialized", "status": "disconnected", "counts": {}, "error": None}
    path = credential_path()
    return {"connected": row["status"] != "disconnected" and row["error"] != "authorization_error" and path.is_file() and not path.is_symlink(), "last_success": row["last_success"],
            "cursor_status": "pending" if row["pending_json"] else "available" if row["history_id"] else "not_initialized",
            "status": row["status"], "counts": json.loads(row["counts_json"] or "{}"), "error": row["error"]}


@_locked
def configure(query: str, labels: list[str]) -> dict[str, Any]:
    """Store a bounded Gmail search scope when no sync is pending.

    Args:
        query: Gmail search query, at most 1000 characters.
        labels: Gmail label restrictions, at most 20 entries.

    Returns:
        The accepted query and labels.

    Raises:
        ServiceError: If the scope is empty or oversized, Gmail is disconnected,
            or an existing checkpoint must be completed first.
    """
    if (not query.strip() and not labels) or len(query) > 1000 or len(labels) > 20:
        raise _error("invalid_arguments", "Supply a bounded Gmail query or label restriction.")
    with closing(db.connect(mode="rw")) as conn, conn:
        row = conn.execute("SELECT pending_json FROM inbox_account WHERE id=1").fetchone()
        if not row:
            raise _error("configuration_error", "Connect Gmail before configuring the inbox.")
        if row[0]:
            raise _error("invalid_state_transition", "Finish the pending sync before changing its scope.")
        conn.execute("UPDATE inbox_account SET query=?,labels_json=? WHERE id=1", (query, json.dumps(labels)))
    return {"configured": True, "query": query, "labels": labels}


@_locked
def reset(*, forget_account: bool = False) -> dict[str, bool]:
    """Explicitly permit previously purged messages to be imported again."""
    with closing(db.connect(mode="rw")) as conn, conn:
        row = conn.execute("SELECT status FROM inbox_account WHERE id=1").fetchone()
        if not row:
            return {"reset": False, "account_forgotten": False}
        if forget_account and (row[0] != "disconnected" or credential_path().exists()):
            raise _error("invalid_state_transition", "Disconnect Gmail before forgetting its account.")
        if forget_account and conn.execute("SELECT 1 FROM inbox_messages WHERE suppressed=0 LIMIT 1").fetchone():
            raise _error("invalid_state_transition", "Purge retained inbox records before forgetting the account.")
        conn.execute("DELETE FROM inbox_messages WHERE suppressed=1")
        if forget_account:
            conn.execute("DELETE FROM inbox_account WHERE id=1")
        else:
            conn.execute("UPDATE inbox_account SET history_id=NULL,pending_json=NULL,last_success=NULL,scope_hash=NULL,error=NULL WHERE id=1")
    return {"reset": True, "account_forgotten": forget_account}


def messages(*, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Return one bounded page of retained classified inbox messages.

    Args:
        limit: Maximum row count requested by the caller.
        offset: Number of rows skipped in newest-first order.

    Returns:
        Message metadata and extraction evidence for classified rows; raw Gmail
        payloads and credentials are not returned.
    """
    total = db.fetch_one("SELECT count(*) FROM inbox_messages WHERE classification IS NOT NULL")[0]
    rows = db.fetch_all("SELECT message_id,thread_id,received_at,sender,subject,classification,evidence_json FROM inbox_messages WHERE classification IS NOT NULL ORDER BY received_at DESC,message_id LIMIT ? OFFSET ?", (limit, offset))
    items = [dict(row) | {"evidence": json.loads(row["evidence_json"] or "[]")} for row in rows]
    for item in items:
        item.pop("evidence_json")
    return {"items": items, "total": total, "limit": limit, "offset": offset, "next_offset": offset + limit if offset + limit < total else None}


def extraction_audit(*, sample: int = 10) -> dict[str, Any]:
    """Report quality without emitting message text or URLs."""
    rows = db.fetch_all("""SELECT p.discovery_id,p.payload FROM discovery_private p
        WHERE EXISTS (SELECT 1 FROM job_observations o WHERE o.discovery_id=p.discovery_id AND o.source_type='gmail')
        ORDER BY p.discovery_id""")
    counts = dict.fromkeys(("total", "missing_employer", "missing_location", "missing_posting_url",
        "missing_provider_identity", "contaminated_title", "possible_duplicates", "verified_identities",
        "unknown_role_family", "needs_review"), 0)
    examples = []
    categories = dict.fromkeys(("structured_complete", "structured_partial", "needs_review", "invalid_candidate"), 0)
    for row in rows:
        facts = json.loads(row["payload"])
        flags = []
        for field, metric in (("company", "missing_employer"), ("location", "missing_location"), ("source_url", "missing_posting_url")):
            if not facts.get(field):
                counts[metric] += 1
                flags.append(metric)
        if not _alert_identity(normalize_url(facts.get("source_url"))) and not facts.get("external_id"):
            counts["missing_provider_identity"] += 1
            flags.append("missing_provider_identity")
        if re.search(r"🏢|📍|🕐|\b(?:view this role|apply now)\b", facts.get("title") or "", re.I):
            counts["contaminated_title"] += 1
            flags.append("contaminated_title")
        if "ambiguous_logo_initial" in (facts.get("quality_flags") or []):
            flags.append("ambiguous_logo_initial")
        if facts.get("role_family") in (None, "other"):
            counts["unknown_role_family"] += 1
        if facts.get("verification_status") == "employer_observed":
            counts["verified_identities"] += 1
        if db.fetch_one("SELECT 1 FROM discovery_duplicates WHERE left_id=? OR right_id=? LIMIT 1", (row["discovery_id"], row["discovery_id"])):
            counts["possible_duplicates"] += 1
        if flags:
            counts["needs_review"] += 1
            if len(examples) < sample:
                examples.append({"discovery_id": row["discovery_id"], "flags": flags})
        if not facts.get("title"):
            categories["invalid_candidate"] += 1
        elif "contaminated_title" in flags or "ambiguous_logo_initial" in flags:
            categories["needs_review"] += 1
        elif flags:
            categories["structured_partial"] += 1
        else:
            categories["structured_complete"] += 1
        counts["total"] += 1
    return {"counts": counts, "quality_categories": categories, "review_sample": examples, "missing_fields_note": "Source absence and parser failure are unknown without refetch."}


def _retained_card_candidate(conn: Any, observation: Any, facts: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any] | None:
    """Recover marked fields only from this matched observation's own history."""
    history = [facts]
    history.extend(json.loads(row[0]) for row in conn.execute(
        "SELECT previous_facts_json FROM inbox_observation_revisions WHERE observation_id=? ORDER BY id DESC LIMIT 20", (observation["id"],)))
    retained = next((item for item in history if "🏢" in str(item.get("title") or "") and "📍" in str(item.get("title") or "")), None)
    if retained is None:
        return candidate
    parsed = normalize_card(retained["title"], retained.get("source_url") or candidate.get("source_url") or "")
    if not parsed.get("title") or not parsed.get("company") or not parsed.get("location"):
        return None
    def comparable(value: Any) -> str:
        return " ".join(str(value or "").split()).casefold()
    candidate_title = comparable(candidate.get("title"))
    recovered_title = comparable(parsed["title"])
    logo_title = recovered_title + " " + parsed["company"][0].casefold()
    if candidate_title not in {recovered_title, logo_title}:
        return None
    for field in ("company", "location", "employment_type"):
        if parsed.get(field):
            for other in (candidate.get(field), facts.get(field)):
                if other and comparable(other) != comparable(parsed[field]):
                    return None
    result = dict(candidate)
    provenance = dict(candidate.get("extraction_field_provenance") or {})
    evidence = {"source_type": "gmail", "extraction_method": "retained_observation_card_parser", "evidence_status": "email_derived_unverified"}
    if candidate_title != recovered_title:
        result["title"] = parsed["title"]
        provenance["title"] = evidence
    for field in ("company", "location", "employment_type"):
        if parsed.get(field) and not candidate.get(field):
            result[field] = parsed[field]
            provenance[field] = evidence
    result["extraction_field_provenance"] = provenance
    result["quality_flags"] = [flag for flag in candidate.get("quality_flags", [])
                               if not (flag == "missing_company" and result.get("company"))
                               and not (flag == "missing_location" and result.get("location"))]
    if "ambiguous_logo_initial" in parsed.get("quality_flags", []) and "ambiguous_logo_initial" not in result["quality_flags"]:
        result["quality_flags"].append("ambiguous_logo_initial")
    return result


@_locked
def reprocess(*, dry_run: bool = False, limit: int = 50, offset: int = 0, provider: Any = None) -> dict[str, Any]:
    """Refetch existing messages and revise only unambiguously matched observations."""
    if not 1 <= limit <= 1000 or offset < 0:
        raise _error("invalid_arguments", "Limit must be 1–1000 and offset must be nonnegative.")
    account = db.fetch_one("SELECT account_ref FROM inbox_account WHERE id=1")
    if not account or not account[0]:
        raise _error("configuration_error", "Connect Gmail before reprocessing.")
    account_ref = account[0]
    provider = provider or GmailProvider(_load_credentials())
    profile = provider.profile()
    if hashlib.sha256(str(profile.get("emailAddress") or "").strip().lower().encode()).hexdigest() != account_ref:
        raise _error("configuration_error", "Connected Gmail account does not match the workspace.")
    counts = dict.fromkeys(("selected", "corrected", "unchanged", "review", "failed", "identity_conflicts"), 0)
    proposals: list[dict[str, Any]] = []
    messages = db.fetch_all("""SELECT m.message_id FROM inbox_messages m WHERE m.account_ref=? AND m.suppressed=0
        AND EXISTS (SELECT 1 FROM job_observations o WHERE o.source_type='gmail' AND substr(o.document_id,1,length(m.account_ref||':'||m.message_id||':'))=m.account_ref||':'||m.message_id||':')
        ORDER BY m.message_id LIMIT ? OFFSET ?""", (account_ref, limit, offset))
    with ExitStack() as stack:
        source = stack.enter_context(closing(db.connect(mode="rw" if not dry_run else "ro")))
        if dry_run:
            conn = stack.enter_context(closing(sqlite3.connect(":memory:")))
            conn.row_factory = sqlite3.Row
            source.backup(conn)
        else:
            conn = source
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS inbox_observation_revisions (
                    id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL REFERENCES job_observations(id) ON DELETE CASCADE,
                    previous_facts_json TEXT NOT NULL, revised_at TEXT NOT NULL, extraction_version TEXT NOT NULL)""")
        for message in messages:
            counts["selected"] += 1
            mid = message[0]
            try:
                fetched = provider.get_message(mid)
                result = extract(fetched)
                if fetched.get("jobpipe_limited") or result["limited"]:
                    counts["review"] += 1
                    continue
            except Exception:
                counts["failed"] += 1
                continue
            prefix = f"{account_ref}:{mid}:"
            old = conn.execute("SELECT * FROM job_observations WHERE source_type='gmail' AND substr(document_id,1,?)=? ORDER BY id", (len(prefix), prefix)).fetchall()
            candidates = result["candidates"]
            # Historical multiple versions or changed card counts cannot be matched safely by position.
            if len(old) != len(candidates) or len({r['document_id'] for r in old}) != len(old):
                counts["review"] += 1
                continue
            pairs = []
            remaining = list(range(len(candidates)))
            for row in old:
                facts = json.loads(row["facts_json"])
                key = _alert_identity(normalize_url(facts.get("source_url")))
                matches = [i for i in remaining if key and _alert_identity(normalize_url(candidates[i].get("source_url"))) == key]
                if not key:
                    old_url = normalize_url(facts.get("source_url"))
                    matches = [i for i in remaining if old_url and normalize_url(candidates[i].get("source_url")) == old_url]
                if len(matches) != 1:
                    break
                i = matches[0]
                remaining.remove(i)
                pairs.append((row, facts, candidates[i]))
            if len(pairs) != len(old):
                counts["review"] += 1
                continue
            changes = []
            conflict = False
            review = False
            for row, facts, candidate in pairs:
                candidate = _retained_card_candidate(conn, row, facts, candidate)
                if candidate is None:
                    review = True
                    break
                new = dict(facts)
                for key in ("title", "company", "location", "remote_type", "employment_type", "salary_text", "source_url", "extraction_method", "extraction_version", "quality_flags", "extraction_field_provenance"):
                    if key in candidate:
                        new[key] = candidate[key]
                identity = _alert_identity(normalize_url(new.get("source_url")))
                existing = conn.execute("SELECT discovery_id FROM discovery_identities WHERE kind='alert_posting' AND value=?", (identity,)).fetchone() if identity else None
                if existing and existing[0] != row["discovery_id"]:
                    conflict = True
                    break
                if new != facts:
                    changes.append((row, new, identity))
            if review:
                counts["review"] += 1
                continue
            if conflict:
                counts["identity_conflicts"] += 1
                continue
            if not changes:
                counts["unchanged"] += 1
                continue
            try:
                with conn:
                    for row, new, identity in changes:
                        blob = json.dumps(new, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
                        fingerprint = hashlib.sha256((blob + json.dumps([row["outcome"], json.loads(row["reasons_json"] or "[]")], sort_keys=True)).encode()).hexdigest()
                        conn.execute("INSERT INTO inbox_observation_revisions(observation_id,previous_facts_json,revised_at,extraction_version) VALUES(?,?,?,?)", (row["id"], row["facts_json"], now_iso(), "0.3.2.1"))
                        conn.execute("UPDATE job_observations SET facts_json=?,fingerprint=?,source_url=? WHERE id=?", (blob, fingerprint, normalize_url(new.get("source_url")), row["id"]))
                        if identity:
                            conn.execute("INSERT OR IGNORE INTO discovery_identities(kind,value,discovery_id) VALUES('alert_posting',?,?)", (identity, row["discovery_id"]))
                        refresh_projection(conn, row["discovery_id"])
                        _possible_duplicates(conn, row["discovery_id"], new, True)
            except Exception:
                counts["failed"] += 1
                continue
            for row, new, _ in changes:
                old_facts = json.loads(row["facts_json"])
                proposals.append({"discovery_id": row["discovery_id"], "changed_fields": sorted(k for k in new if new.get(k) != old_facts.get(k))})
            counts["corrected"] += 1
    return {"dry_run": dry_run, "counts": counts, "proposals": proposals, "next_offset": offset + len(messages) if len(messages) == limit else None}


def _match_event(conn: Any, subject: str, text: str) -> tuple[int | None, str, list[str]]:
    content = (subject + " " + text).casefold()
    candidates: list[tuple[int, str]] = []
    for row in conn.execute("""SELECT j.id,j.company,j.title,j.external_id FROM jobs j JOIN applications a ON a.job_id=j.id
        WHERE a.applied_at IS NOT NULL OR a.status IN ('applied','interview','rejected','offer')"""):
        external = str(row["external_id"] or "")
        company = str(row["company"] or "").strip().casefold()
        title = str(row["title"] or "").strip().casefold()
        identifier = re.escape(external.casefold())
        has_reference = external and len(external) >= 5 and re.search(
            r"\b(?:job|posting|requisition|req|application|reference)\b.{0,40}(?<!\w)" + identifier + r"(?!\w)",
            content, re.I | re.S)
        if has_reference:
            candidates.append((row["id"], "posting identifier"))
        elif company and len(company) >= 3 and title and company in content and title in content:
            candidates.append((row["id"], "employer and exact role"))
    if len(candidates) == 1:
        return candidates[0][0], "strong", [candidates[0][1]]
    if candidates:
        return None, "ambiguous", [f"{len(candidates)} candidate applications"]
    return None, "unresolved", ["no stable application match"]


def _process(conn: Any, account_ref: str, message: dict[str, Any]) -> dict[str, int]:
    from jobpipe.inbox.extraction import decode_message
    message_id = str(message["id"])
    found = conn.execute("SELECT 1 FROM inbox_messages WHERE account_ref=? AND message_id=?", (account_ref, message_id)).fetchone()
    if found:
        return {"inspected": 1, "classified": 0, "discoveries": 0, "observations": 0, "observations_updated": 0, "events": 0}
    result = extract(message)
    category = result["classification"]
    if message.get("jobpipe_limited") or result["limited"]:
        result["evidence"].append("message was malformed or exceeded a content limit; review needed")
        if category == "unrelated":
            category = "other_employment"
    received = None
    if message.get("internalDate"):
        try:
            received = datetime.fromtimestamp(int(message["internalDate"]) / 1000, timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    relevant = category != "unrelated"
    conn.execute("""INSERT INTO inbox_messages(account_ref,message_id,thread_id,received_at,sender,subject,classification,evidence_json)
        VALUES(?,?,?,?,?,?,?,?)""", (account_ref, message_id, message.get("threadId") if relevant else None, received if relevant else None,
        result["sender"] if relevant else None, result["subject"] if relevant else None, category if relevant else None,
        json.dumps(result["evidence"]) if relevant else None))
    counts = {"inspected": 1, "classified": int(relevant), "discoveries": 0, "observations": 0, "observations_updated": 0, "events": 0}
    for i, facts in enumerate(result["candidates"]):
        address = parseaddr(result["sender"])[1]
        domain = address.rpartition("@")[2].lower()
        if not re.fullmatch(r"[a-z0-9.-]{1,253}", domain):
            domain = "unknown"
        facts["message_classification"] = category
        if received:
            facts["message_received_at"] = received
        if category in {"recruiter_outreach", "freelance_invitation"} and result["sender"]:
            facts["recruiter_contact"] = result["sender"]
        before = conn.execute("SELECT count(*) FROM discovered_jobs").fetchone()[0]
        _, created = add_observation(conn, facts, source_type="gmail", source_id="gmail:" + domain,
                                     document_id=f"{account_ref}:{message_id}:{i}", private=True)
        counts["discoveries"] += int(conn.execute("SELECT count(*) FROM discovered_jobs").fetchone()[0] > before)
        counts["observations"] += int(created)
        counts["observations_updated"] += int(not created)
    if category in EVENT_TYPES:
        text, _, _ = decode_message(message)
        job_id, confidence, evidence = _match_event(conn, result["subject"], text)
        conn.execute("""INSERT OR IGNORE INTO inbox_events(account_ref,message_id,event_type,candidate_job_id,evidence_json,confidence,received_at)
                        VALUES(?,?,?,?,?,?,?)""", (account_ref, message_id, category, job_id, json.dumps(result["evidence"] + evidence), confidence, received))
        counts["events"] = 1
    return counts


def sync(*, days: int = 30, dry_run: bool = False, max_messages: int = 200,
         query: str | None = None, labels: list[str] | None = None, provider: Any = None) -> dict[str, Any]:
    """Run bounded, read-only Gmail synchronization with a resumable checkpoint.

    Args:
        days: Lookback window in days (1–90).
        dry_run: Process a private SQLite copy without persisting observations,
            events, or cursor changes.
        max_messages: Per-invocation message cap (1–1000).
        query: Optional Gmail query override; defaults to the configured scope.
        labels: Optional Gmail label override; defaults to configured labels.
        provider: Injected provider for local tests. Production calls leave this
            unset and run the fixed-purpose worker.

    Returns:
        Completion status and bounded counts. Partial progress remains available
        to resume after the per-invocation 120-second deadline.

    Raises:
        ServiceError: For invalid scope, disconnected/mismatched accounts,
            worker failure, authorization failure, or timeout. Gmail operations
            remain read-only; only local checkpoints and derived evidence change.
    """
    if provider is None:
        # 1. Use a child process for production I/O so the hard deadline can
        #    stop a stuck provider while retaining committed local checkpoints.
        # A worker gives the network operation a hard wall-clock deadline, including retries.
        import subprocess
        import sys
        request = json.dumps({"days": days, "dry_run": dry_run, "max_messages": max_messages, "query": query, "labels": labels})
        process = subprocess.Popen([sys.executable, "-m", "jobpipe.inbox_worker"], stdin=subprocess.PIPE,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=root_dir(),
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        with _workers_lock:
            _workers.add(process)
        try:
            stdout, _ = process.communicate(input=request, timeout=120)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            if not dry_run:
                with closing(db.connect(mode="rw")) as conn, conn:
                    conn.execute("UPDATE inbox_account SET status='error',error='sync_timeout' WHERE id=1")
            raise _error("operation_timeout", "Inbox synchronization exceeded its 120-second deadline; committed progress is retained.") from exc
        finally:
            with _workers_lock:
                _workers.discard(process)
        try:
            result = json.loads(stdout)
        except (ValueError, TypeError) as exc:
            raise _error("configuration_error", "Inbox worker failed; check local inbox setup.") from exc
        if not result.get("ok"):
            raise _error(result.get("code", "configuration_error"), result.get("message", "Inbox synchronization failed."))
        return result["data"]
    # 2. The injected provider path stays in-process for deterministic tests;
    #    only a persistent sync takes the workspace lock and records progress.
    if dry_run:
        return _sync(days=days, dry_run=True, max_messages=max_messages, query=query, labels=labels, provider=provider)
    with _inbox_lock():
        try:
            return _sync(days=days, dry_run=False, max_messages=max_messages, query=query, labels=labels, provider=provider)
        except Exception as exc:
            if getattr(exc, "inbox_error", None) == "authorization_error":
                with closing(db.connect(mode="rw")) as conn, conn:
                    conn.execute("UPDATE inbox_account SET status='error',error='authorization_error' WHERE id=1")
            raise


def stop_workers() -> None:
    """Terminate Gmail workers owned by this server and retain committed progress."""
    with _workers_lock:
        processes = list(_workers)
    for process in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
    if processes:
        try:
            with closing(db.connect(mode="rw")) as conn, conn:
                conn.execute("UPDATE inbox_account SET status='error',error='sync_interrupted' WHERE id=1 AND status='running'")
        except Exception:
            pass


def _sync(*, days: int, dry_run: bool, max_messages: int,
          query: str | None, labels: list[str] | None, provider: Any) -> dict[str, Any]:
    if not 1 <= days <= 90 or not 1 <= max_messages <= 1000:
        raise _error("invalid_arguments", "days must be 1–90 and max_messages must be 1–1000.")
    account = db.fetch_one("SELECT * FROM inbox_account WHERE id=1")
    if not account or account["status"] == "disconnected" or not account["account_ref"]:
        raise _error("configuration_error", "Gmail is not connected. Connect it locally first.")
    provider = provider or GmailProvider(_load_credentials())
    selected_query = query if query is not None else (account["query"] if account["query"] is not None else DEFAULT_QUERY)
    selected_labels = labels if labels is not None else json.loads(account["labels_json"] or "[]")
    if (not selected_query.strip() and not selected_labels) or len(selected_query) > 1000 or len(selected_labels) > 20:
        raise _error("invalid_arguments", "A bounded Gmail search query or label restriction is required.")
    scope_hash = hashlib.sha256(json.dumps([selected_query, selected_labels, days], sort_keys=True).encode()).hexdigest()
    # Capture the high-water mark before listing. New arrivals are covered by the next sync.
    pending = json.loads(account["pending_json"]) if account["pending_json"] and not dry_run else None
    if pending and pending["scope_hash"] != scope_hash:
        raise _error("invalid_state_transition", "Finish the pending inbox sync before changing its scope.")
    gap = False
    profile = provider.profile()
    account_ref = hashlib.sha256(str(profile.get("emailAddress") or "").strip().lower().encode()).hexdigest()
    if not profile.get("emailAddress") or account_ref != account["account_ref"]:
        raise _error("configuration_error", "Connected Gmail account does not match the configured workspace account.")
    if not pending:
        current = str(profile["historyId"])
        incremental = bool(account["history_id"] and account["scope_hash"] == scope_hash)
        if account["history_id"] and not incremental:
            gap = True
        started = datetime.now(timezone.utc)
        after = int((started - timedelta(days=days)).timestamp())
        before = int(started.timestamp()) + 1
        query_prefix = f"({selected_query}) " if selected_query.strip() else ""
        recovery_query = f"{query_prefix}after:{after} before:{before}"
        search_query = f"{query_prefix}before:{before}" if incremental else recovery_query
        pending = {"scope_hash": scope_hash, "checkpoint": current, "query": search_query, "recovery_query": recovery_query, "labels": selected_labels,
                   "page_token": None, "ids": [], "next_page": None, "started": False, "gap": gap,
                   "phase": "history" if incremental else "messages", "history_start": account["history_id"] if incremental else None,
                   "history_token": None, "changed_ids": [] if incremental else None}
    counts = {"inspected": 0, "classified": 0, "discoveries": 0, "observations": 0, "observations_updated": 0, "events": 0}
    pending.setdefault("totals", dict(counts))
    deadline = time.monotonic() + 120
    try:
        with closing(db.connect(mode="rw" if not dry_run else "ro")) as conn:
            # A private in-memory copy makes dry-run apply identical deduplication rules.
            if dry_run:
                memory = __import__("sqlite3").connect(":memory:")
                memory.row_factory = __import__("sqlite3").Row
                conn.backup(memory)
                work = memory
            else:
                work = conn
            try:
                def save_pending() -> None:
                    if not dry_run:
                        with work:
                            work.execute("UPDATE inbox_account SET status='running',pending_json=?,counts_json=?,error=NULL WHERE id=1", (json.dumps(pending), json.dumps(pending["totals"])))

                while pending.get("phase") == "history" and time.monotonic() < deadline:
                    try:
                        history = provider.history(pending["history_start"], pending.get("history_token"))
                    except Exception as exc:
                        if getattr(getattr(exc, "resp", None), "status", None) != 404:
                            raise
                        pending.update(phase="messages", changed_ids=None, gap=True, history_token=None,
                                       query=pending.get("recovery_query", pending["query"]))
                        save_pending()
                        break
                    changed = set(pending["changed_ids"])
                    for entry in history.get("history", []):
                        for item in entry.get("messages", []):
                            if item.get("id"):
                                changed.add(str(item["id"]))
                        for name in ("messagesAdded", "labelsAdded"):
                            for item in entry.get(name, []):
                                if item.get("message", {}).get("id"):
                                    changed.add(str(item["message"]["id"]))
                    pending["changed_ids"] = sorted(changed)
                    if len(changed) > 30000:
                        pending.update(phase="messages", changed_ids=None, gap=True, history_token=None,
                                       query=pending.get("recovery_query", pending["query"]))
                        save_pending()
                        break
                    pending["history_token"] = history.get("nextPageToken")
                    if not pending["history_token"]:
                        pending["phase"] = "messages"
                    save_pending()
                while counts["inspected"] < max_messages and time.monotonic() < deadline:
                    if pending.get("phase") == "history":
                        break
                    if pending.get("changed_ids") == []:
                        pending["started"] = True
                        break
                    if not pending["ids"]:
                        if pending["started"] and not pending["page_token"]:
                            break
                        page = provider.list_messages(pending["query"], pending["labels"], pending["page_token"])
                        changed = set(pending["changed_ids"]) if pending.get("changed_ids") is not None else None
                        pending["ids"] = [str(m["id"]) for m in page.get("messages", []) if changed is None or str(m["id"]) in changed]
                        pending["next_page"] = page.get("nextPageToken")
                        pending["started"] = True
                        if not pending["ids"]:
                            pending["page_token"] = pending["next_page"]
                            save_pending()
                            if not pending["page_token"]:
                                break
                            continue
                    message_id = pending["ids"][0]
                    try:
                        message = provider.get_message(message_id)
                    except Exception as exc:
                        if getattr(getattr(exc, "resp", None), "status", None) != 404:
                            raise
                        # A disappeared message cannot be inspected; make the gap explicit.
                        message = {"id": message_id, "payload": {}, "jobpipe_limited": True}
                        pending["gap"] = True
                    next_pending = dict(pending)
                    next_pending["ids"] = pending["ids"][1:]
                    if not next_pending["ids"]:
                        next_pending["page_token"] = next_pending["next_page"]
                    with work:
                        delta = _process(work, account["account_ref"], message)
                        next_counts = {key: counts[key] + delta[key] for key in counts}
                        next_pending["totals"] = {key: pending["totals"].get(key, 0) + delta[key] for key in counts}
                        if not dry_run:
                            work.execute("UPDATE inbox_account SET status='running',pending_json=?,counts_json=?,error=NULL WHERE id=1", (json.dumps(next_pending), json.dumps(next_pending["totals"])))
                    pending = next_pending
                    counts = next_counts
                complete = pending.get("phase") != "history" and pending["started"] and not pending["ids"] and not pending["page_token"]
                if not dry_run:
                    with work:
                        work.execute("""UPDATE inbox_account SET status=?,history_id=CASE WHEN ? THEN ? ELSE history_id END,
                            last_success=CASE WHEN ? THEN ? ELSE last_success END,pending_json=?,counts_json=?,scope_hash=?,error=? WHERE id=1""",
                            ("connected" if complete else "partial", complete, pending["checkpoint"], complete, now_iso(),
                             None if complete else json.dumps(pending), json.dumps(pending["totals"]), scope_hash,
                             "bounded_resync_coverage_gap" if pending["gap"] else None))
                    if hasattr(provider, "credentials"):
                        _write_credentials(provider.credentials.to_json())
                return {"dry_run": dry_run, "status": "complete" if complete else "partial", "counts": counts, "total_counts": pending["totals"], "coverage_gap": pending["gap"]}
            finally:
                if dry_run:
                    work.close()
    except Exception:
        if not dry_run:
            with closing(db.connect(mode="rw")) as conn, conn:
                conn.execute("UPDATE inbox_account SET status='error',error='sync_failed',pending_json=? WHERE id=1", (json.dumps(pending),))
        raise


def events(*, event_type: str | None = None, review_status: str | None = None, job_id: int | None = None,
           date_from: str | None = None, date_to: str | None = None, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    from datetime import date
    try:
        start = date.fromisoformat(date_from) if date_from else None
        end = date.fromisoformat(date_to) if date_to else None
        if start and end and start > end:
            raise ValueError("date range reversed")
    except ValueError as exc:
        raise _error("invalid_arguments", "Date range must contain valid ordered ISO dates.") from exc
    clauses, params = [], []
    for field, value in (("event_type", event_type), ("review_status", review_status), ("candidate_job_id", job_id)):
        if value is not None:
            clauses.append(field + "=?")
            params.append(value)
    for operator, value in ((">=", date_from), ("<=", date_to)):
        if value:
            clauses.append("substr(received_at,1,10) " + operator + " ?")
            params.append(value)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = db.fetch_one("SELECT count(*) FROM inbox_events" + where, tuple(params))[0]
    rows = db.fetch_all("SELECT * FROM inbox_events" + where + " ORDER BY received_at DESC,id DESC LIMIT ? OFFSET ?", tuple(params + [limit, offset]))
    items = [{k: row[k] for k in ("id", "message_id", "event_type", "candidate_job_id", "confidence", "received_at", "review_status")} | {"evidence": json.loads(row["evidence_json"])} for row in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset, "next_offset": offset + limit if offset + limit < total else None}


@_locked
def purge(message_id: str | None = None) -> dict[str, int]:
    with closing(db.connect(mode="rw")) as conn, conn:
        account = conn.execute("SELECT account_ref FROM inbox_account WHERE id=1").fetchone()
        if not account:
            return {"messages": 0, "observations": 0}
        ids = [row[0] for row in conn.execute("SELECT message_id FROM inbox_messages WHERE account_ref=?" + (" AND message_id=?" if message_id else ""), (account[0], message_id) if message_id else (account[0],))]
        observations = 0
        for mid in ids:
            prefix = f"{account[0]}:{mid}:"
            affected = [r[0] for r in conn.execute("SELECT DISTINCT discovery_id FROM job_observations WHERE private=1 AND substr(document_id,1,?)=?", (len(prefix), prefix))]
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inbox_observation_revisions'").fetchone():
                conn.execute("DELETE FROM inbox_observation_revisions WHERE observation_id IN (SELECT id FROM job_observations WHERE private=1 AND substr(document_id,1,?)=?)", (len(prefix), prefix))
            observations += conn.execute("DELETE FROM job_observations WHERE private=1 AND substr(document_id,1,?)=?", (len(prefix), prefix)).rowcount
            conn.execute("DELETE FROM inbox_events WHERE account_ref=? AND message_id=?", (account[0], mid))
            conn.execute("UPDATE inbox_messages SET thread_id=NULL,received_at=NULL,sender=NULL,subject=NULL,classification=NULL,evidence_json=NULL,suppressed=1 WHERE account_ref=? AND message_id=?", (account[0], mid))
            for ident in affected:
                conn.execute("DELETE FROM discovery_duplicates WHERE private=1 AND (left_id=? OR right_id=?)", (ident, ident))
                remaining = conn.execute("SELECT facts_json FROM job_observations WHERE discovery_id=? AND private=1", (ident,)).fetchall()
                retained_refs = set()
                for row in remaining:
                    facts = json.loads(row[0])
                    ref = _alert_identity(normalize_url(facts.get("apply_url") or facts.get("source_url")))
                    if ref:
                        retained_refs.add(ref)
                for row in conn.execute("SELECT value FROM discovery_identities WHERE discovery_id=? AND kind='alert_posting'", (ident,)).fetchall():
                    if row[0] not in retained_refs:
                        conn.execute("DELETE FROM discovery_identities WHERE kind='alert_posting' AND value=?", (row[0],))
                if not remaining:
                    conn.execute("DELETE FROM discovery_redirects WHERE discovery_id=? AND private=1", (ident,))
                refresh_projection(conn, ident)
                if not conn.execute("SELECT 1 FROM job_observations WHERE discovery_id=?", (ident,)).fetchone():
                    conn.execute("DELETE FROM discovery_duplicates WHERE left_id=? OR right_id=?", (ident, ident))
                    conn.execute("DELETE FROM discovery_identities WHERE discovery_id=?", (ident,))
                    conn.execute("DELETE FROM discovered_jobs WHERE id=? AND canonical_job_id IS NULL", (ident,))
        return {"messages": len(ids), "observations": observations}
