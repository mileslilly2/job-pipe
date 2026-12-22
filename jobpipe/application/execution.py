"""Supervised, persistent application execution for one Greenhouse form variant."""
from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import uuid
from typing import Any

import jobpipe.core.persistence as db
from jobpipe.application.browser_contract import BrowserAdapter, HumanIntervention, validate_greenhouse_url
from jobpipe.core.utils import now_iso, root_dir

ALLOWED_STATES = {
    "created", "inspecting", "filling", "needs_information", "needs_human_intervention",
    "awaiting_review", "approved_for_submission", "submitting", "submission_uncertain",
    "confirmed_submitted", "cancelled", "failed",
}
TERMINAL_STATES = {"confirmed_submitted", "cancelled"}
SUPPORTED_FILE_SUFFIXES = {".pdf", ".doc", ".docx"}
GRANT_TTL = timedelta(minutes=5)


_adapter_factory: Any = None
_adapter_instance: Any = None


def set_adapter_factory(factory: Any) -> None:
    """Replace the browser adapter factory; intended for deterministic local acceptance tests."""
    global _adapter_factory, _adapter_instance
    _adapter_factory = factory
    _adapter_instance = None


def _adapter() -> BrowserAdapter:
    global _adapter_instance
    if _adapter_factory is not None:
        if _adapter_instance is None:
            _adapter_instance = _adapter_factory()
        return _adapter_instance
    from jobpipe.application.greenhouse_browser import PlaywrightGreenhouseAdapter
    if _adapter_instance is None:
        _adapter_instance = PlaywrightGreenhouseAdapter()
    return _adapter_instance


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _valid_document(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size > 20_000_000:
            return False
        with path.open("rb") as stream:
            header = stream.read(8)
        suffix = path.suffix.lower()
        return ((suffix == ".pdf" and header.startswith(b"%PDF-"))
                or (suffix == ".docx" and header.startswith(b"PK\x03\x04"))
                or (suffix == ".doc" and header.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))))
    except OSError:
        return False


