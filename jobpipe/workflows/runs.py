"""Durable shortlist-first orchestration. Domain decisions remain in existing services."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, UTC
import fcntl
import json
import os
import subprocess
import sys
import time
import uuid
from typing import Any

import jobpipe.core.persistence as db
import jobpipe.discovery.index as discovery_index
import jobpipe.discovery.verification as verification
import jobpipe.use_cases.services as services
import jobpipe.application.execution as execution
from jobpipe.core.models import JobSource, SearchProfile
from jobpipe.core.utils import now_iso, root_dir
from jobpipe.workflows.models import SearchInput, Criteria, SelectionInput, search_profile

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflow_runs (
 id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, request_json TEXT NOT NULL,
 progress_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_opportunities (
 run_id TEXT NOT NULL REFERENCES workflow_runs(id), discovery_id INTEGER NOT NULL,
 evaluation_json TEXT, preparation_evaluation_json TEXT, selection TEXT, selected_at TEXT, selection_source TEXT,
 preparation_scope TEXT, job_id INTEGER, package_directory TEXT, session_id TEXT,
 preparation_state TEXT NOT NULL DEFAULT 'pending', error_json TEXT,
 PRIMARY KEY(run_id,discovery_id)
);
CREATE TABLE IF NOT EXISTS workflow_events (
 id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id),
 event_type TEXT NOT NULL, detail_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_source_candidates (
 run_id TEXT NOT NULL REFERENCES workflow_runs(id), candidate_key TEXT NOT NULL,
 source_ids_json TEXT NOT NULL, payload_json TEXT NOT NULL, preflight_json TEXT NOT NULL,
 discovery_id INTEGER, PRIMARY KEY(run_id,candidate_key)
);
CREATE INDEX IF NOT EXISTS idx_workflow_source_candidates_run ON workflow_source_candidates(run_id,discovery_id);
"""


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _run(run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    with closing(db.connect(mode="ro")) as conn:
        row = conn.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise services.ServiceError("unknown_run", "Workflow not found")
    return json.loads(row["request_json"]), json.loads(row["progress_json"])


def _event(conn: Any, run_id: str, kind: str, details: Any) -> None:
    conn.execute("INSERT INTO workflow_events(run_id,event_type,detail_json,created_at) VALUES(?,?,?,?)",
                 (run_id, kind, _json(details), now_iso()))


def _save(run_id: str, progress: dict[str, Any], event: str | None = None) -> None:
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("UPDATE workflow_runs SET progress_json=?,updated_at=? WHERE id=?", (_json(progress), now_iso(), run_id))
        if event:
            _event(conn, run_id, event, progress)


@contextmanager
def _lock():
    directory = root_dir() / ".jobpipe"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("Unsafe workflow directory")
    fd = os.open(directory / "workflow.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise services.ServiceError("operation_in_progress", "A workspace workflow worker is active; inspect status before resuming") from None
        yield fd
    finally:
        os.close(fd)


def _active() -> bool:
    path = root_dir() / ".jobpipe/workflow.lock"
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def _launch(run_id: str, task: str, session_ids: list[str] | None = None) -> None:
    with _lock() as fd:
        request, progress = _run(run_id)
        if progress["active_seconds"] >= request["limits"]["active_seconds"]:
            raise services.ServiceError("operation_timeout", "Workflow active-time budget exhausted; inspect results or start a new bounded run")
        # Reserve wall time before launch so repeated hard kills cannot reset the budget.
        seconds = min(request["limits"]["stage_seconds"], request["limits"]["active_seconds"] - progress["active_seconds"])
        progress["active_seconds"] += seconds
        progress["last_task"] = task
        progress["last_error"] = None
        _save(run_id, progress, "worker_started")
        try:
            subprocess.Popen([sys.executable, "-m", "jobpipe.workflow_worker", run_id, task, str(fd), str(seconds), _json(session_ids or [])],
                         cwd=root_dir(), pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            progress["active_seconds"] -= seconds
            progress["last_error"] = {"code": "worker_start_failed", "cause": type(exc).__name__}
            _save(run_id, progress, "worker_start_failed")
            raise services.ServiceError("invalid_state_transition", "Workflow worker could not start; inspect the local Python installation") from exc


def search_opportunities(**kwargs: Any) -> dict[str, Any]:
    """Create or resume an idempotent bounded search and return its run ID."""
    arguments = SearchInput.model_validate(kwargs)
    if arguments.include_inbox:
        account = db.fetch_one("SELECT account_ref FROM inbox_account WHERE id=1")
        if not account or not account[0]:
            raise services.ServiceError("invalid_arguments", "A configured inbox is required for inbox discovery.")
    request = arguments.model_dump()
    # A request ID is an idempotency key, never an instruction to mutate a prior run.
    with closing(db.connect(mode="ro")) as conn:
        previous = conn.execute("SELECT id,request_json FROM workflow_runs WHERE request_id=?", (arguments.request_id,)).fetchone()
    if previous:
        stored = json.loads(previous["request_json"])
        if SearchInput.model_validate(stored["input"]).model_dump() != request:
            raise services.ServiceError("invalid_arguments", "Request ID already belongs to different search criteria")
        return get_workflow_status(previous["id"])
    from jobpipe.discovery.service import selected_sources
    sources = selected_sources(arguments.source_ids) if arguments.refresh_sources else []
    from jobpipe.configuration.catalog import source_identity_label
    sources = sorted(sources, key=source_identity_label)
    profile = search_profile(services.selected_profile(), arguments.criteria)
    run_id = uuid.uuid4().hex
    persisted = {**request, "input": request, "profile": profile.model_dump(), "sources": [s.model_dump() for s in sources],
                 "discovery_batch_version": 1}
    source_labels = [source_identity_label(s) for s in sources]
    progress = {"suitability_version": 2, "phase": "searching", "source_cursor": 0, "candidate_ids": [], "candidate_schedule": None, "index_cursor": 0, "cursor": 0,
                "fetched": 0, "indexed": 0, "index_reservations": 0, "inspected": 0, "authoritative_lookups": 0,
                "packages": 0, "browser_sessions": 0, "active_seconds": 0, "errors": [],
                "selection_recorded": False, "last_task": "search", "last_error": None,
                "limits_reached": [], "model_expenditure": None,
                "sources_considered": source_labels, "sources_visited": [], "source_progress": {
                    label: {"status": "pending", "fetched": 0, "retained": 0, "inspected": 0, "verification_requests": 0}
                    for label in source_labels},
                "source_skips": [], "preverification_rejections": {"role_family": 0, "location": 0, "seniority": 0, "technologies": 0},
                "excluded_samples": [], "verification_by_source": {}, "verified_active": 0,
                "location_exclusions": 0, "role_family_exclusions": 0, "seniority_exclusions": 0,
                "eligibility_uncertainties": 0, "recommended_count": 0,
                "requested_count": arguments.count, "shortlist_count": 0,
                "unused_resource_budget": {"discoveries": arguments.limits.discoveries,
                                           "authoritative_lookups": arguments.limits.authoritative_lookups},
                "acquisition_note": "ATS board endpoints return complete responses; all fetched postings are indexed. Discovery limits bound shortlist evaluation. Existing public discoveries may be reused. Gmail is synchronized separately."}
    with _lock():
        with closing(db.connect(mode="rw")) as conn, conn:
            # Recheck under the cross-process lock.
            existing = conn.execute("SELECT id,request_json FROM workflow_runs WHERE request_id=?", (arguments.request_id,)).fetchone()
            if existing:
                if SearchInput.model_validate(json.loads(existing["request_json"])["input"]).model_dump() != request:
                    raise services.ServiceError("invalid_arguments", "Request ID already belongs to different search criteria")
                return get_workflow_status(existing[0])
            conn.execute("INSERT INTO workflow_runs VALUES(?,?,?,?,?,?)", (run_id, arguments.request_id, _json(persisted), _json(progress), now_iso(), now_iso()))
            _event(conn, run_id, "created", request)
    _launch(run_id, "search")
    return get_workflow_status(run_id)


def _rows(run_id: str) -> list[dict[str, Any]]:
    with closing(db.connect(mode="ro")) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM workflow_opportunities WHERE run_id=? ORDER BY discovery_id", (run_id,))]


def _evaluation_order(evaluation: dict[str, Any]) -> tuple[Any, ...]:
    if evaluation.get("discovery_batch_version"):
        return (-(evaluation.get("fit") or {}).get("score", -1), evaluation.get("discovery_id", 0))
    eligible = evaluation.get("verification_status") == "verified_active" and not evaluation.get("verification_stale") and (evaluation.get("eligibility") or {}).get("status") == "eligible"
    return (not eligible, -(evaluation.get("fit") or {}).get("score", -1), evaluation.get("discovery_id", 0))


def _legacy_shortlist(request: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    evaluations = [json.loads(r["evaluation_json"]) for r in rows if r["evaluation_json"]]
    candidates = [e for e in evaluations if e.get("criteria_status") != "mismatch" and
                  (e.get("eligibility") or {}).get("status") != "ineligible" and e.get("verification_status") != "verified_closed"]
    def order(e: dict[str, Any]) -> tuple[Any, ...]:
        """Prioritize verified eligible candidates, then fit and stable ID."""
        return (not (e.get("verification_status") == "verified_active" and not e.get("verification_stale") and (e.get("eligibility") or {}).get("status") == "eligible"), e.get("criteria_status") != "match", -(e.get("fit") or {}).get("score", -1), e["discovery_id"])
    return sorted(candidates, key=order)[:request["count"]]


def _shortlist(request: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    evaluations = [json.loads(r["evaluation_json"]) for r in rows if r["evaluation_json"]]
    # Existing runs retain their original persisted shortlist semantics.
    if evaluations and not any("suitability" in e for e in evaluations):
        return _legacy_shortlist(request, rows)
    candidates = [e for e in evaluations if e.get("suitability") == "recommended"]
    return sorted(candidates, key=_evaluation_order)[:request["count"]]


def _selectable_ids(request: dict[str, Any], rows: list[dict[str, Any]]) -> set[int]:
    evaluations = [json.loads(r["evaluation_json"]) for r in rows if r["evaluation_json"]]
    if evaluations and not any("suitability" in e for e in evaluations):
        return {e["discovery_id"] for e in _legacy_shortlist(request, rows)}
    return {e["discovery_id"] for e in evaluations
            if e.get("suitability") == "recommended" or e.get("suitability") in {"needs_review", "unverified"}}


def get_search_results(run_id: str) -> dict[str, Any]:
    """Read a stable, ranked shortlist with explicit progress and limit diagnostics."""
    request, progress = _run(run_id)
    rows = _rows(run_id)
    evaluations = [json.loads(r["evaluation_json"]) for r in rows if r["evaluation_json"]]
    if not progress.get("suitability_version"):
        items = _legacy_shortlist(request, rows)
        return {"run_id": run_id, "phase": progress["phase"], "complete": progress["phase"] != "searching",
                "items": items, "review_items": [], "evaluated": evaluations, "progress": progress}
    items = sorted((e for e in evaluations if e.get("suitability") == "recommended"), key=_evaluation_order)[:request["count"]]
    reviews = sorted((e for e in evaluations if e.get("suitability") in {"needs_review", "unverified"}), key=_evaluation_order)
    excluded = [*progress.get("excluded_samples", []), *(e for e in evaluations if e.get("suitability") == "excluded")]
    progress["recommended_count"] = len(items)
    progress["shortlist_count"] = len(items)
    progress["verified_active"] = sum(e.get("verification_status") == "verified_active" for e in evaluations)
    progress["eligibility_uncertainties"] = sum((e.get("eligibility") or {}).get("status") == "needs_review" for e in evaluations)
    progress["unused_resource_budget"] = {
        "discoveries": max(0, request["limits"]["discoveries"] - progress.get("inspected", 0)),
        "authoritative_lookups": max(0, request["limits"]["authoritative_lookups"] - progress.get("authoritative_lookups", 0)),
    }
    return {"run_id": run_id, "phase": progress["phase"], "complete": progress["phase"] != "searching",
            "items": items, "review_items": reviews,
            "followup_items": sorted((e for e in evaluations if e.get("queue") == "followups"), key=_evaluation_order),
            "diagnostics": {"sources_considered": progress.get("sources_considered", []),
                            "sources_visited": progress.get("sources_visited", []),
                            "sources_skipped": progress.get("source_skips", []),
                            "source_progress": progress.get("source_progress", {}),
                            "discovery_allocation_by_source": progress.get("discovery_allocation_by_source", {}),
                            "discoveries_inspected_per_source": {label: detail.get("inspected", 0) for label, detail in progress.get("source_progress", {}).items()},
                            "preverification_rejections": progress.get("preverification_rejections", {}),
                            "verification_requests_per_source": progress.get("verification_by_source", {}),
                            "verified_active": progress.get("verified_active", 0),
                            "incompatible_location_exclusions": progress.get("location_exclusions", 0),
                            "role_family_exclusions": progress.get("role_family_exclusions", 0),
                            "seniority_exclusions": progress.get("seniority_exclusions", 0),
                            "eligibility_uncertainties": progress.get("eligibility_uncertainties", 0),
                            "requested_count": request["count"], "recommended_count": len(items),
                            "shortfall": max(0, request["count"] - len(items)),
                            "unused_resource_budget": progress["unused_resource_budget"]},
            "evaluated": evaluations, "excluded": excluded, "progress": progress}


def get_workflow_status(run_id: str | None = None) -> dict[str, Any]:
    """Read one run or a bounded list of recent runs without advancing work."""
    if run_id is None:
        with closing(db.connect(mode="ro")) as conn:
            rows = conn.execute("SELECT id,created_at,updated_at,progress_json FROM workflow_runs ORDER BY created_at DESC,id LIMIT 100").fetchall()
        return {"items": [{"run_id": r["id"], "created_at": r["created_at"], "updated_at": r["updated_at"], "phase": json.loads(r["progress_json"])["phase"]} for r in rows]}
    active = _active()
    request, progress = _run(run_id)
    with closing(db.connect(mode="ro")) as conn:
        history = [dict(r) for r in conn.execute("SELECT event_type,detail_json,created_at FROM workflow_events WHERE run_id=? ORDER BY id DESC LIMIT 100", (run_id,))]
    return {"run_id": run_id, "criteria": request["criteria"], "limits": request["limits"], "progress": progress,
            "workspace_worker_active": active, "opportunities": [{k: v for k, v in r.items() if k not in {"evaluation_json", "preparation_evaluation_json"}} for r in _rows(run_id)],
            "history": history, "next_action": "poll" if active else "resume_workflow" if progress["phase"] in {"searching", "preparing"} else "select_opportunities" if progress["phase"] == "awaiting_selection" else "get_review_queue"}


def select_opportunities(**kwargs: Any) -> dict[str, Any]:
    """Persist the human's final IDs; selection authorizes preparation only."""
    selection = SelectionInput.model_validate(kwargs)
    with _lock():
        request, progress = _run(selection.run_id)
        if progress["phase"] == "searching":
            raise services.ServiceError("invalid_state_transition", "Wait for the persisted shortlist before selecting")
        valid = _selectable_ids(request, _rows(selection.run_id))
        if not set(selection.selected_ids + selection.skipped_ids) <= valid:
            raise services.ServiceError("invalid_arguments", "Select stable discovery IDs from this run's shortlist")
        decision = selection.model_dump()
        if progress["selection_recorded"]:
            if progress["selection"] != decision:
                raise services.ServiceError("invalid_state_transition", "This run already has a different final selection; start a new run for a new selection")
            return get_workflow_status(selection.run_id)
        progress.update(selection_recorded=True, selection=decision, phase="selected")
        with closing(db.connect(mode="rw")) as conn, conn:
            for did in valid:
                conn.execute("UPDATE workflow_opportunities SET selection=?,selected_at=?,selection_source=?,preparation_scope=? WHERE run_id=? AND discovery_id=?",
                             ("selected" if did in selection.selected_ids else "skipped", now_iso(), selection.selection_source, selection.preparation_scope, selection.run_id, did))
            conn.execute("UPDATE workflow_runs SET progress_json=?,updated_at=? WHERE id=?", (_json(progress), now_iso(), selection.run_id))
            _event(conn, selection.run_id, "selection", decision)
    return get_workflow_status(selection.run_id)


def prepare_selected_applications(run_id: str) -> dict[str, Any]:
    """Start bounded preparation for selected discoveries without approving submission."""
    _, progress = _run(run_id)
    if not progress["selection_recorded"]:
        raise services.ServiceError("invalid_state_transition", "Human opportunity selection is required before preparation")
    _launch(run_id, "prepare")
    return get_workflow_status(run_id)


def resume_workflow(run_id: str) -> dict[str, Any]:
    """Resume interrupted search or preparation within the run's original limits."""
    _, progress = _run(run_id)
    # Resume never grants or consumes submission authority.
    if progress["phase"] == "awaiting_selection":
        return get_workflow_status(run_id)
    _launch(run_id, "search" if progress["phase"] == "searching" else "prepare" if progress["selection_recorded"] else "recover")
    return get_workflow_status(run_id)


def submit_authorized_applications(run_id: str, session_ids: list[str]) -> dict[str, Any]:
    """Execute only sessions carrying separate, current human approvals."""
    if len(session_ids) != len(set(session_ids)):
        raise services.ServiceError("invalid_arguments", "Use unique application session IDs")
    owned = {r["session_id"] for r in _rows(run_id) if r["selection"] == "selected"}
    if not set(session_ids) <= owned:
        raise services.ServiceError("invalid_arguments", "Submission sessions must belong to selected opportunities in this run")
    for sid in session_ids:
        state = execution.get_status(sid)
        if state["state"] != "approved_for_submission" or not state["submission_authorized"]:
            raise services.ServiceError("invalid_state_transition", "Every requested application requires a current trusted local approval")
    _launch(run_id, "submit", session_ids)
    return get_workflow_status(run_id)


def get_review_queue(run_id: str) -> dict[str, Any]:
    """Return prepared contents, blockers, and execution states for human review."""
    _run(run_id)
    items = []
    for row in _rows(run_id):
        if row["selection"] != "selected":
            continue
        evaluation = json.loads(row["preparation_evaluation_json"] or row["evaluation_json"] or "{}")
        session = execution.get_status(row["session_id"]) if row["session_id"] else None
        state = session["state"] if session else row["preparation_state"]
        issues = ((session.get("intervention") or []) + (session.get("outstanding") or [])) if session and state in {"needs_information", "needs_human_intervention"} else []
        display = "unsupported_application_form" if any(i.get("kind") == "unsupported_form" for i in issues) else state
        contents = {}
        review_current = False
        material_error = None
        try:
            if row["job_id"] and row["package_directory"]:
                from jobpipe.preparation.package import existing_package
                from jobpipe.applicant.profile import state as applicant_state
                job = dict(db.get_job(row["job_id"]))
                paths = existing_package(job)
                if paths:
                    for path in (paths.resume_tailored_md, paths.cover_note_md, paths.fit_md, paths.apply_md):
                        with path.open(encoding="utf-8") as stream:
                            text = stream.read(100001)
                        contents[path.name] = {"text": text[:100000], "truncated": len(text) > 100000}
                if session and state in {"awaiting_review", "approved_for_submission"}:
                    fingerprint, readiness, _ = execution._package_state(job)
                    posting = verification.status(row["discovery_id"])
                    review_current = bool(fingerprint == session["package_fingerprint"]
                        and readiness["submission_readiness"] == "ready_for_human_review"
                        and session["applicant_revision"] == applicant_state()["revision"]
                        and posting["status"] == "verified_active" and not posting.get("stale"))
        except (ValueError, OSError) as exc:
            material_error = {"code": type(exc).__name__, "action": "inspect_existing_materials"}
        if session and state in {"awaiting_review", "approved_for_submission"} and not review_current and material_error is None:
            material_error = {"code": "review_snapshot_stale", "action": "inspect_applicant_posting_and_materials_before_new_review"}
        items.append({"prepared_contents": contents, "material_error": material_error, "review_current": review_current, "discovery_id": row["discovery_id"], "job_id": row["job_id"], "employer": evaluation.get("employer"),
                      "title": evaluation.get("title"), "evaluation": evaluation, "package_directory": row["package_directory"],
                      "execution": session, "state": state, "review_state": display,
                      "ready_for_approval": bool(review_current and session and state == "awaiting_review" and session.get("review_fingerprint") and not session.get("outstanding")),
                      "blocker": json.loads(row["error_json"]) if row["error_json"] else None,
                      "inspect_command": f"jobpipe application-execution {'review' if state in {'awaiting_review', 'approved_for_submission', 'submission_uncertain', 'confirmed_submitted'} else 'inspect'} {row['session_id']}" if session else None})
    return {"run_id": run_id, "items": items}


def _legacy_search_step(run_id: str, request: dict[str, Any], progress: dict[str, Any]) -> bool:
    """Resume pre-suitability runs with their original candidate semantics."""
    from jobpipe.discovery.providers import discover_jobs
    from jobpipe.configuration.catalog import source_identity_label
    limits, criteria = request["limits"], Criteria.model_validate(request["criteria"])
    if progress["index_reservations"] >= limits["discoveries"]:
        progress["source_cursor"] = len(request["sources"])
    if progress["source_cursor"] < len(request["sources"]):
        source = JobSource.model_validate(request["sources"][progress["source_cursor"]])
        # Reserve source before transport: no automatic retry after process death.
        progress["source_cursor"] += 1
        progress["inflight_source"] = source_identity_label(source)
        _save(run_id, progress)
        try:
            jobs = discover_jobs(source)
            progress["fetched"] += len(jobs)
            remaining = max(0, limits["discoveries"] - progress["index_reservations"])
            reserved = min(len(jobs), remaining)
            progress["index_reservations"] += reserved
            _save(run_id, progress)
            with closing(db.connect(mode="rw")) as conn, conn:
                for job in jobs[:remaining]:
                    discovery_index.add_observation(conn, job.model_dump(), source_type=source.provider,
                        source_id=source_identity_label(source), document_id=job.external_id, authoritative=True)
            progress["indexed"] += reserved
            if len(jobs) > remaining:
                progress["limits_reached"].append("discoveries_indexed")
        except Exception as exc:
            progress["errors"].append({"source": source_identity_label(source), "code": type(exc).__name__, "outcome": "inconclusive"})
        progress.pop("inflight_source", None)
        _save(run_id, progress, "source_completed")
        return True
    if progress["candidate_ids"] is None:
        cutoff = (datetime.now(UTC) - timedelta(days=criteria.max_age_days)).date().isoformat()
        # Public projection enforces the Gmail privacy boundary; no private mail enters snapshots.
        source_ids = request["source_ids"]
        predicate = ""
        values = [cutoff]
        if source_ids is not None:
            predicate = " AND EXISTS (SELECT 1 FROM json_each(payload,'$.sources') WHERE value IN (" + ",".join("?" for _ in source_ids) + "))" if source_ids else " AND 0"
            values.extend(source_ids)
        values.append(limits["discoveries"])
        with closing(db.connect(mode="ro")) as conn:
            rows = conn.execute("SELECT discovery_id FROM discovery_public WHERE substr(json_extract(payload,'$.last_observed'),1,10)>=?" + predicate + " ORDER BY discovery_id LIMIT ?", values).fetchall()
        progress["candidate_ids"] = [r["discovery_id"] for r in rows]
        _save(run_id, progress)
    if progress["cursor"] >= len(progress["candidate_ids"]):
        progress["phase"] = "awaiting_selection"
        _save(run_id, progress, "shortlist_ready")
        return False
    did = progress["candidate_ids"][progress["cursor"]]
    completed = next((row for row in _rows(run_id) if row["discovery_id"] == did and row["evaluation_json"]), None)
    if completed:
        progress["cursor"] += 1
        progress["inspected"] += 1
        _save(run_id, progress)
        return True
    lead = discovery_index.get_discovery(did, include_private=False)
    match, concerns = _legacy_criteria_result(lead, criteria)
    current = verification.status(did)
    if match != "mismatch" and (current["status"] != "verified_active" or current.get("stale")):
        if progress["authoritative_lookups"] < limits["authoritative_lookups"]:
            progress["authoritative_lookups"] += 1
            _save(run_id, progress)
            verification.verify_discovery(did, include_private=bool(request.get("include_inbox")))
        elif "authoritative_lookups" not in progress["limits_reached"]:
            progress["limits_reached"].append("authoritative_lookups")
    evaluated = verification.evaluate(did, profile=SearchProfile.model_validate(request["profile"]))
    current = verification.status(did)
    facts = current.get("evidence", {}).get("facts", {})
    lead.update(facts)
    match, concerns = _legacy_criteria_result(lead, criteria)
    if evaluated.get("fit") and evaluated["fit"]["score"] < criteria.minimum_fit_score:
        match, concerns = "mismatch", concerns + ["minimum_fit_score"]
    from jobpipe.application.browser_contract import validate_greenhouse_url
    try:
        validate_greenhouse_url(str(lead.get("apply_url") or ""))
        support = "candidate_supported_variant_requires_inspection"
    except ValueError:
        support = "unsupported_destination"
    evaluated.update(criteria_status=match, criteria_concerns=concerns, salary=lead.get("salary_text") or None,
                     posting_url=lead.get("source_url") or lead.get("apply_url"), form_support=support,
                     observed_at=lead.get("last_observed"), source_provenance=lead.get("sources", []))
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("INSERT INTO workflow_opportunities(run_id,discovery_id,evaluation_json) VALUES(?,?,?) ON CONFLICT(run_id,discovery_id) DO UPDATE SET evaluation_json=excluded.evaluation_json", (run_id, did, _json(evaluated)))
    progress["cursor"] += 1
    progress["inspected"] += 1
    _save(run_id, progress)
    return True


def _legacy_criteria_result(lead: dict[str, Any], criteria: Criteria) -> tuple[str, list[str]]:
    from jobpipe.assessment.classification import classify_job
    classification = classify_job(lead)
    reasons, unknown = [], []
    if criteria.role_families and classification.primary_role_family not in criteria.role_families:
        (unknown if classification.primary_role_family == "other" else reasons).append("role_family")
    if criteria.seniority and classification.seniority not in criteria.seniority:
        (unknown if classification.seniority == "unknown" else reasons).append("seniority")
    text = " ".join(str(lead.get(k) or "") for k in ("title", "description")).casefold()
    if criteria.technologies and not any(t.casefold() in text for t in criteria.technologies):
        (unknown if not lead.get("description") else reasons).append("technologies_any_of")
    for key, expected in (("remote", criteria.remote), ("location", criteria.location), ("employment_type", criteria.employment_type)):
        if expected is None:
            continue
        actual = lead.get(key)
        if actual in (None, ""):
            unknown.append(key)
        elif (actual != expected if key == "remote" else str(expected).casefold() not in str(actual).casefold()):
            reasons.append(key)
    return ("mismatch" if reasons else "uncertain" if unknown else "match"), reasons + [f"unknown:{k}" for k in unknown]


def _candidate_key(job: dict[str, Any]) -> str:
    import hashlib
    from jobpipe.discovery.index import normalize_url
    provider, external_id = str(job.get("provider") or "").casefold(), str(job.get("external_id") or "")
    identity = normalize_url(job.get("apply_url") or job.get("source_url")) or (f"{provider}:{external_id}" if provider and external_id else None)
    return hashlib.sha256((identity or _json(job)).encode("utf-8")).hexdigest()


def _rejection(progress: dict[str, Any], source: str, job: dict[str, Any], decision: dict[str, Any]) -> None:
    reasons = decision.get("hard_blockers") or []
    counts = progress.setdefault("preverification_rejections", {})
    for reason in reasons:
        counts[reason] = counts.get(reason, 0) + 1
        key = {"role_family": "role_family_exclusions", "location": "location_exclusions", "seniority": "seniority_exclusions"}.get(reason)
        if key:
            progress[key] = progress.get(key, 0) + 1
    if len(progress.setdefault("excluded_samples", [])) < 100:
        progress["excluded_samples"].append({"candidate_key": _candidate_key(job), "source": source,
            "employer": job.get("company"), "title": job.get("title"), "location": job.get("location"),
            "suitability": "excluded", "reasons": reasons,
            "role_family_compatibility": decision.get("role_family_compatibility"),
            "location_compatibility": decision.get("location_compatibility"),
            "seniority_compatibility": decision.get("seniority_compatibility"),
            "friction_factors": decision.get("friction_evidence", {})})


def _source_candidate_rows(run_id: str) -> list[dict[str, Any]]:
    with closing(db.connect(mode="ro")) as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM workflow_source_candidates WHERE run_id=? ORDER BY candidate_key", (run_id,))]


def _acquire_source(run_id: str, request: dict[str, Any], progress: dict[str, Any]) -> bool:
    from jobpipe.discovery.providers import discover_jobs
    from jobpipe.configuration.catalog import source_identity_label
    sources = request.get("sources", [])
    cursor = progress.get("source_cursor", 0)
    if cursor >= len(sources):
        return False
    source = JobSource.model_validate(sources[cursor])
    label = source_identity_label(source)
    progress["source_cursor"] = cursor + 1
    progress["inflight_source"] = label
    _save(run_id, progress)
    source_info = progress.setdefault("source_progress", {}).setdefault(label, {
        "status": "pending", "fetched": 0, "retained": 0, "inspected": 0, "verification_requests": 0})
    source_info["acquisition_attempts"] = source_info.get("acquisition_attempts", 0) + 1
    try:
        jobs = discover_jobs(source)
        progress["fetched"] += len(jobs)
        source_info.update(status="visited", fetched=len(jobs))
        if label not in progress.setdefault("sources_visited", []):
            progress["sources_visited"].append(label)
        from jobpipe.workflows.suitability import assess_candidate
        criteria = Criteria.model_validate(request["criteria"])
        profile = SearchProfile.model_validate(request["profile"])
        ranked = []
        seen = set()
        rejected = 0
        # Retention precedes suitability and per-source shortlist capacity. Fetches
        # above are complete before acquiring the local writer transaction.
        if request.get("discovery_batch_version"):
            with closing(db.connect(mode="rw")) as conn, conn:
                for job_model in jobs:
                    job = job_model.model_dump()
                    decision = assess_candidate(job, criteria, profile)
                    discovery_index.add_observation(conn, discovery_index.canonical_facts(job),
                        source_type=job["provider"], source_id=label, document_id=str(job["external_id"]),
                        authoritative=True, outcome="rejected" if decision["hard_blockers"] else "accepted",
                        reasons=list(decision["hard_blockers"]))
            source_info["indexed"] = len(jobs)
        for job_model in jobs:
            job = job_model.model_dump()
            key = _candidate_key(job)
            if key in seen:
                continue
            seen.add(key)
            decision = assess_candidate(job, criteria, profile)
            if decision["preliminary_suitability"] == "excluded":
                _rejection(progress, label, job, decision)
                rejected += 1
                continue
            ranked.append((decision["priority"], key, job, decision))
        ranked.sort(key=lambda row: (-row[0], row[1]))
        # Keep a bounded per-source reserve for coverage first and redistribution.
        count_sources = max(1, len(sources))
        cap = min(request["limits"]["discoveries"], max(1, (2 * request["limits"]["discoveries"] + count_sources - 1) // count_sources))
        source_info["candidate_capacity"] = cap
        kept = ranked[:cap]
        source_info["retained"] = len(kept)
        source_info["preverification_rejected"] = rejected
        source_info["duplicate_discoveries"] = max(0, len(jobs) - len(seen))
        with closing(db.connect(mode="rw")) as conn, conn:
            for _priority, key, job, decision in kept:
                existing = conn.execute("SELECT source_ids_json FROM workflow_source_candidates WHERE run_id=? AND candidate_key=?", (run_id, key)).fetchone()
                source_ids = json.loads(existing[0]) if existing else []
                if label not in source_ids:
                    source_ids.append(label)
                conn.execute("""INSERT INTO workflow_source_candidates
                    (run_id,candidate_key,source_ids_json,payload_json,preflight_json)
                    VALUES(?,?,?,?,?) ON CONFLICT(run_id,candidate_key) DO UPDATE SET source_ids_json=excluded.source_ids_json""",
                    (run_id, key, _json(source_ids), _json(job), _json(decision)))
        progress.pop("inflight_source", None)
        _save(run_id, progress, "source_completed")
    except Exception as exc:
        progress.setdefault("errors", []).append({"source": label, "code": type(exc).__name__, "outcome": "inconclusive"})
        source_info["status"] = "failed"
        progress.setdefault("source_skips", []).append({"source": label, "reason": "source_fetch_failed"})
        progress.pop("inflight_source", None)
        _save(run_id, progress, "source_failed")
    return True


def _indexed_candidate_sources(request: dict[str, Any], criteria: Criteria) -> dict[str, list[dict[str, Any]]]:
    """Return a small per-source pool of recent public discoveries for reuse."""
    from jobpipe.workflows.suitability import assess_candidate
    from jobpipe.configuration.catalog import source_identity_label
    source_labels = [source_identity_label(JobSource.model_validate(source)) for source in request.get("sources", [])]
    if not source_labels or (request.get("discovery_batch_version") and request.get("source_ids") is None):
        with closing(db.connect(mode="ro")) as conn:
            rows = conn.execute("""SELECT DISTINCT j.value FROM discovery_public d,
                json_each(d.payload,'$.sources') j ORDER BY j.value""").fetchall()
        source_labels = sorted(set(source_labels) | {str(row[0]) for row in rows})
    if request.get("source_ids") is not None:
        source_labels = [label for label in source_labels if label in request["source_ids"]]
    count = max(1, len(source_labels))
    cap = min(request["limits"]["discoveries"], max(1, (2 * request["limits"]["discoveries"] + count - 1) // count))
    cutoff = (datetime.now(UTC) - timedelta(days=criteria.max_age_days)).date().isoformat()
    profile = SearchProfile.model_validate(request["profile"])
    result: dict[str, list[dict[str, Any]]] = {label: [] for label in source_labels}
    for label in source_labels:
        with closing(db.connect(mode="ro")) as conn:
            rows = conn.execute("""SELECT d.discovery_id,d.payload FROM discovery_public d
                WHERE substr(json_extract(d.payload,'$.last_observed'),1,10)>=?
                  AND EXISTS (SELECT 1 FROM json_each(d.payload,'$.sources') WHERE value=?)
                ORDER BY json_extract(d.payload,'$.last_observed') DESC,d.discovery_id LIMIT ?""",
                (cutoff, label, cap)).fetchall()
        for row in rows:
            lead = json.loads(row["payload"])
            decision = assess_candidate(lead, criteria, profile)
            if decision["preliminary_suitability"] == "excluded":
                continue
            result[label].append({"kind": "existing", "discovery_id": int(row["discovery_id"]),
                                  "candidate_key": _candidate_key(lead),
                                  "priority": decision["priority"], "preflight": decision})
    if request.get("include_inbox"):
        label = "private_inbox"
        result[label] = []
        with closing(db.connect(mode="ro")) as conn:
            rows = conn.execute("""SELECT d.discovery_id,d.payload FROM discovery_private d
                WHERE substr(json_extract(d.payload,'$.last_observed'),1,10)>=?
                  AND EXISTS (SELECT 1 FROM job_observations o WHERE o.discovery_id=d.discovery_id
                              AND o.source_type='gmail' AND o.private=1)
                ORDER BY json_extract(d.payload,'$.last_observed') DESC,d.discovery_id LIMIT ?""",
                (cutoff, cap)).fetchall()
        for row in rows:
            decision = assess_candidate(json.loads(row["payload"]), criteria, profile)
            if decision["preliminary_suitability"] != "excluded":
                # Never copy private snippets, sender labels, or URLs into workflow state.
                result[label].append({"kind": "existing", "discovery_id": int(row["discovery_id"]),
                                      "candidate_key": f"private:{row['discovery_id']}", "priority": decision["priority"]})
    return result


def _create_candidate_schedule(run_id: str, request: dict[str, Any], progress: dict[str, Any]) -> list[dict[str, Any]]:
    staged = _source_candidate_rows(run_id)
    by_source: dict[str, list[dict[str, Any]]] = {}
    source_quality: dict[str, float] = {}
    for row in staged:
        decision = json.loads(row["preflight_json"])
        for label in json.loads(row["source_ids_json"]):
            by_source.setdefault(label, []).append({"kind": "staged", "candidate_key": row["candidate_key"], "priority": decision["priority"]})
    existing = _indexed_candidate_sources(request, Criteria.model_validate(request["criteria"]))
    for label, candidates in existing.items():
        by_source.setdefault(label, []).extend(candidates)
    if not progress.get("sources_considered"):
        progress["sources_considered"] = sorted(by_source)
    for label, candidates in by_source.items():
        candidates.sort(key=lambda item: (-item["priority"], item.get("candidate_key", str(item.get("discovery_id", "")))))
        source_quality[label] = sum(item["priority"] for item in candidates[:5]) / max(1, min(5, len(candidates)))

    # Coverage pass: give each source one candidate before redistributing the
    # remaining bounded budget by candidate relevance and source yield.
    schedule = []
    for label in sorted(by_source):
        if by_source[label]:
            schedule.append(by_source[label][0] | {"source": label})
    extras = [item | {"source": label} for label, candidates in by_source.items() for item in candidates[1:]]
    extras.sort(key=lambda item: (-(item["priority"] + source_quality[item["source"]] * 0.2), item["source"], item.get("candidate_key", str(item.get("discovery_id", "")))))
    schedule.extend(extras)
    # Strong provider identities can occur through multiple configured boards.
    unique, seen, seen_discoveries = [], set(), set()
    for item in schedule:
        identity = ("posting", item.get("candidate_key") or item.get("discovery_id"))
        if identity not in seen and (item.get("discovery_id") is None or item["discovery_id"] not in seen_discoveries):
            seen.add(identity)
            if item.get("discovery_id") is not None:
                seen_discoveries.add(item["discovery_id"])
            unique.append(item)
    limit = request["limits"]["discoveries"]
    if len(unique) > limit:
        progress.setdefault("limits_reached", []).append("discoveries")
    schedule = unique[:limit]
    allocations: dict[str, int] = {}
    for item in schedule:
        allocations[item["source"]] = allocations.get(item["source"], 0) + 1
    progress["discovery_allocation_by_source"] = allocations
    for label, amount in allocations.items():
        progress.setdefault("source_progress", {}).setdefault(label, {
            "status": "reused", "fetched": 0, "retained": 0, "inspected": 0, "verification_requests": 0
        })["discovery_allocation"] = amount
    for label in progress.get("sources_considered", []):
        if label not in by_source or not by_source[label]:
            detail = progress.get("source_progress", {}).get(label, {})
            reason = "source_fetch_failed" if detail.get("status") == "failed" else "no_preliminary_candidates"
            progress.setdefault("source_skips", []).append({"source": label, "reason": reason})
    return schedule


def _materialize_staged_candidate(run_id: str, candidate_key: str) -> int:
    with closing(db.connect(mode="rw")) as conn, conn:
        row = conn.execute("SELECT * FROM workflow_source_candidates WHERE run_id=? AND candidate_key=?", (run_id, candidate_key)).fetchone()
        if row["discovery_id"]:
            return int(row["discovery_id"])
        payload = json.loads(row["payload_json"])
        sources = json.loads(row["source_ids_json"])
        discovery_id = None
        for source_id in sources:
            discovery_id, _ = discovery_index.add_observation(conn, payload, source_type=payload["provider"],
                source_id=source_id, document_id=str(payload["external_id"]), authoritative=True,
                target_discovery_id=discovery_id)
        conn.execute("UPDATE workflow_source_candidates SET discovery_id=? WHERE run_id=? AND candidate_key=?",
                     (discovery_id, run_id, candidate_key))
    return int(discovery_id)


def _consistency_conflicts(lead: dict[str, Any], decision: dict[str, Any], evaluated: dict[str, Any]) -> list[dict[str, str]]:
    """Report disagreements among deterministic role evidence and canonical fit diagnostics."""
    from jobpipe.assessment.classification import normalize_role_family
    from jobpipe.workflows.suitability import ROLE_ALIASES

    conflicts: list[dict[str, str]] = []
    persisted = normalize_role_family(str(lead.get("role_family") or ""))
    current = ROLE_ALIASES.get(str(decision.get("role_family") or "").casefold(),
                               normalize_role_family(str(decision.get("role_family") or "")))
    software_families = {"software_engineering", "backend_api", "full_stack", "frontend"}
    if persisted not in {"other", "unknown"} and current not in {"other", "unknown"} \
            and persisted != current and not {persisted, current} <= software_families:
        conflicts.append({
            "dimension": "role_family",
            "reason": "persisted and current role-family classifiers disagree",
            "evidence": f"persisted classification: {persisted}; current evidence-based classification: {current}",
        })

    fit = evaluated.get("fit") or {}
    for note in fit.get("notes", []):
        if str(note).casefold().startswith(("experience mismatch:", "seniority mismatch:", "seniority concern:")):
            conflicts.append({"dimension": "seniority", "reason": "canonical fit diagnostics conflict with requested seniority", "evidence": str(note)})
    return conflicts


def _decorate_evaluation(evaluated: dict[str, Any], lead: dict[str, Any], decision: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    eligibility = evaluated.get("eligibility") or {}
    verification_status = evaluated.get("verification_status")
    conflicts = _consistency_conflicts(lead, decision, evaluated)
    if decision["preliminary_suitability"] == "excluded" or verification_status == "verified_closed" or eligibility.get("status") == "ineligible":
        suitability = "excluded"
    elif verification_status != "verified_active" or evaluated.get("verification_stale"):
        suitability = "unverified"
    elif (decision["role_family_compatibility"] == "compatible" and decision["location_compatibility"] == "compatible"
          and decision["seniority_compatibility"] in {"compatible", "not_requested"}
          and decision["technology_compatibility"] == "compatible"
          and eligibility.get("status") in {"eligible", "needs_review"}):
        suitability = "needs_review" if conflicts else "recommended"
    else:
        suitability = "needs_review"
    why = list(decision.get("preliminary_reasons") or [])
    if verification_status == "verified_active":
        why.append("authoritative ATS lookup confirms the posting is active")
    if evaluated.get("fit"):
        why.append(f"canonical Job-Pipe fit score is {evaluated['fit']['score']}")
    uncertainties = list(decision.get("uncertainties") or [])
    uncertainties.extend(conflict["evidence"] for conflict in conflicts)
    if eligibility.get("status") == "ineligible":
        why.extend(eligibility.get("evidence", []))
        why.extend(eligibility.get("concerns", []))
    if eligibility.get("status") == "needs_review":
        uncertainties.extend(eligibility.get("concerns", []))
        if eligibility.get("missing_applicant_information"):
            uncertainties.extend(eligibility["missing_applicant_information"])
    source = evaluated.get("authoritative_source") or (lead.get("sources") or [None])[0]
    evaluated.update({
        "suitability": suitability,
        "source": source,
        "role_family": decision["role_family"],
        "role_family_compatibility": decision["role_family_compatibility"],
        "role_family_evidence": decision["role_family_evidence"],
        "location_compatibility": decision["location_compatibility"],
        "location_evidence": decision["location_evidence"],
        "seniority": decision["seniority"],
        "seniority_compatibility": decision["seniority_compatibility"],
        "seniority_evidence": decision["seniority_evidence"],
        "technology_compatibility": decision["technology_compatibility"],
        "technology_evidence": decision["technology_evidence"],
        "experience_evidence": evaluated.get("requirements", {}).get("experience") or decision.get("experience_requirements", []),
        "consistency_conflicts": conflicts,
        "eligibility_status": eligibility.get("status"),
        "important_requirements": list(dict.fromkeys([*(evaluated.get("requirements", {}).get("required", [])), *decision.get("important_requirements", [])])),
        "compensation_evidence": evaluated.get("salary") or lead.get("salary_text") or None,
        "friction_factors": decision.get("friction_evidence", {}),
        "reasons": list(dict.fromkeys(why)),
        "uncertainties": list(dict.fromkeys(uncertainties)),
        "supported_application_destination": (evaluated.get("application_url") or evaluated.get("posting_url") or lead.get("apply_url") or lead.get("source_url")) if evaluated.get("form_support") != "unsupported_destination" else None,
        "preflight": decision,
    })
    return evaluated


def _evaluate_candidate(run_id: str, request: dict[str, Any], progress: dict[str, Any], discovery_id: int) -> None:
    from jobpipe.workflows.suitability import assess_candidate
    criteria = Criteria.model_validate(request["criteria"])
    profile = SearchProfile.model_validate(request["profile"])
    attempted_private = False
    try:
        lead = discovery_index.get_discovery(discovery_id, include_private=False)
    except ValueError:
        if not request.get("include_inbox"):
            raise
        # A private-only lead is used solely to resolve its public ATS identity.
        # Do not persist or return its private facts or source details.
        preview = verification.verify_discovery(discovery_id, dry_run=True, include_private=True)
        if preview["status"] == "candidate_match" and progress["authoritative_lookups"] < request["limits"]["authoritative_lookups"]:
            progress["authoritative_lookups"] += 1
            _save(run_id, progress)
            private_result = verification.verify_discovery(discovery_id, include_private=True)
            progress["private_inbox_lookup_attempts"] = progress.get("private_inbox_lookup_attempts", 0) + 1
            if private_result["status"] == "verified_active":
                progress["private_inbox_verified_active"] = progress.get("private_inbox_verified_active", 0) + 1
            attempted_private = True
        elif preview["status"] == "candidate_match":
            progress["private_inbox_budget_blocked"] = progress.get("private_inbox_budget_blocked", 0) + 1
            if "authoritative_lookups" not in progress["limits_reached"]:
                progress["limits_reached"].append("authoritative_lookups")
        try:
            lead = discovery_index.get_discovery(discovery_id, include_private=False)
        except ValueError:
            progress["private_inbox_unresolved"] = progress.get("private_inbox_unresolved", 0) + 1
            progress["cursor"] += 1
            progress["inspected"] += 1
            _save(run_id, progress)
            return
    initial = assess_candidate(lead, criteria, profile)
    current = verification.status(discovery_id)
    lookup_key = (lead.get("sources") or ["unknown"])[0]
    source_progress = progress.setdefault("source_progress", {}).setdefault(lookup_key, {
        "status": "reused", "fetched": 0, "retained": 0, "inspected": 0, "verification_requests": 0})
    if not attempted_private and initial["preliminary_suitability"] != "excluded" and (current["status"] != "verified_active" or current.get("stale")):
        if progress["authoritative_lookups"] < request["limits"]["authoritative_lookups"]:
            preview = verification.verify_discovery(discovery_id, dry_run=True, include_private=False)
            use_private = False
            if preview["status"] == "unresolved" and request.get("include_inbox"):
                private = db.fetch_one("SELECT 1 FROM job_observations WHERE discovery_id=? AND source_type='gmail' AND private=1 LIMIT 1", (discovery_id,))
                if private:
                    preview = verification.verify_discovery(discovery_id, dry_run=True, include_private=True)
                    use_private = preview["status"] == "candidate_match"
            if preview["status"] == "candidate_match":
                progress["authoritative_lookups"] += 1
                source_progress["verification_requests"] += 1
                counts = progress.setdefault("verification_by_source", {})
                counts[lookup_key] = counts.get(lookup_key, 0) + 1
                _save(run_id, progress)
                result = verification.verify_discovery(discovery_id, include_private=use_private)
                if use_private:
                    progress["private_inbox_lookup_attempts"] = progress.get("private_inbox_lookup_attempts", 0) + 1
                    if result["status"] == "verified_active":
                        progress["private_inbox_verified_active"] = progress.get("private_inbox_verified_active", 0) + 1
                if use_private and result["status"] not in {"verified_active", "verified_closed"}:
                    progress["private_inbox_unresolved"] = progress.get("private_inbox_unresolved", 0) + 1
                    progress["cursor"] += 1
                    progress["inspected"] += 1
                    _save(run_id, progress)
                    return
            else:
                verification.verify_discovery(discovery_id, include_private=False)
        elif "authoritative_lookups" not in progress["limits_reached"]:
            progress["limits_reached"].append("authoritative_lookups")
    current = verification.status(discovery_id)
    if current["status"] not in {"verified_active", "verified_closed"} and db.fetch_one(
            "SELECT 1 FROM job_observations WHERE discovery_id=? AND private=1 LIMIT 1", (discovery_id,)):
        # Historical attempts may have been derived from a private projection.
        # Do not expose their candidate identities through a public result row.
        if request.get("include_inbox"):
            progress["private_inbox_unresolved"] = progress.get("private_inbox_unresolved", 0) + 1
        progress["cursor"] += 1
        progress["inspected"] += 1
        _save(run_id, progress)
        return
    facts = current.get("evidence", {}).get("facts", {})
    verified_lead = {**lead, **facts}
    decision = assess_candidate(verified_lead, criteria, profile)
    if decision["preliminary_suitability"] == "excluded":
        for blocker in decision.get("hard_blockers", []):
            diagnostic_key = {"role_family": "role_family_exclusions", "location": "location_exclusions", "seniority": "seniority_exclusions"}.get(blocker)
            if diagnostic_key:
                progress[diagnostic_key] = progress.get(diagnostic_key, 0) + 1
        evaluated = {"discovery_id": discovery_id, "title": verified_lead.get("title"), "employer": verified_lead.get("company"),
                     "verification_status": current["status"], "verification_stale": current.get("stale", False),
                     "authoritative_source": current.get("authoritative_source"), "location": verified_lead.get("location"),
                     "remote_type": verified_lead.get("remote_type"), "eligibility": None, "fit": None,
                     "requirements": {"required": [], "preferred": [], "experience": [], "missing": []},
                     "application_url": verified_lead.get("apply_url")}
    else:
        score_qualified = (decision["role_family_compatibility"] == "compatible"
            and decision["location_compatibility"] == "compatible"
            and decision["seniority_compatibility"] != "incompatible"
            and decision["technology_compatibility"] == "compatible")
        evaluated = verification.evaluate(discovery_id, profile=profile, include_fit=score_qualified)
    if evaluated.get("fit") and evaluated["fit"]["score"] < criteria.minimum_fit_score:
        decision["hard_blockers"].append("minimum_fit_score")
        decision["preliminary_suitability"] = "excluded"
    try:
        from jobpipe.application.browser_contract import validate_greenhouse_url
        validate_greenhouse_url(str(verified_lead.get("apply_url") or ""))
        support = "candidate_supported_variant_requires_inspection"
    except ValueError:
        support = "unsupported_destination"
    evaluated.update(criteria_status="mismatch" if decision["hard_blockers"] else "uncertain" if decision["uncertainties"] else "match",
        criteria_concerns=list(decision["hard_blockers"]) + list(decision["uncertainties"]), salary=verified_lead.get("salary_text") or None,
        posting_url=verified_lead.get("source_url") or verified_lead.get("apply_url"), form_support=support,
        observed_at=verified_lead.get("last_observed"), source_provenance=verified_lead.get("sources", []))
    evaluated = _decorate_evaluation(evaluated, verified_lead, decision, request)
    if request.get("discovery_batch_version"):
        from jobpipe.workflows.shortlist import project
        from jobpipe.assessment.learning import load_learned_weights
        with closing(db.connect(mode="ro")) as conn:
            handoff = project(conn, lead, profile=profile, weights=load_learned_weights())
        for key in ("job_id", "tracker_status", "review_status", "application_status", "notes", "followup_at",
                    "application_url", "link_status", "link_evidence", "link_last_checked_at", "previous_verified_status",
                    "previous_verified_at", "last_attempt_status", "queue", "missing_fields", "possible_duplicates"):
            evaluated[key] = handoff.get(key)
        evaluated["discovery_batch_version"] = 1
        if evaluated.get("fit") or handoff["link_status"] == "user_reported_open":
            evaluated["fit"] = handoff["fit"]
        evaluated["supported_application_destination"] = handoff["application_url"]
        if handoff["queue"] == "followups":
            evaluated.update(suitability="followup", next_action=handoff["next_action"])
        elif handoff["queue"] == "inactive":
            evaluated.update(suitability="excluded", next_action=handoff["next_action"])
        elif handoff["queue"] == "review" and evaluated["suitability"] == "recommended":
            evaluated.update(suitability="needs_review", next_action=handoff["next_action"])
        elif (handoff["link_status"] == "user_reported_open" and handoff["queue"] == "next"
              and decision["preliminary_suitability"] == "candidate"
              and not evaluated.get("consistency_conflicts")):
            evaluated.update(suitability="recommended", eligibility=handoff["eligibility"],
                             next_action="apply_manually")
        if evaluated.get("fit") and evaluated["fit"]["score"] < criteria.minimum_fit_score:
            evaluated.update(suitability="excluded", next_action="review_discovery_evidence")
    if evaluated.get("verification_status") == "verified_active":
        progress["verified_active"] = progress.get("verified_active", 0) + 1
    if (evaluated.get("eligibility") or {}).get("status") == "needs_review":
        progress["eligibility_uncertainties"] = progress.get("eligibility_uncertainties", 0) + 1
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("INSERT INTO workflow_opportunities(run_id,discovery_id,evaluation_json) VALUES(?,?,?) ON CONFLICT(run_id,discovery_id) DO UPDATE SET evaluation_json=excluded.evaluation_json", (run_id, discovery_id, _json(evaluated)))
    source_progress["inspected"] += 1
    progress["cursor"] += 1
    progress["inspected"] += 1
    _save(run_id, progress)


def _new_search_step(run_id: str, request: dict[str, Any], progress: dict[str, Any]) -> bool:
    if progress.get("source_cursor", 0) < len(request.get("sources", [])):
        return _acquire_source(run_id, request, progress)
    if progress.get("candidate_schedule") is None:
        progress["candidate_schedule"] = _create_candidate_schedule(run_id, request, progress)
        progress["candidate_ids"] = []
        _save(run_id, progress, "candidate_schedule_created")
        return True
    schedule = progress["candidate_schedule"]
    index_cursor = progress.get("index_cursor", 0)
    if index_cursor < len(schedule):
        item = schedule[index_cursor]
        if item["kind"] == "staged":
            discovery_id = _materialize_staged_candidate(run_id, item["candidate_key"])
            progress["indexed"] += 1
        else:
            discovery_id = int(item["discovery_id"])
        if discovery_id not in progress["candidate_ids"]:
            progress["candidate_ids"].append(discovery_id)
        progress["index_reservations"] = len(progress["candidate_ids"])
        progress["index_cursor"] = index_cursor + 1
        _save(run_id, progress)
        return True
    candidate_ids = progress["candidate_ids"]
    if progress.get("cursor", 0) >= len(candidate_ids):
        progress["phase"] = "awaiting_selection"
        _save(run_id, progress, "shortlist_ready")
        return False
    discovery_id = int(candidate_ids[progress["cursor"]])
    completed = next((row for row in _rows(run_id) if row["discovery_id"] == discovery_id and row["evaluation_json"]), None)
    if completed:
        progress["cursor"] += 1
        progress["inspected"] += 1
        _save(run_id, progress)
        return True
    _evaluate_candidate(run_id, request, progress, discovery_id)
    return True


def _search_step(run_id: str, request: dict[str, Any], progress: dict[str, Any]) -> bool:
    if not progress.get("suitability_version"):
        return _legacy_search_step(run_id, request, progress)
    return _new_search_step(run_id, request, progress)


def _update_item(run_id: str, did: int, **values: Any) -> None:
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("UPDATE workflow_opportunities SET " + ",".join(f"{k}=?" for k in values) + " WHERE run_id=? AND discovery_id=?", (*values.values(), run_id, did))


def _prepare_item(run_id: str, row: dict[str, Any], request: dict[str, Any], progress: dict[str, Any]) -> None:
    did, limits = row["discovery_id"], request["limits"]
    previous_evaluation = json.loads(row["evaluation_json"] or "{}")
    if previous_evaluation.get("next_action") == "apply_manually":
        # Manual handoff is useful without an executor session. It never turns a
        # user-open report into authoritative verification or submission approval.
        _update_item(run_id, did, job_id=previous_evaluation.get("job_id"),
                     preparation_state="manual_application_handoff",
                     error_json=_json({"code": "manual_handoff", "application_url": previous_evaluation.get("application_url")}))
        return
    if row["session_id"] and execution.get_status(row["session_id"])["state"] in {"awaiting_review", "approved_for_submission", "submitting", "submission_uncertain", "confirmed_submitted", "cancelled"}:
        return
    current = verification.status(did)
    if current["status"] != "verified_active" or current.get("stale"):
        if progress["authoritative_lookups"] >= limits["authoritative_lookups"]:
            if "authoritative_lookups" not in progress["limits_reached"]:
                progress["limits_reached"].append("authoritative_lookups")
            _save(run_id, progress)
            raise ValueError("Authoritative lookup budget exhausted; current verification required")
        progress["authoritative_lookups"] += 1
        _save(run_id, progress)
        verification.verify_discovery(did, include_private=bool(request.get("include_inbox")))
    evaluated = verification.evaluate(did, profile=SearchProfile.model_validate(request["profile"]))
    _update_item(run_id, did, preparation_evaluation_json=_json(evaluated))
    if evaluated["verification_status"] != "verified_active" or evaluated.get("verification_stale") or (evaluated.get("eligibility") or {}).get("status") != "eligible":
        raise ValueError("Current posting verification and confirmed eligibility are required")
    job_id = discovery_index.promote(did)["job_id"]
    _update_item(run_id, did, job_id=job_id)
    existing = db.get_application(job_id)
    if existing and existing["status"] in {"applied", "interview", "offer"}:
        raise ValueError("Tracker records an existing submission; duplicate preparation blocked")
    if db.get_job(job_id)["status"] not in {"saved", "packaged"}:
        services.save_job(job_id)
    from jobpipe.preparation.package import existing_package
    if not existing_package(dict(db.get_job(job_id))):
        if progress["packages"] >= limits["packages"]:
            if "packages" not in progress["limits_reached"]:
                progress["limits_reached"].append("packages")
            _save(run_id, progress)
            raise ValueError("Package limit reached")
        progress["packages"] += 1
        _save(run_id, progress)
    package = services.prepare_application(job_id, require_eligible=True)
    _update_item(run_id, did, package_directory=package["package_directory"])
    from jobpipe.preparation.resume_document import prepare_resume_document
    prepare_resume_document(job_id)
    readiness = services.get_application_readiness(job_id)
    if readiness["submission_readiness"] != "ready_for_human_review":
        raise ValueError("Application readiness blocked: " + readiness["next_action"])
    from jobpipe.application.browser_contract import validate_greenhouse_url
    try:
        validate_greenhouse_url(str(db.get_job(job_id)["apply_url"] or ""))
    except ValueError:
        _update_item(run_id, did, preparation_state="unsupported_application_form", error_json=_json({"code": "unsupported_destination"}))
        return
    sid = row["session_id"]
    if not sid:
        # Count every associated session once, including sessions reused from another run.
        if progress["browser_sessions"] >= limits["browser_sessions"]:
            if "browser_sessions" not in progress["limits_reached"]:
                progress["limits_reached"].append("browser_sessions")
            _save(run_id, progress)
            raise ValueError("Browser session limit reached")
        progress["browser_sessions"] += 1
        _save(run_id, progress)
        sid = execution.create_session(job_id)["id"]
        _update_item(run_id, did, session_id=sid)
    state = execution.get_status(sid)
    # Do not disturb review snapshots, approvals, terminal states, or uncertain submissions.
    if state["state"] in {"awaiting_review", "approved_for_submission", "submitting", "submission_uncertain", "confirmed_submitted", "cancelled"}:
        return
    state = execution.inspect_form(sid)
    if state["state"] == "inspecting":
        execution.fill_form(sid, allow_partial=True)
    execution._adapter().close(sid)


def run_worker(run_id: str, task: str, seconds: int, session_ids: list[str]) -> None:
    """Run one worker stage under the parent's lock and remaining-time budget."""
    request, progress = _run(run_id)
    started = time.monotonic()
    try:
        if progress.get("inflight_source"):
            interrupted = progress.pop("inflight_source")
            if progress.get("suitability_version"):
                from jobpipe.configuration.catalog import source_identity_label
                source_index = next((i for i, raw in enumerate(request.get("sources", []))
                                     if source_identity_label(JobSource.model_validate(raw)) == interrupted), None)
                source_info = progress.get("source_progress", {}).get(interrupted, {})
                if source_index is not None and source_info.get("acquisition_attempts", 0) < 2:
                    progress["source_cursor"] = min(progress.get("source_cursor", source_index), source_index)
                    source_info["status"] = "retry_pending"
                    progress["errors"].append({"source": interrupted, "outcome": "interrupted_unknown", "action": "bounded_idempotent_source_retry"})
                else:
                    source_info["status"] = "interrupted_unknown"
                    progress.setdefault("source_skips", []).append({"source": interrupted, "reason": "source_worker_interrupted"})
                    progress["errors"].append({"source": interrupted, "outcome": "interrupted_unknown", "action": "source_retry_limit_reached"})
            else:
                progress["errors"].append({"source": interrupted, "outcome": "interrupted_unknown", "action": "start_new_run_to_fetch_again"})
        # A prior process may have died after consuming a grant. Never click again.
        for row in _rows(run_id):
            if row["session_id"] and execution.get_status(row["session_id"])["state"] == "submitting":
                with closing(db.connect(mode="rw")) as conn, conn:
                    execution._set(conn, row["session_id"], "submission_uncertain", action="workflow_interrupted_submission")
        if task == "search":
            while time.monotonic() - started < seconds - 2:
                if not _search_step(run_id, request, progress):
                    break
        elif task == "prepare":
            progress["phase"] = "preparing"
            _save(run_id, progress)
            for row in _rows(run_id):
                if row["selection"] != "selected":
                    continue
                if time.monotonic() - started >= seconds - 2:
                    break
                try:
                    _prepare_item(run_id, row, request, progress)
                    refreshed = next(r for r in _rows(run_id) if r["discovery_id"] == row["discovery_id"])
                    if refreshed["preparation_state"] not in {"unsupported_application_form", "manual_application_handoff"}:
                        _update_item(run_id, row["discovery_id"], preparation_state="processed", error_json=None)
                except Exception as exc:
                    # Keep private exception details local; stable code and actionable bounded messages only.
                    message = str(exc) if isinstance(exc, ValueError) else "Preparation failed; inspect local configuration and browser state"
                    _update_item(run_id, row["discovery_id"], preparation_state="blocked", error_json=_json({"code": type(exc).__name__, "message": message}))
            else:
                progress["phase"] = "review"
        elif task == "submit":
            for sid in session_ids:
                if time.monotonic() - started >= seconds - 2:
                    break
                try:
                    execution.submit(sid)
                except Exception as exc:
                    progress["errors"].append({"session_id": sid, "code": type(exc).__name__, "action": "inspect_review_queue"})
                finally:
                    execution._adapter().close(sid)
            progress["phase"] = "review"
    except Exception as exc:
        progress["last_error"] = {"code": type(exc).__name__, "action": "inspect_configuration_then_resume"}
    finally:
        # Refund unused time only on ordinary exit, never after a hard kill.
        progress["active_seconds"] -= max(0, seconds - int(time.monotonic() - started) - 1)
        _save(run_id, progress, "worker_checkpoint")
