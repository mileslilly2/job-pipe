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

from . import db
from .application_browser import BrowserAdapter, HumanIntervention, validate_greenhouse_url
from .utils import now_iso, root_dir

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
    from .greenhouse_browser import PlaywrightGreenhouseAdapter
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
        "needs_human_intervention": {"inspecting", "filling", "needs_information", "needs_human_intervention", "cancelled", "failed"},
        "awaiting_review": {"filling", "needs_information", "awaiting_review", "approved_for_submission", "cancelled", "failed"},
        "approved_for_submission": {"submitting", "filling", "awaiting_review", "cancelled", "failed"},
        "submitting": {"confirmed_submitted", "submission_uncertain", "awaiting_review", "failed"},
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
    from .application_package import application_package_paths, existing_package
    from .readiness import artifact_hashes, get_application_readiness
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
    from .applicant_profile import state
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


def get_status(session_id: str) -> dict[str, Any]:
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
    from .applicant_models import SECTIONS
    from .applicant_profile import get_applicant_profile, verified_values
    profile = get_applicant_profile(list(SECTIONS))
    return int(profile["revision"]), verified_values(profile)


def inspect_form(session_id: str) -> dict[str, Any]:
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
    mapping = {
        "full name": "identity.name", "name": "identity.name", "email": "contact.email", "email address": "contact.email",
        "phone": "contact.phone", "phone number": "contact.phone", "telephone": "contact.phone",
        "location": "residence.location", "city": "residence.location", "linkedin": "contact.linkedin_url",
        "linkedin url": "contact.linkedin_url", "github": "contact.github_url", "github url": "contact.github_url",
        "portfolio": "contact.portfolio_url", "portfolio url": "contact.portfolio_url",
    }
    key = mapping.get(label)
    if not key or key not in values or field.get("type") in {"file", "checkbox", "radio", "select-one"}:
        return None
    fact = values[key]
    if fact.get("verification_status") != "verified" or fact.get("review_state") not in {"accepted", "confirmed"} or not isinstance(fact.get("value"), (str, int, float)):
        return None
    return fact["value"], [{"fact_key": key, "revision_id": fact.get("revision_id"), "verification_status": fact.get("verification_status"), "evidence": fact.get("evidence", "")}]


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
            if field.get("type") in {"radio", "select-one"}:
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


def fill_form(session_id: str) -> dict[str, Any]:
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
        from .services import get_job_eligibility
        from .readiness import get_application_readiness
        eligibility = get_job_eligibility(row["job_id"])["eligibility"]
        readiness = get_application_readiness(row["job_id"])
        if eligibility["status"] != "eligible" or readiness["submission_readiness"] != "ready_for_human_review":
            _set(conn, session_id, "needs_information", action="eligibility_or_readiness_blocked", outstanding_json=_json([{"kind":"eligibility_or_readiness","eligibility":eligibility["status"],"next_action":readiness["next_action"]}]))
            conn.commit()
            return get_status(session_id)
        answers, provenance, missing = _resolve_answers(session_id)
        if missing:
            _set(conn, session_id, "needs_information", action="required_answers_missing", answers_json=_json(answers), outstanding_json=_json(missing))
            conn.commit()
            return get_status(session_id)
        form = json.loads(row["form_json"])
        uploads = _uploads(row["job_id"])
        if any(f.get("type") == "file" and f.get("required") for f in form.get("fields", [])) and not uploads:
            blocker = [{"kind":"resume_upload","message":"No compatible associated resume artifact exists in the application package."}]
            _set(conn, session_id, "needs_information", action="compatible_document_missing", outstanding_json=_json(blocker))
            conn.commit()
            return get_status(session_id)
        url = row["target_url"]
        _set(conn, session_id, "filling", action="fill_started", answers_json=_json(answers), outstanding_json="[]")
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
    profile_revision, facts = _profile_values()
    snapshot = _build_review(session_id, answers, provenance, uploads, result, profile_revision)
    fp = _fingerprint(snapshot)
    with closing(db.connect(mode="rw")) as conn, conn:
        _set(conn, session_id, "awaiting_review", action="form_filled_for_review", review_snapshot_json=_json(snapshot), review_fingerprint=fp,
             outstanding_json=_json(result.get("unanswered", [])), form_json=_json(result.get("form", form)))
    return get_status(session_id)


def _uploads(job_id: int) -> list[dict[str, str]]:
    from .application_package import existing_package
    from .services import require_job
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
    from .services import get_job_eligibility
    eligibility = get_job_eligibility(row["job_id"])["eligibility"]
    return {"session_id": session_id, "job_id": row["job_id"], "company": job["company"], "position": job["title"],
            "destination": row["target_url"], "completed_fields": review_fields, "unanswered_fields": result.get("unanswered", []),
            "uploaded_documents": uploads, "attestations_and_consent": [f for f in result.get("form", {}).get("fields", []) if f.get("sensitive")],
            "eligibility_uncertainties": eligibility["missing_applicant_information"] + eligibility["missing_employer_information"],
            "form_validation": result.get("validation_errors", []), "browser_state": result.get("browser_state", "open"),
            "form_fingerprint": _fingerprint(result.get("form", {})),
            "applicant_profile_revision": profile_revision, "package_fingerprint": row["package_fingerprint"]}