def _parse(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for key in ("form_json", "answers_json", "outstanding_json", "intervention_json", "review_snapshot_json", "confirmation_json"):
        item[key.removesuffix("_json")] = json.loads(item.pop(key)) if item.get(key) else None
    item["submission_authorized"] = bool(item.pop("live_grant", 0))
    return item


def _session(conn: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM application_execution_sessions WHERE id=?", (session_id,)).fetchone()
    if not row:
        raise ValueError("Unknown application execution session")
    return row


def _event(conn: sqlite3.Connection, session_id: str, event: str, state: str, details: dict[str, Any] | None = None) -> None:
    conn.execute("INSERT INTO application_execution_events(session_id,event_type,state,detail_json,created_at) VALUES(?,?,?,?,?)",
                 (session_id, event, state, _json(details or {}), now_iso()))


def _set(conn: sqlite3.Connection, session_id: str, state: str, *, action: str, **values: Any) -> None:
    row = _session(conn, session_id)
    old = row["state"]
    transitions = {
        "created": {"inspecting", "cancelled", "failed", "needs_information"},
        "inspecting": {"inspecting", "filling", "needs_information", "needs_human_intervention", "failed", "cancelled"},
        "filling": {"filling", "needs_information", "needs_human_intervention", "awaiting_review", "failed", "cancelled"},
        "needs_information": {"inspecting", "filling", "needs_information", "needs_human_intervention", "awaiting_review", "cancelled", "failed"},
        "needs_human_intervention": {"inspecting", "filling", "needs_information", "needs_human_intervention", "awaiting_review", "cancelled", "failed"},
        "awaiting_review": {"filling", "needs_information", "awaiting_review", "approved_for_submission", "cancelled", "failed"},
        "approved_for_submission": {"submitting", "filling", "awaiting_review", "cancelled", "failed"},
        "submitting": {"confirmed_submitted", "submission_uncertain", "awaiting_review", "needs_human_intervention", "failed"},
        "submission_uncertain": {"submission_uncertain", "confirmed_submitted", "cancelled"},
        "failed": {"inspecting", "filling", "cancelled"},
        "confirmed_submitted": set(), "cancelled": set(),
    }
    if state not in ALLOWED_STATES or state not in transitions.get(old, set()):
        raise ValueError(f"Invalid application execution transition: {old} -> {state}")
    assignments = {"state": state, "last_action": action, "updated_at": now_iso(), **values}
    sql = ",".join(f"{key}=?" for key in assignments)
    conn.execute(f"UPDATE application_execution_sessions SET {sql} WHERE id=?", (*assignments.values(), session_id))
    _event(conn, session_id, action, state)


def _safe_url(url: str) -> str:
    return validate_greenhouse_url(url)


def _job_and_discovery(conn: sqlite3.Connection, job_id: int) -> tuple[dict[str, Any], int, str]:
    job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job:
        raise ValueError("Unknown canonical job")
    if job["status"] not in {"saved", "packaged"}:
        raise ValueError("Save the job through the existing review workflow before execution")
    found = conn.execute("SELECT id FROM discovered_jobs WHERE canonical_job_id=?", (job_id,)).fetchone()
    if not found:
        raise ValueError("Application execution requires a promoted canonical opportunity")
    latest = conn.execute("SELECT * FROM discovery_verification_attempts WHERE discovery_id=? ORDER BY id DESC LIMIT 1", (found[0],)).fetchone()
    if not latest or latest["status"] != "verified_active" or not latest["verified_at"]:
        raise ValueError("Current authoritative active verification is required before application execution")
    try:
        stale = datetime.fromisoformat(latest["stale_after"].replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ValueError("Authoritative verification freshness is unavailable") from None
    if stale <= datetime.now(UTC):
        raise ValueError("Authoritative verification is stale; verify the opportunity again")
    if job["provider"] != "greenhouse":
        raise ValueError("v0.4.0 application execution supports Greenhouse jobs only")
    url = _safe_url(str(job["apply_url"] or job["source_url"] or ""))
    verified_facts = json.loads(latest["evidence_json"]).get("facts", {})
    authoritative_url = _safe_url(str(verified_facts.get("apply_url") or verified_facts.get("source_url") or ""))
    if authoritative_url != url:
        raise ValueError("Canonical application destination does not match the current authoritative verification")
    return dict(job), int(found[0]), url


def _package_state(job: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, str]]]:
    from jobpipe.preparation.package import application_package_paths, existing_package
    from jobpipe.preparation.readiness import artifact_hashes, get_application_readiness
    paths = existing_package(job)
    if not paths:
        raise ValueError("Prepare an application package before creating an execution session")
    hashes = artifact_hashes(job)
    if not hashes:
        raise ValueError("Application package is incomplete")
    base = paths.directory.resolve()
    artifacts = []
    candidates = [(paths.resume_tailored_md, "resume"), (paths.cover_note_md, "cover_letter")]
    for name, label in (("resume.pdf", "resume"), ("resume.doc", "resume"), ("resume.docx", "resume"),
                        ("cover-letter.pdf", "cover_letter"), ("cover-letter.doc", "cover_letter"), ("cover-letter.docx", "cover_letter")):
        candidates.append((paths.directory / name, label))
    for candidate, label in candidates:
        if candidate.exists():
            real = candidate.resolve()
            if candidate.is_symlink() or not real.is_relative_to(base):
                raise ValueError("Application package artifact is unsafe")
            suffix = real.suffix.lower()
            if suffix in SUPPORTED_FILE_SUFFIXES and _valid_document(real):
                artifacts.append({"kind": label, "path": str(real), "sha256": hashlib.sha256(real.read_bytes()).hexdigest()})
    readiness = get_application_readiness(int(job["id"]))
    return _fingerprint({"job": job["id"], "hashes": hashes, "artifacts": artifacts}), readiness, artifacts


def create_session(job_id: int) -> dict[str, Any]:
    """Create a local execution session after existing eligibility checks."""
    from jobpipe.applicant.profile import state
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        job, discovery_id, url = _job_and_discovery(conn, job_id)
        existing = conn.execute("SELECT id FROM application_execution_sessions WHERE job_id=? AND state NOT IN ('cancelled','failed') ORDER BY created_at DESC LIMIT 1", (job_id,)).fetchone()
        if existing:
            return get_status(existing[0])
        previous_application = conn.execute("SELECT status FROM applications WHERE job_id=?", (job_id,)).fetchone()
        if previous_application and previous_application["status"] in {"applied", "interview", "offer"}:
            raise ValueError("The application tracker already records this job as applied; duplicate execution is blocked")
        package_fp, readiness, artifacts = _package_state(job)
        profile_revision = int(state()["revision"])
        session_id = str(uuid.uuid4())
        timestamp = now_iso()
        blockers = []
        if readiness["eligibility_status"] != "eligible":
            blockers.append({"kind": "eligibility", "detail": readiness["eligibility_status"], "action": "resolve eligibility through local applicant review"})
        if readiness["submission_readiness"] != "ready_for_human_review":
            blockers.extend({"kind": "readiness", "detail": item, "action": readiness["next_action"]} for item in readiness["missing_facts"])
        if not artifacts:
            blockers.append({"kind": "resume_upload", "detail": "No associated PDF, DOC, or DOCX artifact is available", "action": "add an appropriate document to this application package"})
        conn.execute("""INSERT INTO application_execution_sessions
            (id,job_id,discovery_id,verification_status,applicant_revision,package_fingerprint,target_url,adapter,state,last_action,
             outstanding_json,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (session_id, job_id, discovery_id, "verified_active", profile_revision,
            package_fp, url, "greenhouse_playwright", "created", "created", _json(blockers), timestamp, timestamp))
        _event(conn, session_id, "created", "created", {"job_id": job_id, "discovery_id": discovery_id})
    return get_status(session_id)


def _retry_original_ids(detail: dict[str, Any]) -> list[str]:
    """Read linked attempt IDs from current or legacy retry event payloads."""
    ids = detail.get("original_session_ids")
    if isinstance(ids, list) and ids and all(isinstance(value, str) for value in ids):
        return ids
    legacy = detail.get("original_session_id")
    return [legacy] if isinstance(legacy, str) else []


def prepare_uncertain_retry(original_session_ids: str | list[str]) -> dict[str, Any]:
    """Create a separate retry linked to one or more uncertain attempts."""
    # Step 1: Canonicalize the bounded ID set so event matching is deterministic.
    from jobpipe.applicant.profile import state
    ids = [original_session_ids] if isinstance(original_session_ids, str) else list(original_session_ids)
    ids = sorted(set(ids))
    if not ids or len(ids) > 10 or any(not isinstance(value, str) for value in ids):
        raise ValueError("Provide one to ten uncertain application session identifiers")
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # Step 2: Require every uncertain attempt to refer to the same reviewed destination.
        originals = [_session(conn, original_id) for original_id in ids]
        if any(original["state"] != "submission_uncertain" for original in originals):
            raise ValueError("Every linked attempt must remain submission_uncertain")
        original = originals[0]
        if any((item["job_id"], item["discovery_id"], item["target_url"]) !=
               (original["job_id"], original["discovery_id"], original["target_url"]) for item in originals):
            raise ValueError("Linked uncertain attempts must target the same job and destination")
        # Step 3: Reuse a prior live retry for this exact set before creating state.
        existing = None
        for event in conn.execute("""SELECT e.detail_json,s.id FROM application_execution_events e
            JOIN application_execution_sessions s ON s.id=e.session_id
            WHERE e.event_type='uncertain_retry_prepared' AND s.state NOT IN ('cancelled','failed')
            ORDER BY e.id DESC"""):
            if _retry_original_ids(json.loads(event["detail_json"])) == ids:
                existing = event
                break
        if existing:
            retry_id = existing["id"]
        else:
            # Step 4: Recheck tracker, destination, profile revision, package, and readiness.
            job, discovery_id, url = _job_and_discovery(conn, original["job_id"])
            applied = conn.execute("SELECT status FROM applications WHERE job_id=?", (original["job_id"],)).fetchone()
            if applied and applied[0] in {"applied", "interview", "offer"}:
                raise ValueError("The tracker records this application as applied; retry is blocked")
            package_fp, readiness, artifacts = _package_state(job)
            revision = int(state()["revision"])
            if discovery_id != original["discovery_id"] or url != original["target_url"]:
                raise ValueError("The verified destination changed; retry is blocked")
            if revision != original["applicant_revision"] or package_fp != original["package_fingerprint"]:
                raise ValueError("Applicant profile or package changed; review is required before retry")
            if readiness["eligibility_status"] != "eligible" or readiness["submission_readiness"] != "ready_for_human_review" or not artifacts:
                raise ValueError("The application no longer meets readiness requirements")
            retry_id, timestamp = str(uuid.uuid4()), now_iso()
            conn.execute("""INSERT INTO application_execution_sessions
                (id,job_id,discovery_id,verification_status,applicant_revision,package_fingerprint,target_url,adapter,state,last_action,answers_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (retry_id, original["job_id"], discovery_id, "verified_active", revision,
                package_fp, url, original["adapter"], "created", "uncertain_retry_prepared", original["answers_json"], timestamp, timestamp))
            _event(conn, retry_id, "uncertain_retry_prepared", "created", {"original_session_ids": ids})
    return get_status(retry_id)


def get_status(session_id: str) -> dict[str, Any]:
    """Return a persisted execution session and its safe next-action summary."""
    with closing(db.connect(mode="ro")) as conn:
        row = conn.execute("""SELECT s.*, EXISTS(SELECT 1 FROM application_submission_grants g
            WHERE g.session_id=s.id AND g.consumed_at IS NULL AND g.expires_at>?) AS live_grant
            FROM application_execution_sessions s WHERE s.id=?""", (now_iso(), session_id)).fetchone()
    if not row:
        raise ValueError("Unknown application execution session")
    result = _parse(row)
    result["available_actions"] = _next_actions(result)
    result["blocking_conditions"] = result["outstanding"] or []
    return result


def _next_actions(item: dict[str, Any]) -> list[str]:
    state = item["state"]
    return {
        "created": ["inspect", "cancel"], "inspecting": ["inspect", "fill", "resume", "cancel"],
        "filling": ["fill", "review", "resume", "cancel"], "needs_information": ["inspect", "answer", "fill", "cancel"],
        "needs_human_intervention": ["resume", "inspect", "cancel"], "awaiting_review": ["review", "fill", "approve", "cancel"],
        "approved_for_submission": ["submit", "review", "cancel"], "submitting": ["status"],
        "submission_uncertain": ["inspect_confirmation", "cancel"], "confirmed_submitted": [],
        "cancelled": [], "failed": ["resume", "cancel"],
    }.get(state, [])


def _profile_values() -> tuple[int, dict[str, dict[str, Any]]]:
    from jobpipe.applicant.models import SECTIONS
    from jobpipe.applicant.profile import get_applicant_profile, verified_values
    profile = get_applicant_profile(list(SECTIONS))
    return int(profile["revision"]), verified_values(profile)


def inspect_form(session_id: str) -> dict[str, Any]:
    """Inspect the supported visible form and persist observed fields."""
    with closing(db.connect(mode="rw")) as conn, conn:
        row = _session(conn, session_id)
        if row["state"] in TERMINAL_STATES or row["state"] in {"submitting", "submission_uncertain", "confirmed_submitted"}:
            raise ValueError("This session cannot inspect a live application form in its current state")
        _set(conn, session_id, "inspecting", action="inspect_started")
        url = row["target_url"]
    try:
        result = _adapter().inspect(session_id, url)
    except HumanIntervention as exc:
        return _pause(session_id, "needs_human_intervention", [{"kind": exc.kind, "message": exc.message}])
    except Exception as exc:
        return _pause(session_id, "needs_human_intervention", [{"kind": "browser_failure", "diagnostic_code": type(exc).__name__, "message": "Browser inspection failed; inspect local browser state before retrying."}])
    if result.get("captcha") or result.get("authentication_required"):
        kind = "captcha" if result.get("captcha") else "authentication"
        return _pause(session_id, "needs_human_intervention", [{"kind": kind, "message": "Complete this step in the visible browser, then resume the session."}], form=result)
    if not result.get("supported"):
        return _pause(session_id, "needs_human_intervention", [{"kind": "unsupported_form", "message": result.get("diagnostic", "Form variant is unsupported")}], form=result)
    with closing(db.connect(mode="rw")) as conn, conn:
        current = _session(conn, session_id)
        _set(conn, session_id, "inspecting", action="form_inspected", form_json=_json(result), outstanding_json=_json(result.get("unanswered", [])))
    return get_status(session_id)


def _pause(session_id: str, state: str, issues: list[dict[str, Any]], *, form: dict[str, Any] | None = None) -> dict[str, Any]:
    with closing(db.connect(mode="rw")) as conn, conn:
        old = _session(conn, session_id)
        if state == "failed" and old["state"] == "created":
            _set(conn, session_id, "failed", action="browser_failed", intervention_json=_json(issues))
        else:
            _set(conn, session_id, state, action="human_intervention_required", intervention_json=_json(issues),
                 **({"form_json": _json(form)} if form else {}))
    return get_status(session_id)


def _mapping(field: dict[str, Any], values: dict[str, dict[str, Any]]) -> tuple[Any, list[dict[str, Any]]] | None:
    label = re.sub(r"[^a-z0-9 ]", " ", str(field.get("label", "")).casefold())
    label = " ".join(label.split())
    if field.get("type") == "combobox" and field.get("autocomplete") == "location" and label == "location city":
        city, country = values.get("residence.location", {}), values.get("residence.country", {})
        if all(f.get("verification_status") == "verified" and f.get("review_state") in {"accepted", "confirmed"} for f in (city, country)) and country.get("value") == "US" and isinstance(city.get("value"), str):
            value = city["value"] + ", United States"
            return value, [{"fact_key": key, "revision_id": fact.get("revision_id"), "verification_status": "verified", "evidence": fact.get("evidence", "")} for key, fact in (("residence.location", city), ("residence.country", country))]
        return None
    if field.get("type") == "combobox" and field.get("id") == "country" and label == "country":
        fact = values.get("residence.country", {})
        if fact.get("verification_status") == "verified" and fact.get("review_state") in {"accepted", "confirmed"} and fact.get("value") == "US" and any(o.get("label") == "United States +1" for o in field.get("options", [])):
            return "United States +1", [{"fact_key": "residence.country", "revision_id": fact.get("revision_id"), "verification_status": "verified", "evidence": fact.get("evidence", "")}]
        return None
    if field.get("type") == "combobox" and label in {"what is your current country of residence", "do you reside in the united states or canada"}:
        fact = values.get("residence.country", {})
        country = fact.get("value")
        if fact.get("verification_status") != "verified" or fact.get("review_state") not in {"accepted", "confirmed"} or country not in {"US", "CA"}:
            return None
        choice = ({"US": "United States of America", "CA": "Canada"}[country]
                  if label == "what is your current country of residence" else "Yes")
        if sum(option.get("label") == choice for option in field.get("options", [])) != 1:
            return None
        return choice, [{"fact_key": "residence.country", "revision_id": fact.get("revision_id"), "verification_status": "verified", "evidence": fact.get("evidence", "")}]
    mapping = {
        "full name": "identity.name", "name": "identity.name", "email": "contact.email", "email address": "contact.email",
        "phone": "contact.phone", "phone number": "contact.phone", "telephone": "contact.phone",
        "location": "residence.location", "city": "residence.location", "from where do you intend to work": "residence.location", "linkedin": "contact.linkedin_url", "linkedin profile": "contact.linkedin_url",
        "linkedin url": "contact.linkedin_url", "github": "contact.github_url", "github url": "contact.github_url",
        "portfolio": "contact.portfolio_url", "portfolio url": "contact.portfolio_url",
    }
    key = "identity.name" if label in {"first name", "last name"} else mapping.get(label)
    if not key or key not in values or field.get("type") in {"file", "checkbox", "radio", "select-one", "combobox"}:
        return None
    fact = values[key]
    if fact.get("verification_status") != "verified" or fact.get("review_state") not in {"accepted", "confirmed"} or not isinstance(fact.get("value"), (str, int, float)):
        return None
    value = fact["value"]
    if label in {"first name", "last name"}:
        parts = value.split() if isinstance(value, str) else []
        if len(parts) != 2:
            return None
        value = parts[0] if label == "first name" else parts[1]
    return value, [{"fact_key": key, "revision_id": fact.get("revision_id"), "verification_status": fact.get("verification_status"), "evidence": fact.get("evidence", "")}]


def _resolve_answers(session_id: str, explicit: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    profile_revision, values = _profile_values()
    with closing(db.connect(mode="ro")) as conn:
        row = _session(conn, session_id)
        form = json.loads(row["form_json"])
        previous = json.loads(row["answers_json"])
    answers = dict(previous)
    provenance: dict[str, list[dict[str, Any]]] = {}
    missing: list[dict[str, Any]] = []
    for field in form.get("fields", []):
        fid = field.get("id")
        if not fid or field.get("type") in {"file", "submit", "button", "hidden"}:
            continue
        # Attestations, demographic disclosure, consent, checkboxes and radio groups
        # always require a direct human choice, even when a profile fact looks relevant.
        label = str(field.get("label", "")).casefold()
        sensitive = field.get("type") in {"checkbox", "radio"} or re.search(
            r"authorize|sponsor|attest|consent|demographic|race|ethnicity|gender|sexual orientation|pronoun|disability|veteran|legally|citizen|immigration|birth date|date of birth|\bage\b|background check",
            label,
        ) is not None
        if fid in (explicit or {}):
            answers[fid] = explicit[fid]
            provenance[fid] = [{"source": "explicit_session_answer", "reviewed_by_human": True}]
        elif fid in answers:
            matched = _mapping(field, values) if not sensitive else None
            if matched and matched[0] == answers[fid]:
                provenance[fid] = matched[1]
            else:
                provenance[fid] = [{"source": "explicit_session_answer", "reviewed_by_human": True}]
            continue
        elif not sensitive:
            matched = _mapping(field, values)
            if matched:
                answers[fid], provenance[fid] = matched
                continue
        if field.get("required") and fid not in answers:
            missing.append({"field_id": fid, "label": field.get("label", "Unknown question"), "reason": "requires explicit applicant input" if sensitive else "no sufficient verified applicant fact"})
    if profile_revision != row["applicant_revision"]:
        missing.append({"field_id": "applicant_profile_revision", "label": "Applicant profile changed", "reason": "review and restart this session against the current profile"})
    return answers, provenance, missing


def answer_questions(session_id: str, answers: dict[str, Any]) -> dict[str, Any]:
    """Record explicit human answers without treating them as verified profile facts."""
    if not answers or len(answers) > 100:
        raise ValueError("Provide one to 100 explicit field answers")
    with closing(db.connect(mode="rw")) as conn, conn:
        row = _session(conn, session_id)
        if row["state"] not in {"needs_information", "needs_human_intervention", "inspecting", "filling", "awaiting_review"}:
            raise ValueError("This session is not accepting field answers")
        form = json.loads(row["form_json"])
        fields = {f.get("id"): f for f in form.get("fields", [])}
        if set(answers) - set(fields):
            raise ValueError("Answers may only target fields from the inspected form")
        if any(fields[key].get("type") in {"file", "submit", "button", "hidden"} for key in answers):
            raise ValueError("Unsupported field cannot be answered through this operation")
        for key, value in answers.items():
            field = fields[key]
            if field.get("type") == "checkbox" and type(value) is not bool:
                raise ValueError("Checkbox answers must be an explicit boolean decision")
            if field.get("type") in {"radio", "select-one", "combobox"}:
                allowed = {str(choice.get("value")) for choice in field.get("options", [])} | {str(choice.get("label")) for choice in field.get("options", [])}
                if not isinstance(value, str) or value not in allowed:
                    raise ValueError("Select and radio answers must match one of the inspected choices")
            if isinstance(value, str) and len(value) > 4000 or type(value) not in {str, bool, int, float}:
                raise ValueError("Answer must be a primitive text or explicit choice of at most 4000 characters")
        merged = json.loads(row["answers_json"])
        merged.update(answers)
        _set(conn, session_id, "needs_information", action="human_answers_recorded", answers_json=_json(merged),
             outstanding_json="[]", review_snapshot_json=None, review_fingerprint=None)
    return get_status(session_id)


def fill_form(session_id: str, *, allow_partial: bool = False) -> dict[str, Any]:
    """Fill supported fields while keeping unanswered required fields non-approvable.

    ``allow_partial`` permits useful answers to be retained, but never bypasses
    the profile-revision freshness check or creates a submission approval.
    """
    # Step 1: Revalidate session freshness and resolve supported verified answers.
    with closing(db.connect(mode="rw")) as conn, conn:
        row = _session(conn, session_id)
        if row["state"] not in {"inspecting", "needs_information", "needs_human_intervention", "filling", "failed", "awaiting_review", "approved_for_submission"}:
            raise ValueError("Session is not ready for form completion")
        if row["state"] == "approved_for_submission":
            conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
        current_package_fp, _package_readiness, _package_artifacts = _package_state(dict(job))
        if current_package_fp != row["package_fingerprint"]:
            conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
            _set(conn, session_id, "needs_information", action="package_changed", review_snapshot_json=None, review_fingerprint=None,
                 outstanding_json=_json([{"kind":"package_changed","message":"Application package changed; review the updated package before continuing."}]))
            conn.commit()
            return get_status(session_id)
        from jobpipe.assessment.context import get_job_eligibility
        from jobpipe.preparation.readiness import get_application_readiness
        eligibility = get_job_eligibility(row["job_id"])["eligibility"]
        readiness = get_application_readiness(row["job_id"])
        if eligibility["status"] != "eligible" or readiness["submission_readiness"] != "ready_for_human_review":
            _set(conn, session_id, "needs_information", action="eligibility_or_readiness_blocked", outstanding_json=_json([{"kind":"eligibility_or_readiness","eligibility":eligibility["status"],"next_action":readiness["next_action"]}]))
            conn.commit()
            return get_status(session_id)
        answers, provenance, missing = _resolve_answers(session_id)
        if missing and (not allow_partial or any(item.get("field_id") == "applicant_profile_revision" for item in missing)):
            _set(conn, session_id, "needs_information", action="required_answers_missing", answers_json=_json(answers), outstanding_json=_json(missing))
            conn.commit()
            return get_status(session_id)
        # Step 2: Persist the transition before external browser work can begin.
        form = json.loads(row["form_json"])
        uploads = _uploads(row["job_id"])
        if any(f.get("type") == "file" and f.get("required") for f in form.get("fields", [])) and not uploads:
            blocker = [{"kind":"resume_upload","message":"No compatible associated resume artifact exists in the application package."}]
            _set(conn, session_id, "needs_information", action="compatible_document_missing", outstanding_json=_json(blocker))
            conn.commit()
            return get_status(session_id)
        url = row["target_url"]
        _set(conn, session_id, "filling", action="fill_started", answers_json=_json(answers), outstanding_json="[]")
    # Step 3: Fill only prepared answers and package documents, then reassess the result.
    try:
        result = _adapter().fill(session_id, url, answers, uploads)
    except HumanIntervention as exc:
        return _pause(session_id, "needs_human_intervention", [{"kind": exc.kind, "message": exc.message}])
    except Exception as exc:
        return _pause(session_id, "needs_human_intervention", [{"kind":"browser_failure","diagnostic_code":type(exc).__name__,"message":"Browser fill failed; inspect the visible browser before resuming."}])
    if result.get("captcha") or result.get("authentication_required"):
        return _pause(session_id, "needs_human_intervention", [{"kind":"captcha" if result.get("captcha") else "authentication","message":"Complete the step in the visible browser and resume."}])
    if not result.get("supported"):
        return _pause(session_id, "needs_human_intervention", [{"kind":"unsupported_form","message":result.get("diagnostic", "The form changed to an unsupported variant.")}], form=result)
    if result.get("validation_errors"):
        return _pause(session_id, "needs_information", [{"kind":"validation","message":"The form reported validation errors; inspect and correct them before review.","fields":result["validation_errors"]}])
    missing_ids = {item.get("field_id") for item in missing}
    missing.extend({"field_id": item.get("field_id"), "label": item.get("label"), "reason": item.get("reason", "required field remains unanswered")}
                   for item in result.get("unanswered", []) if item.get("field_id") not in missing_ids)
    profile_revision, facts = _profile_values()
    snapshot = _build_review(session_id, answers, provenance, uploads, result, profile_revision)
    if missing:
        # High-level preparation may retain supported answers/uploads without
        # inventing required answers or producing an approvable fingerprint.
        with closing(db.connect(mode="rw")) as conn, conn:
            _set(conn, session_id, "needs_information", action="supported_fields_filled_questions_pending",
                 review_snapshot_json=_json(snapshot), review_fingerprint=None,
                 outstanding_json=_json(missing), form_json=_json(result.get("form", form)))
        return get_status(session_id)
    fp = _fingerprint(snapshot)
    with closing(db.connect(mode="rw")) as conn, conn:
        _set(conn, session_id, "awaiting_review", action="form_filled_for_review", review_snapshot_json=_json(snapshot), review_fingerprint=fp,
             outstanding_json=_json(result.get("unanswered", [])), intervention_json="[]", form_json=_json(result.get("form", form)))
    return get_status(session_id)


def _uploads(job_id: int) -> list[dict[str, str]]:
    from jobpipe.preparation.package import existing_package
    from jobpipe.assessment.context import require_job
    job = require_job(job_id)
    package = existing_package(job)
    if not package:
        return []
    artifacts = []
    candidates = [(package.resume_tailored_md, "resume"), (package.cover_note_md, "cover_letter")]
    for name, kind in (("resume.pdf", "resume"), ("resume.doc", "resume"), ("resume.docx", "resume"),
                       ("cover-letter.pdf", "cover_letter"), ("cover-letter.doc", "cover_letter"), ("cover-letter.docx", "cover_letter")):
        candidates.append((package.directory / name, kind))
    for path, kind in candidates:
        if not path.exists():
            continue
        resolved = path.resolve()
        if path.is_symlink() or resolved.suffix.lower() not in SUPPORTED_FILE_SUFFIXES or not _valid_document(resolved):
            continue
        artifacts.append({"kind": kind, "path": str(resolved), "sha256": hashlib.sha256(resolved.read_bytes()).hexdigest()})
    return artifacts


def _build_review(session_id: str, answers: dict[str, Any], provenance: dict[str, list[dict[str, Any]]], uploads: list[dict[str, str]], result: dict[str, Any], profile_revision: int) -> dict[str, Any]:
    with closing(db.connect(mode="ro")) as conn:
        row = _session(conn, session_id)
        job = conn.execute("SELECT id,title,company,apply_url,source_url FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
    review_fields = []
    field_map = {f.get("id"): f for f in result.get("form", json.loads(row["form_json"])).get("fields", [])}
    for field_id, value in sorted(answers.items()):
        field = field_map.get(field_id, {})
        review_fields.append({"field_id": field_id, "label": field.get("label", field_id), "value": value,
                              "provenance": provenance.get(field_id, [{"source":"previously_reviewed_session_answer"}])})
    from jobpipe.assessment.context import get_job_eligibility
    eligibility = get_job_eligibility(row["job_id"])["eligibility"]
    return {"session_id": session_id, "job_id": row["job_id"], "company": job["company"], "position": job["title"],
            "destination": row["target_url"], "completed_fields": review_fields, "unanswered_fields": result.get("unanswered", []),
            "uploaded_documents": uploads, "attestations_and_consent": [f for f in result.get("form", {}).get("fields", []) if f.get("sensitive")],
            "eligibility_uncertainties": eligibility["missing_applicant_information"] + eligibility["missing_employer_information"],
            "form_validation": result.get("validation_errors", []), "browser_state": result.get("browser_state", "open"),
            "form_fingerprint": _fingerprint(result.get("form", {})),
            "applicant_profile_revision": profile_revision, "package_fingerprint": row["package_fingerprint"]}


def review(session_id: str, *, show_browser: bool = False) -> dict[str, Any]:
    """Build a fingerprinted review snapshot and optionally open the form visibly."""
    item = get_status(session_id)
    if item["state"] not in {"awaiting_review", "approved_for_submission", "submission_uncertain", "confirmed_submitted"}:
        raise ValueError("The application has no completed review snapshot yet")
    if show_browser:
        if item["state"] != "awaiting_review":
            raise ValueError("Only an awaiting-review application can be opened for human inspection")
        _adapter().review_window(session_id, item["target_url"], item["answers"], _uploads(item["job_id"]),
                                 item["review_snapshot"].get("form_fingerprint"))
    return {"snapshot": item["review_snapshot"], "fingerprint": item["review_fingerprint"], "state": item["state"]}


def issue_submission_grant(session_id: str, expected_fingerprint: str, confirmation: str, *, duplicate_acknowledged: bool = False) -> dict[str, Any]:
    """Create a grant only for the trusted local CLI's exact typed confirmation."""
    item = get_status(session_id)
    if item["state"] != "awaiting_review" or not item["review_fingerprint"] or not secrets.compare_digest(item["review_fingerprint"], expected_fingerprint):
        raise ValueError("Review snapshot changed; prepare and inspect the current review again")
    from jobpipe.applicant.profile import state as applicant_state
    if int(applicant_state()["revision"]) != item["review_snapshot"]["applicant_profile_revision"]:
        with closing(db.connect(mode="rw")) as conn, conn:
            conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
            _set(conn, session_id, "needs_information", action="approval_invalidated_profile_changed", review_snapshot_json=None, review_fingerprint=None,
                 outstanding_json=_json([{"kind":"profile_changed","message":"Applicant profile changed after review; fill and review the updated application."}]))
        raise ValueError("Applicant profile changed after review; fill and review the updated application")
    company = str(item["review_snapshot"]["company"] or "").strip()
    expected = f"SUBMIT {company} {expected_fingerprint[:12]}"
    if not secrets.compare_digest(confirmation.strip(), expected):
        raise ValueError("Submission confirmation did not match the displayed application and review fingerprint")
    grant_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _session(conn, session_id)
        if row["state"] != "awaiting_review" or row["review_fingerprint"] != expected_fingerprint:
            raise ValueError("Review changed while approval was being recorded")
        previous_attempt = conn.execute("SELECT MAX(id) FROM application_execution_events WHERE session_id=? AND event_type='submission_started'", (session_id,)).fetchone()[0]
        if previous_attempt is not None:
            resumed = conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=? AND event_type='security_challenge_completed' AND id>?", (session_id, previous_attempt)).fetchone()
            if not resumed:
                raise ValueError("A fresh security challenge must be completed before another submission authorization")
        retry = conn.execute("SELECT detail_json FROM application_execution_events WHERE session_id=? AND event_type='uncertain_retry_prepared'", (session_id,)).fetchone()
        if retry:
            if duplicate_acknowledged is not True:
                raise ValueError("This retry requires explicit acknowledgement of duplicate risk")
            original_ids = _retry_original_ids(json.loads(retry[0]))
            if not original_ids or any(_session(conn, original_id)["state"] != "submission_uncertain" for original_id in original_ids):
                raise ValueError("An original submission status changed; retry is blocked")
            _event(conn, session_id, "duplicate_risk_acknowledged", "awaiting_review", {"original_session_ids": original_ids, "review_fingerprint": expected_fingerprint})
        conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
        conn.execute("INSERT INTO application_submission_grants(id,session_id,review_fingerprint,expires_at,created_at) VALUES(?,?,?,?,?)",
                     (grant_id, session_id, expected_fingerprint, (now + GRANT_TTL).isoformat(), now.isoformat()))
        _set(conn, session_id, "approved_for_submission", action="human_approval_recorded")
    return {"session_id": session_id, "authorized": True, "expires_at": (now + GRANT_TTL).isoformat(), "single_use": True}


def submit(session_id: str) -> dict[str, Any]:
    """Submit only with a valid consumed local grant for the exact reviewed form.

    Uncertain outcomes are recorded for reconciliation and are never retried by
    this operation without fresh review and a separate explicit approval.
    """
    job = _job_for_session(session_id)
    package_fp, readiness, _artifacts = _package_state(job)
    before = get_status(session_id)
    from jobpipe.assessment.context import get_job_eligibility
    eligibility = get_job_eligibility(before["job_id"])["eligibility"]
    if eligibility["status"] != "eligible" or readiness["submission_readiness"] != "ready_for_human_review":
        blockers = [{"kind": "eligibility_or_readiness_changed", "eligibility": eligibility["status"],
                    "readiness": readiness["submission_readiness"], "action": "resolve blockers and review again"}]
        with closing(db.connect(mode="rw")) as conn, conn:
            conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
            _set(conn, session_id, "awaiting_review", action="approval_invalidated_readiness_changed",
                 review_snapshot_json=None, review_fingerprint=None, outstanding_json=_json(blockers))
        return get_status(session_id)
    with closing(db.connect(mode="ro")) as conn:
        current_job, current_discovery_id, current_url = _job_and_discovery(conn, before["job_id"])
    if current_discovery_id != before["discovery_id"] or current_url != before["target_url"]:
        raise ValueError("Verified application destination changed or became stale; start a new execution session")
    if package_fp != before["package_fingerprint"]:
        with closing(db.connect(mode="rw")) as conn, conn:
            conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
            _set(conn, session_id, "awaiting_review", action="approval_invalidated_package_changed", review_snapshot_json=None, review_fingerprint=None)
        return get_status(session_id)
    from jobpipe.applicant.profile import state as applicant_state
    if int(applicant_state()["revision"]) != before["review_snapshot"]["applicant_profile_revision"]:
        with closing(db.connect(mode="rw")) as conn, conn:
            conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
            _set(conn, session_id, "awaiting_review", action="approval_invalidated_profile_changed", review_snapshot_json=None, review_fingerprint=None)
        return get_status(session_id)
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _session(conn, session_id)
        if row["state"] in {"submitting", "submission_uncertain", "confirmed_submitted"}:
            raise ValueError("Submission was already attempted; automatic retry is prohibited")
        previous_attempt = conn.execute("SELECT MAX(id) FROM application_execution_events WHERE session_id=? AND event_type='submission_started'", (session_id,)).fetchone()[0]
        if previous_attempt is not None:
            resumed = conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=? AND event_type='security_challenge_completed' AND id>?", (session_id, previous_attempt)).fetchone()
            if not resumed:
                raise ValueError("A fresh security challenge must be completed before another submission attempt")
        retry = conn.execute("SELECT detail_json FROM application_execution_events WHERE session_id=? AND event_type='uncertain_retry_prepared'", (session_id,)).fetchone()
        if retry:
            original_ids = _retry_original_ids(json.loads(retry[0]))
            acknowledged = conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=? AND event_type='duplicate_risk_acknowledged' AND json_extract(detail_json,'$.review_fingerprint')=?", (session_id, row["review_fingerprint"])).fetchone()
            if not original_ids or any(_session(conn, original_id)["state"] != "submission_uncertain" for original_id in original_ids) or not acknowledged:
                raise ValueError("Original submission status changed or duplicate risk was not acknowledged")
        if row["state"] != "approved_for_submission" or not row["review_fingerprint"]:
            raise ValueError("A current human-approved review is required before submission")
        grant = conn.execute("SELECT * FROM application_submission_grants WHERE session_id=? AND consumed_at IS NULL ORDER BY created_at DESC LIMIT 1", (session_id,)).fetchone()
        if not grant or grant["expires_at"] <= now_iso() or grant["review_fingerprint"] != row["review_fingerprint"]:
            raise ValueError("Submission authorization is missing, expired, or bound to another review")
        grant_id = grant["id"]
        conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE id=? AND consumed_at IS NULL", (now_iso(), grant_id))
        _set(conn, session_id, "submitting", action="submission_started")
        url = row["target_url"]
    try:
        with closing(db.connect(mode="ro")) as conn:
            current = _session(conn, session_id)
            expected_answers = json.loads(current["answers_json"])
            expected_fp = json.loads(current["review_snapshot_json"]).get("form_fingerprint")
        evidence = _adapter().submit(session_id, url, expected_answers, _uploads(_session_job_id(session_id)), expected_fp)
    except Exception:
        evidence = {"confirmed": False, "kind": "unknown", "sanitized": "Submission outcome could not be established"}
    if not evidence.get("submitted", True) and not evidence.get("confirmed"):
        with closing(db.connect(mode="rw")) as conn, conn:
            current = _session(conn, session_id)
            _set(conn, session_id, "awaiting_review", action="review_invalidated_form_changed", review_snapshot_json=None, review_fingerprint=None,
                 intervention_json=_json([{"kind":"review_invalidated","message":evidence.get("sanitized", "The form changed after review; inspect it again.")}]))
        return get_status(session_id)
    if evidence.get("confirmed") and evidence.get("kind") in {"confirmation_page", "submission_reference", "authoritative_success"}:
        safe_evidence = _safe_confirmation_evidence(evidence)
        safe_evidence["captured_at"] = now_iso()
        _confirm_submission(session_id, safe_evidence)
        return get_status(session_id)
    if evidence.get("kind") == "security_challenge_required" and evidence.get("submitted") is True:
        with closing(db.connect(mode="rw")) as conn, conn:
            safe = {**_safe_confirmation_evidence(evidence), "captured_at": now_iso()}
            _set(conn, session_id, "needs_human_intervention", action="security_challenge_required", confirmation_json=_json(safe),
                 intervention_json=_json([{"kind": "security_challenge", "message": "Complete the security challenge in the open Greenhouse browser, then continue here."}]))
        return get_status(session_id)
    if evidence.get("kind") == "validation_rejected" and evidence.get("submitted") is True:
        with closing(db.connect(mode="rw")) as conn, conn:
            safe = {**_safe_confirmation_evidence(evidence), "captured_at": now_iso()}
            _set(conn, session_id, "failed", action="submission_rejected", confirmation_json=_json(safe),
                 intervention_json=_json([{"kind": "validation", "message": "The application form rejected the submission; review its validation errors."}]))
        return get_status(session_id)
    with closing(db.connect(mode="rw")) as conn, conn:
        safe = {**_safe_confirmation_evidence(evidence), "captured_at": now_iso()}
        _set(conn, session_id, "submission_uncertain", action="submission_uncertain", confirmation_json=_json(safe),
             intervention_json=_json([{"kind":"submission_uncertain","message":"Inspect the employer result manually. Do not retry automatically."}]))
    return get_status(session_id)


def _session_job_id(session_id: str) -> int:
    with closing(db.connect(mode="ro")) as conn:
        row = _session(conn, session_id)
    return int(row["job_id"])


def resume_security_challenge(session_id: str) -> dict[str, Any]:
    """Resume a CAPTCHA pause on the retained browser page and prepare a fresh review."""
    item = get_status(session_id)
    if item["state"] != "needs_human_intervention" or (item.get("confirmation") or {}).get("kind") != "security_challenge_required":
        raise ValueError("This session is not paused for a Greenhouse security challenge")
    from jobpipe.applicant.profile import state as applicant_state
    current_revision = int(applicant_state()["revision"])
    if current_revision != item["review_snapshot"]["applicant_profile_revision"]:
        raise ValueError("Applicant profile changed while the security challenge was pending; review the application again")
    job = _job_for_session(session_id)
    package_fp, readiness, _artifacts = _package_state(job)
    if package_fp != item["package_fingerprint"] or readiness["submission_readiness"] != "ready_for_human_review":
        raise ValueError("Application package changed or is no longer ready; inspect and review it again")
    result = _adapter().resume_security_challenge(session_id, item["target_url"], item["answers"], _uploads(item["job_id"]))
    if not result.get("resolved"):
        return {**item, "security_challenge": {k: v for k, v in result.items() if k != "form"}}
    form = result.get("form")
    if not isinstance(form, dict) or form.get("unanswered") or form.get("validation_errors") or not form.get("supported"):
        raise ValueError("Security verification completed, but the real application form is not ready for review")
    previous_fields = {f.get("field_id"): f for f in (item.get("review_snapshot") or {}).get("completed_fields", [])}
    provenance = {field_id: value.get("provenance", []) for field_id, value in previous_fields.items() if field_id}
    uploads = _uploads(item["job_id"])
    snapshot = _build_review(session_id, item["answers"], provenance, uploads,
                             {"form": form, "unanswered": [], "validation_errors": []}, current_revision)
    review_fingerprint = _fingerprint(snapshot)
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _session(conn, session_id)
        if row["state"] != "needs_human_intervention" or json.loads(row["confirmation_json"] or "{}").get("kind") != "security_challenge_required":
            raise ValueError("The security challenge state changed; inspect the application again")
        _set(conn, session_id, "awaiting_review", action="security_challenge_completed",
             form_json=_json(form), review_snapshot_json=_json(snapshot), review_fingerprint=review_fingerprint,
             outstanding_json="[]", intervention_json="[]")
    return get_status(session_id)


def _safe_confirmation_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """Persist only bounded, sanitized confirmation facts from an external page."""
    allowed = {"confirmation_page", "submission_reference", "authoritative_success", "validation_rejected", "security_challenge_required", "unknown"}
    kind = evidence.get("kind") if evidence.get("kind") in allowed else "unknown"
    safe: dict[str, Any] = {"kind": kind}
    reference = evidence.get("reference")
    if kind == "submission_reference" and isinstance(reference, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", reference):
        # Employer references may be bearer tokens. Preserve correlation without
        # writing a potentially sensitive value to the local execution record.
        safe["reference_sha256"] = hashlib.sha256(reference.encode()).hexdigest()
    safe["sanitized"] = {"confirmation_page": "Recognized Greenhouse application confirmation page",
                         "submission_reference": "Employer submission reference recorded",
                         "authoritative_success": "Authoritative submission confirmation recorded",
                         "validation_rejected": "Application form displayed a validation error",
                         "security_challenge_required": "Greenhouse requires human security verification before continuing",
                         "unknown": "Submission outcome could not be established"}[kind]
    page_state = evidence.get("page_state")
    if page_state in {"form", "other", "confirmation", "unavailable"}:
        safe["page_state"] = page_state
    for key in ("validation_error_count", "unanswered_count"):
        value = evidence.get(key)
        if type(value) is int and value >= 0:
            safe[key] = min(value, 100)
    for key in ("review_fingerprint_matched", "redirect_occurred", "verification_challenge_occurred"):
        if type(evidence.get(key)) is bool:
            safe[key] = evidence[key]
    required_fields = evidence.get("required_field_state")
    if isinstance(required_fields, list):
        safe["required_field_state"] = []
        seen_field_ids: set[str] = set()
        for item in required_fields[:64]:
            if not isinstance(item, dict):
                continue
            field_id = item.get("field_id")
            if not isinstance(field_id, str) or not re.fullmatch(r"[A-Za-z0-9_:.\[\]-]{1,128}", field_id) or field_id in seen_field_ids:
                continue
            if type(item.get("value_present")) is not bool:
                continue
            seen_field_ids.add(field_id)
            safe["required_field_state"].append({"field_id": field_id, "value_present": item["value_present"]})
    requests = evidence.get("requests")
    if isinstance(requests, list):
        safe["requests"] = []
        for index, item in enumerate(requests[:32]):
            if not isinstance(item, dict) or item.get("method") not in {"GET", "POST", "PUT", "PATCH"} or item.get("host_kind") not in {"greenhouse", "recaptcha_enterprise"}:
                continue
            status = item.get("status")
            parent = item.get("redirect_from")
            category = item.get("category")
            safe_category = category if category in {"greenhouse_submission_candidate", "greenhouse_other", "recaptcha_enterprise", "geocoding"} else None
            request = {"method": item["method"], "host_kind": item["host_kind"],
                       "status": status if type(status) is int and 100 <= status <= 599 else None,
                       "redirect_from": parent if type(parent) is int and 0 <= parent < index else None}
            if safe_category:
                request["category"] = safe_category
            if item.get("error_class") in {"client_error", "server_error"}:
                request["error_class"] = item["error_class"]
            if item.get("role") in {"submission_candidate", "background", "redirect"}:
                request["role"] = item["role"]
            route_id = item.get("route_id")
            if isinstance(route_id, str) and re.fullmatch(r"/[A-Za-z0-9_{}./:-]{1,159}", route_id):
                request["route_id"] = route_id
            if item.get("content_type") in {"application/json", "text/html", "text/plain", "other", "unknown"}:
                request["content_type"] = item["content_type"]
            if item.get("reason_class") in {"csrf", "fingerprint", "recaptcha", "session_expired", "precondition", "precondition_unspecified", "server_error", "client_error"}:
                request["reason_class"] = item["reason_class"]
            error_code = item.get("error_code")
            if isinstance(error_code, str) and re.fullmatch(r"(?:[A-Za-z][A-Za-z0-9_.-]{0,63}|[0-9]{3})", error_code):
                request["error_code"] = error_code
            for flag in ("csrf_present", "fingerprint_present", "recaptcha_present", "redirected", "verification_challenge"):
                if type(item.get(flag)) is bool:
                    request[flag] = item[flag]
            safe["requests"].append(request)
    return safe


def _job_for_session(session_id: str) -> dict[str, Any]:
    with closing(db.connect(mode="ro")) as conn:
        row = _session(conn, session_id)
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
    if not job:
        raise ValueError("Canonical job associated with this session no longer exists")
    return dict(job)


def resume(session_id: str) -> dict[str, Any]:
    """Resume supported local inspection or reconcile a pending session state."""
    item = get_status(session_id)
    if item["state"] not in {"needs_human_intervention", "needs_information", "failed", "inspecting", "filling"}:
        raise ValueError("Session does not have resumable browser work")
    if item["state"] == "needs_information" and not item["answers"]:
        raise ValueError("Resolve outstanding questions before resuming")
    return inspect_form(session_id)


def inspect_confirmation(session_id: str) -> dict[str, Any]:
    """Inspect confirmation evidence without activating Submit again."""
    item = get_status(session_id)
    if item["state"] != "submission_uncertain":
        raise ValueError("Only uncertain submissions can be reconciled")
    evidence = _adapter().inspect_confirmation(session_id, item["target_url"])
    if evidence.get("confirmed") is True and evidence.get("kind") in {"confirmation_page", "submission_reference", "authoritative_success"}:
        safe = _safe_confirmation_evidence(evidence)
        safe["captured_at"] = now_iso()
        _confirm_submission(session_id, safe, event="submission_reconciled")
    return get_status(session_id)


def _confirm_submission(session_id: str, evidence: dict[str, Any], *, event: str = "submission_confirmed") -> None:
    from jobpipe.application.tracker import _default_followup_at
    timestamp = now_iso()
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _session(conn, session_id)
        _set(conn, session_id, "confirmed_submitted", action=event, confirmation_json=_json(evidence), confirmed_at=timestamp)
        conn.execute("""INSERT INTO applications(job_id,status,applied_at,followup_at,notes,created_at,updated_at)
            VALUES(?,'applied',?,?,?, ?,?) ON CONFLICT(job_id) DO UPDATE SET status='applied',
            applied_at=COALESCE(applications.applied_at,excluded.applied_at),
            followup_at=COALESCE(applications.followup_at,excluded.followup_at),updated_at=excluded.updated_at""",
            (row["job_id"], timestamp, _default_followup_at(), f"Confirmed supervised submission; session {session_id}", timestamp, timestamp))


def cancel(session_id: str) -> dict[str, Any]:
    """Cancel an execution session without altering external application state."""
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _session(conn, session_id)
        if row["state"] in TERMINAL_STATES or row["state"] in {"submitting", "submission_uncertain"}:
            raise ValueError("This session cannot be cancelled in its current state")
        conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
        _set(conn, session_id, "cancelled", action="cancelled")
    try:
        _adapter().close(session_id)
    except Exception:
        pass
    return get_status(session_id)


def events(session_id: str) -> list[dict[str, Any]]:
    """Return the append-only local event history for one session."""
    with closing(db.connect(mode="ro")) as conn:
        _session(conn, session_id)
        rows = conn.execute("SELECT event_type,state,detail_json,created_at FROM application_execution_events WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
    return [{"event": r["event_type"], "state": r["state"], "details": json.loads(r["detail_json"]), "created_at": r["created_at"]} for r in rows]

