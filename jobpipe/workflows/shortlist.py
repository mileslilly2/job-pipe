"""Read-only discovery ranking and URL-specific application handoff evidence."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from typing import Any

import jobpipe.core.persistence as db
import jobpipe.discovery.index as discovery_index
from jobpipe.core.models import SearchProfile
from jobpipe.assessment.knowledge import KnowledgeCatalog
from jobpipe.core.utils import now_iso

VIEWS = {"next", "review", "followups", "all"}
SUBMITTED = {"applied", "interview", "offer"}
INACTIVE = {"skipped", "rejected", "archived", "ignored"}


def _fresh(timestamp: str | None) -> bool:
    try:
        return datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")) > datetime.now(timezone.utc) - timedelta(days=7)
    except (ValueError, TypeError):
        return False


def _at_least_as_recent(left: str, right: str | None) -> bool:
    if not right:
        return True
    try:
        return datetime.fromisoformat(left.replace("Z", "+00:00")) >= datetime.fromisoformat(right.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return False


def link_evidence(conn: Any, lead: dict[str, Any], *, include_private: bool = False) -> dict[str, Any]:
    """Keep user reports distinct from authoritative ATS verification."""
    did = lead["discovery_id"]
    url = discovery_index.best_application_url(lead)
    result: dict[str, Any] = {"application_url": url, "link_status": "unchecked" if url else "missing",
        "link_evidence": None, "link_last_checked_at": None, "previous_verified_status": None,
        "previous_verified_at": None, "last_attempt_status": None}
    attempts = conn.execute("SELECT * FROM discovery_verification_attempts WHERE discovery_id=? ORDER BY id DESC", (did,)).fetchall()
    # A private resolution failure can contain private candidate identities. Only
    # public authoritative posting facts may contribute to this projection.
    latest = None
    verified = None
    for attempt in attempts:
        evidence = json.loads(attempt["evidence_json"])
        facts = evidence.get("facts") or {}
        attempt_urls = {discovery_index.normalize_url(facts.get(k)) for k in ("apply_url", "source_url")}
        if facts and url in attempt_urls:
            if verified is None and attempt["verified_at"]:
                verified = attempt
            if latest is None:
                latest = attempt
        elif latest is None and attempt["status"] in {"verification_error", "candidate_match"}:
            # Expose sanitized outcome/time for public checks or authorized inbox
            # reads. Never return candidate URLs or private error text here.
            public_ats = conn.execute("SELECT 1 FROM job_observations WHERE discovery_id=? AND private=0 AND authoritative=1 LIMIT 1", (did,)).fetchone()
            private = conn.execute("SELECT 1 FROM job_observations WHERE discovery_id=? AND private=1 LIMIT 1", (did,)).fetchone()
            if public_ats or not private or include_private:
                latest = attempt
    if verified:
        result.update(previous_verified_status=verified["status"], previous_verified_at=verified["verified_at"])
    if latest:
        result.update(link_last_checked_at=latest["attempted_at"], last_attempt_status=latest["status"])
        if latest["status"] in {"verified_active", "verified_closed"}:
            state = latest["status"] if _fresh(latest["verified_at"]) else "stale"
        else:
            state = "inconclusive"
        result.update(link_status=state, link_evidence="authoritative_ats_lookup")
    elif url:
        # A configured provider's actual board posting is positive evidence;
        # imported HTML and a bare successful HTTP response are not.
        rows = conn.execute("""SELECT * FROM job_observations WHERE discovery_id=? AND private=0
            AND authoritative=1 AND source_type IN ('greenhouse','lever') ORDER BY last_seen_at DESC,id DESC""", (did,)).fetchall()
        for row in rows:
            facts = json.loads(row["facts_json"])
            if url not in {discovery_index.normalize_url(facts.get(k)) for k in ("apply_url", "source_url")}:
                continue
            if all(facts.get(k) for k in ("provider", "external_id", "title", "company")):
                state = "verified_closed" if facts.get("availability") == "closed" else "employer_observed"
                result.update(link_status=state if _fresh(row["last_seen_at"]) else "stale",
                    link_evidence="ats_board_observation", link_last_checked_at=row["last_seen_at"])
                break
    report = conn.execute("""SELECT * FROM discovery_link_reports WHERE discovery_id=? AND url=?
        AND (private=0 OR ?=1) ORDER BY id DESC LIMIT 1""", (did, url, int(include_private))).fetchone()
    if report:
        reported = dict(report)
        result["user_link_report"] = {k: reported[k] for k in ("status", "note", "reported_at")}
        # Explicit dead reports survive routine reimports until a user clears them.
        if report["status"] == "dead":
            result.update(link_status="user_reported_dead", link_evidence="user_report",
                          link_last_checked_at=report["reported_at"])
        elif report["status"] == "open" and _at_least_as_recent(report["reported_at"], result["link_last_checked_at"]):
            result.update(link_status="user_reported_open" if _fresh(report["reported_at"]) else "stale",
                          link_evidence="user_report", link_last_checked_at=report["reported_at"])
        elif report["status"] == "unknown" and result["link_status"] in {"unchecked", "missing"}:
            result.update(link_status="unchecked", link_evidence="user_report", link_last_checked_at=None)
    elif lead.get("canonical_job_id"):
        legacy = conn.execute("""SELECT a.notes,a.updated_at,j.apply_url,j.source_url FROM applications a
            JOIN jobs j ON j.id=a.job_id WHERE a.job_id=?""", (lead["canonical_job_id"],)).fetchone()
        if legacy and str(legacy["notes"] or "").strip().casefold().rstrip(".") == "application link is dead" and url in {
                discovery_index.normalize_url(legacy[k]) for k in ("apply_url", "source_url")}:
            result.update(link_status="user_reported_dead", link_evidence="legacy_tracker_note",
                          link_last_checked_at=None)
    return result


def report_link(discovery_id: int, status: str, note: str = "", *, url: str | None = None) -> dict[str, Any]:
    """Local user action; does not change tracker state or executor verification."""
    from jobpipe.core.errors import ServiceError
    if status not in {"open", "dead", "unknown"}:
        raise ServiceError("invalid_arguments", "Link status must be open, dead, or unknown.")
    lead = discovery_index.get_discovery(discovery_id, include_private=True)
    did = lead["discovery_id"]
    chosen = discovery_index.normalize_url(url) if url else discovery_index.best_application_url(lead)
    if not chosen:
        raise ServiceError("invalid_arguments", "A valid HTTP(S) application URL is required.")
    with closing(db.connect(mode="rw")) as conn, conn:
        public = conn.execute("SELECT payload FROM discovery_public WHERE discovery_id=?", (did,)).fetchone()
        public_facts = json.loads(public[0]) if public else {}
        public_urls = {discovery_index.normalize_url(public_facts.get(k)) for k in ("apply_url", "source_url")}
        private = chosen not in public_urls
        conn.execute("""INSERT INTO discovery_link_reports(discovery_id,url,status,note,reported_at,private)
            VALUES(?,?,?,?,?,?)""", (did, chosen, status, note, now_iso(), int(private)))
        return {"discovery_id": did, **link_evidence(conn, lead, include_private=True)}


def project(conn: Any, lead: dict[str, Any], *, profile: SearchProfile, weights: dict[str, Any],
            include_private: bool = False, catalog: KnowledgeCatalog | None = None,
            applicant_context: tuple[Any, dict[str, Any]] | None = None,
            score_view: str = "all") -> dict[str, Any]:
    """One presentation shared by CLI and existing discovery/workflow services."""
    from jobpipe.assessment.context import scoring_job
    from jobpipe.assessment.status import display_status
    from jobpipe.assessment.score import score_job_fit_v1
    from jobpipe.workflows.models import Criteria
    from jobpipe.workflows.suitability import assess_candidate

    lead = {**lead, "missing_fields": discovery_index.missing_fields(lead)}
    jid = lead.get("canonical_job_id")
    canonical = db.get_job(jid) if jid else None
    scoring = scoring_job(canonical) if canonical is not None else {
        **lead, "primary_role_family": lead.get("role_family"), "canonical_seniority": lead.get("seniority")}
    application = conn.execute("SELECT * FROM applications WHERE job_id=?", (jid,)).fetchone() if jid else None
    analysis = conn.execute("SELECT risk_score FROM job_analysis WHERE job_id=?", (jid,)).fetchone() if jid else None
    app = dict(application) if application else {}
    review = canonical["status"] if canonical is not None else "new"
    tracker = display_status({"status": app.get("status"), "review_status": review}) or "new"
    work_styles = {style.strip().casefold() for style in profile.preferred_work_styles}
    criteria = Criteria(remote=True if work_styles == {"remote"} else None)
    decision = assess_candidate(dict(scoring), criteria, profile)
    # Saved avoid/exclusion settings apply at review time, never at retention time.
    from jobpipe.assessment.classification import normalize_role_family
    excluded = {normalize_role_family(v) for v in [*profile.avoid, *profile.excluded_role_families]
                if normalize_role_family(v) != "other" or v.strip().casefold() == "other"}
    preference_reasons = list(decision["hard_blockers"])
    if lead.get("role_family") in excluded:
        preference_reasons.append("excluded_role_family")
    if lead.get("seniority") in profile.excluded_levels:
        preference_reasons.append("excluded_seniority")
    if any(v.casefold() in str(lead.get("location") or "").casefold() for v in profile.excluded_locations if v):
        preference_reasons.append("excluded_location")
    links = link_evidence(conn, lead, include_private=include_private)
    table = "discovery_private" if include_private else "discovery_public"
    duplicates = [{"discovery_id": row[1] if row[0] == lead["discovery_id"] else row[0], "evidence": row[2]}
        for row in conn.execute(f"""SELECT d.left_id,d.right_id,d.evidence FROM discovery_duplicates d
            JOIN {table} a ON a.discovery_id=d.left_id JOIN {table} b ON b.discovery_id=d.right_id
            WHERE (d.left_id=? OR d.right_id=?) AND (d.private=0 OR ?=1) ORDER BY d.left_id,d.right_id LIMIT 100""",
            (lead["discovery_id"], lead["discovery_id"], int(include_private)))]
    duplicate_conflict = any("conflict" in d["evidence"] for d in duplicates)
    from jobpipe.assessment.eligibility import assess_eligibility, load_applicant
    applicant, raw = applicant_context if applicant_context is not None else load_applicant()
    eligibility = assess_eligibility(scoring, applicant, profile, raw).model_dump()
    missing = list(lead.get("missing_fields", []))
    if tracker in SUBMITTED:
        queue = "followups"
    elif (tracker in INACTIVE or preference_reasons or eligibility["status"] == "ineligible"
          or lead.get("discovery_status") in {"closed", "unavailable", "expired"}
          or links["link_status"] in {"verified_closed", "user_reported_dead"}):
        queue = "inactive"
    elif (missing or decision["uncertainties"] or duplicate_conflict
          or links["link_status"] not in {"verified_active", "employer_observed", "user_reported_open"}):
        queue = "review"
    else:
        queue = "next"
    # Queue membership is independent of fit. Score every candidate in the
    # requested queue before pagination, without scoring unrelated history.
    score, reasons = (score_job_fit_v1(scoring, learned_weights=weights, profile=profile, catalog=catalog)
                      if score_view in {"all", queue} else (None, []))
    item = {**lead, **links, "employer": lead.get("company"), "job_id": jid,
        "job_ids": discovery_index.member_job_ids(conn, lead["discovery_id"]),
        "fit_score": score, "fit": {"score": score, "notes": reasons, "method": "canonical_jobpipe_scorer"},
        "tracker_status": tracker, "review_status": review, "application_status": app.get("status"),
        "notes": app.get("notes"), "followup_at": app.get("followup_at"), "queue": queue,
        "risk_score": analysis[0] if analysis else None,
        "preference_reasons": list(dict.fromkeys(preference_reasons)),
        "uncertainties": decision["uncertainties"], "possible_duplicates": duplicates,
        "eligibility": eligibility,
        "next_action": "review_followup_or_assessment" if queue == "followups" else
            "review_discovery_evidence" if queue != "next" else "apply_manually" if jid else "promote_discovery"}
    return item


def search(*, view: str = "next", min_fit: int = 70, max_risk: int = 40, limit: int = 20,
           offset: int = 0, include_private: bool = False, profile: SearchProfile | None = None,
           eligibility_status: str = "all") -> dict[str, Any]:
    """Rank one bounded queue after applying evidence, tracker, and eligibility gates."""
    from jobpipe.assessment.learning import load_learned_weights
    from jobpipe.assessment.context import selected_profile
    from jobpipe.discovery.availability import STATUS_SQL
    from jobpipe.core.errors import ServiceError
    if view not in VIEWS or not 1 <= limit <= 100 or not 0 <= offset <= 10000 or not 0 <= min_fit <= 100 or not 0 <= max_risk <= 100 or eligibility_status not in {"all", "eligible", "ineligible", "needs_review"}:
        raise ServiceError("invalid_arguments", "Invalid shortlist view, pagination, or score threshold.")
    profile = profile or selected_profile()
    weights = load_learned_weights()
    from jobpipe.assessment.knowledge import load_knowledge
    from jobpipe.assessment.eligibility import load_applicant
    catalog, applicant_context = load_knowledge(), load_applicant()
    table = "discovery_private" if include_private else "discovery_public"
    items = []
    counts = {key: 0 for key in ("next", "review", "followups", "inactive")}
    with closing(db.connect(mode="ro")) as conn:
        for row in conn.execute(f"SELECT payload, ({STATUS_SQL}) FROM {table} p ORDER BY discovery_id"):
            lead = json.loads(row[0]) | {"discovery_status": row[1]}
            item = project(conn, lead, profile=profile, weights=weights, include_private=include_private,
                           catalog=catalog, applicant_context=applicant_context, score_view=view)
            counts[item["queue"]] += 1
            if eligibility_status != "all" and item["eligibility"]["status"] != eligibility_status:
                continue
            # History is useful regardless of current role preferences/fit score.
            if view != "all" and item["queue"] != view:
                continue
            if view in {"next", "review"} and (item["fit_score"] < min_fit or
                    item["risk_score"] is not None and item["risk_score"] > max_risk):
                continue
            items.append(item)
    items.sort(key=lambda item: (-item["fit_score"], item["discovery_id"]))
    total = len(items)
    return {"items": items[offset:offset + limit], "total": total, "limit": limit, "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None, "view": view, "diagnostics": counts}


def render(result: dict[str, Any]) -> None:
    """Readable compact records avoid truncating long URLs and fit explanations."""
    from rich.console import Console
    console = Console(markup=False)
    console.print(f"Shortlist — {result['view']} ({result['total']} result(s))")
    for item in result["items"]:
        ident = f"job {item['job_id']}" if item.get("job_id") else "not saved"
        console.print(f"\nDiscovery {item['discovery_id']} / {ident}: {item.get('title') or 'Unknown title'} — {item.get('company') or 'Unknown employer'}")
        console.print(f"Role: {item.get('role_family') or 'unknown'} | Location: {item.get('location') or 'unknown'} | Fit: {item['fit_score']} | Tracker: {item['tracker_status']}")
        console.print("Fit reasons: " + "; ".join(item["fit"]["notes"]))
        console.print(f"Apply: {item.get('application_url') or 'unknown'}")
        checked = item.get("link_last_checked_at") or ("unknown" if item.get("link_evidence") else "never")
        console.print(f"Link: {item['link_status']} | Checked: {checked} | Evidence: {item.get('link_evidence') or 'none'}")
        console.print(f"Eligibility: {item['eligibility']['status']} | Risk: {item['risk_score'] if item['risk_score'] is not None else 'unknown'}")
        if item.get("notes") or item.get("followup_at"):
            console.print(f"Notes: {item.get('notes') or 'none'} | Follow-up: {item.get('followup_at') or 'none'}")
        for key in ("missing_fields", "preference_reasons", "uncertainties", "possible_duplicates"):
            if item.get(key):
                console.print(f"{key.replace('_', ' ').capitalize()}: {item[key]}")
        console.print(f"Next: {item['next_action']}")