def review(session_id: str, *, show_browser: bool = False) -> dict[str, Any]:
    item = get_status(session_id)
    if item["state"] not in {"awaiting_review", "approved_for_submission", "submission_uncertain", "confirmed_submitted"}:
        raise ValueError("The application has no completed review snapshot yet")
    if show_browser:
        if item["state"] != "awaiting_review":
            raise ValueError("Only an awaiting-review application can be opened for human inspection")
        _adapter().review_window(session_id, item["target_url"], item["answers"], _uploads(item["job_id"]),
                                 item["review_snapshot"].get("form_fingerprint"))
    return {"snapshot": item["review_snapshot"], "fingerprint": item["review_fingerprint"], "state": item["state"]}


def issue_submission_grant(session_id: str, expected_fingerprint: str, confirmation: str) -> dict[str, Any]:
    """Create a grant only for the trusted local CLI's exact typed confirmation."""
    item = get_status(session_id)
    if item["state"] != "awaiting_review" or not item["review_fingerprint"] or not secrets.compare_digest(item["review_fingerprint"], expected_fingerprint):
        raise ValueError("Review snapshot changed; prepare and inspect the current review again")
    from .applicant_profile import state as applicant_state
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
        conn.execute("UPDATE application_submission_grants SET consumed_at=? WHERE session_id=? AND consumed_at IS NULL", (now_iso(), session_id))
        conn.execute("INSERT INTO application_submission_grants(id,session_id,review_fingerprint,expires_at,created_at) VALUES(?,?,?,?,?)",
                     (grant_id, session_id, expected_fingerprint, (now + GRANT_TTL).isoformat(), now.isoformat()))
        _set(conn, session_id, "approved_for_submission", action="human_approval_recorded")
    return {"session_id": session_id, "authorized": True, "expires_at": (now + GRANT_TTL).isoformat(), "single_use": True}


def submit(session_id: str) -> dict[str, Any]:
    job = _job_for_session(session_id)
    package_fp, readiness, _artifacts = _package_state(job)
    before = get_status(session_id)
    from .services import get_job_eligibility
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
    from .applicant_profile import state as applicant_state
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
    with closing(db.connect(mode="rw")) as conn, conn:
        safe = {**_safe_confirmation_evidence(evidence), "captured_at": now_iso()}
        _set(conn, session_id, "submission_uncertain", action="submission_uncertain", confirmation_json=_json(safe),
             intervention_json=_json([{"kind":"submission_uncertain","message":"Inspect the employer result manually. Do not retry automatically."}]))
    return get_status(session_id)


def _session_job_id(session_id: str) -> int:
    with closing(db.connect(mode="ro")) as conn:
        row = _session(conn, session_id)
    return int(row["job_id"])


def _safe_confirmation_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """Persist only bounded, sanitized confirmation facts from an external page."""
    safe: dict[str, Any] = {"kind": str(evidence.get("kind", "unknown"))[:64]}
    reference = evidence.get("reference")
    if isinstance(reference, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", reference):
        safe["reference"] = reference
    sanitized = evidence.get("sanitized")
    safe["sanitized"] = "".join(ch for ch in sanitized if ch.isprintable())[:500] if isinstance(sanitized, str) else "Confirmation detected"
    return safe


def _job_for_session(session_id: str) -> dict[str, Any]:
    with closing(db.connect(mode="ro")) as conn:
        row = _session(conn, session_id)
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
    if not job:
        raise ValueError("Canonical job associated with this session no longer exists")
    return dict(job)


def resume(session_id: str) -> dict[str, Any]:
    item = get_status(session_id)
    if item["state"] not in {"needs_human_intervention", "needs_information", "failed", "inspecting", "filling"}:
        raise ValueError("Session does not have resumable browser work")
    if item["state"] == "needs_information" and not item["answers"]:
        raise ValueError("Resolve outstanding questions before resuming")
    return inspect_form(session_id)


def inspect_confirmation(session_id: str) -> dict[str, Any]:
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
    from .tracker import _default_followup_at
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
    with closing(db.connect(mode="ro")) as conn:
        _session(conn, session_id)
        rows = conn.execute("SELECT event_type,state,detail_json,created_at FROM application_execution_events WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
    return [{"event": r["event_type"], "state": r["state"], "details": json.loads(r["detail_json"]), "created_at": r["created_at"]} for r in rows]

