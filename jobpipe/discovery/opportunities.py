"""Explainable review projections for imported independent employment records.

The v0.6.4 projection keeps seven evidence dimensions independent: occupational
relevance, hard applicant eligibility, competitive fit, posting availability,
application destination readiness, evidence completeness, and duplicate status.
It never merges discoveries, creates canonical jobs, or submits applications
implicitly.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import re
from typing import Any
from urllib.parse import urlsplit

from jobpipe.assessment.opportunity_assessment import (
    assess_hard_eligibility,
    build_competitive_factors,
    build_evidence_completeness,
    classify_occupational_relevance,
)
from jobpipe.core.persistence.database import connect
from jobpipe.discovery import dedup as _dedup
from jobpipe.discovery.external_contracts import ExternalAcquisitionError
from jobpipe.discovery import verification_events


def _date_values(observation: dict[str, Any]) -> list[tuple[str, date]]:
    """Return parsed explicit deadline and expiration dates without inventing dates."""
    values = []
    for kind in ("deadline", "expiration"):
        for item in observation.get("temporal", {}).get(kind, []):
            raw = item.get("normalized_date")
            if raw:
                try:
                    values.append((kind, date.fromisoformat(raw)))
                except ValueError:
                    continue
    return values


def _geographic_status(geography: dict[str, Any], *, country: str = "US", state: str = "WV") -> tuple[str, list[str]]:
    """Legacy v0.6.3 geographic projection retained for callers and tests.

    New opportunity evaluation supplies the applicant's verified residence from
    the canonical profile instead of relying on this backward-compatible
    default. United States wide language remains uncertain because it does not
    explicitly establish state coverage. Worldwide remote or a direct state
    match is positive geographic evidence; missing evidence stays review.
    """
    positive = []
    negative = []
    workplace = str(geography.get("workplace_location") or "").casefold()
    state_label = {"US": "United States", "CA": "Canada", "GB": "United Kingdom"}.get(country, country)
    if state_label.casefold() in workplace or re.search(r"\b" + re.escape(country.lower()) + r"\b", workplace):
        if country != "US" or state == "WV" and ("west virginia" in workplace or re.search(r"\bwv\b", workplace)):
            positive.append(f"{state_label} workplace is explicitly stated")
    if country == "US" and ("west virginia" in workplace or re.search(r"\bwv\b", workplace)):
        positive.append("West Virginia workplace is explicitly stated")
    for item in geography.get("excluded_locations", []):
        text = " ".join(str(item.get(key, "")) for key in ("value", "original")).casefold()
        if (state != "WV" and state.casefold() in text) or (state == "WV" and ("west virginia" in text or re.search(r"\bwv\b", text))):
            negative.append(f"{state} is explicitly excluded")
    for item in geography.get("permitted_locations", []):
        text = " ".join(str(item.get(key, "")) for key in ("value", "original")).casefold()
        if state != "WV" and state.casefold() in text:
            positive.append(f"{state} is explicitly permitted")
        elif state == "WV" and ("west virginia" in text or re.search(r"\bwv\b", text)):
            positive.append("West Virginia is explicitly permitted")
        elif "worldwide" in text:
            positive.append("Worldwide work location is explicitly permitted")
        elif re.search(r"\b(?:us|usa|united states)\b", text):
            positive.append("United States is named, but state coverage is unspecified")
    if negative:
        return "explicitly_ineligible", negative
    if geography.get("remote_arrangement") == "worldwide_remote" and geography.get("evidence"):
        positive.append("Producer classified the role as worldwide remote")
        return "eligible_geography_evidence", positive
    if geography.get("remote_arrangement") == "worldwide_remote":
        return "eligibility_uncertain", ["Worldwide-remote classification has no supporting geographic evidence"]
    if any("explicitly permitted" in item or "workplace is explicitly stated" in item for item in positive):
        return "eligible_geography_evidence", positive
    if positive:
        return "eligibility_uncertain", positive
    return "eligibility_uncertain", ["No explicit West Virginia work-location evidence"]


def _destination_syntax(candidate: dict[str, Any]) -> bool:
    """Check candidate route shape without claiming reachability or functionality."""
    url = candidate.get("url")
    if url:
        try:
            parts = urlsplit(url)
            return bool(parts.scheme in {"http", "https"} and parts.hostname and
                        not parts.username and not parts.password and not parts.fragment)
        except ValueError:
            return False
    email = candidate.get("email")
    return bool(email and re.fullmatch(r"[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+", email))


def _temporal_signals(observation: dict[str, Any] | None, today: date | None) -> dict[str, Any]:
    """Classify explicit temporal/availability evidence without inferring openness."""
    current_day = today or datetime.now(timezone.utc).date()
    if observation is None:
        return {"expired": False, "closed": False, "conflicting": False, "passed": [], "future": [],
                "rolling": False, "availability": "unknown", "dates": []}
    dates = _date_values(observation)
    passed = [(kind, value.isoformat()) for kind, value in dates if value < current_day]
    future = [(kind, value.isoformat()) for kind, value in dates if value >= current_day]
    temporal = observation.get("temporal", {})
    closures = temporal.get("closure", []) or []
    conflicting_dates = any(
        len({item.get("normalized_date") for item in temporal.get(kind, []) if item.get("normalized_date")}) > 1
        for kind in ("deadline", "expiration")
    )
    availability = (observation.get("availability") or {}).get("status") or "unknown"
    expired = bool(passed) or availability == "expired"
    closed = bool(closures) or availability in {"confirmed_closed", "closed", "removed_or_unavailable"}
    conflicting = availability == "conflicting" or conflicting_dates or (
        bool(closures) and availability == "confirmed_open")
    return {"expired": expired, "closed": closed, "conflicting": conflicting,
            "passed": passed, "future": future, "rolling": bool(temporal.get("rolling_application")),
            "availability": availability, "dates": dates}


def classify_observation(observation: dict[str, Any], *, today: date | None = None) -> dict[str, Any]:
    """Map one current producer observation to an evidence-labeled review state.

    Args:
        observation: Schema-validated immutable producer observation.
        today: Optional UTC calendar date for deterministic deadline checks.
    Returns:
        Availability, geographic, destination and review classification details.
    """
    # 1. Parse only normalized producer dates; preserve unknown expressions in the source row.
    current_day = today or datetime.now(timezone.utc).date()
    availability = observation["availability"]["status"]
    dates = _date_values(observation)
    passed = [(kind, value.isoformat()) for kind, value in dates if value < current_day]
    future = [(kind, value.isoformat()) for kind, value in dates if value >= current_day]
    closures = observation["temporal"].get("closure", [])
    conflicting_dates = any(len({item.get("normalized_date") for item in observation["temporal"].get(kind, [])
                                 if item.get("normalized_date")}) > 1 for kind in ("deadline", "expiration"))
    geography_status, geographic_evidence = _geographic_status(observation["geography"])
    candidates = observation.get("application_destinations", [])
    routes = [item for item in candidates if item["type"] in {
        "direct_application_url", "application_form", "external_recruitment_portal", "application_email"
    } and _destination_syntax(item)]
    destination_candidates = []
    for candidate in candidates:
        syntactically_valid = _destination_syntax(candidate)
        if candidate["type"] == "posting_review_url":
            route_status = "posting_review_only"
        elif candidate["type"] == "general_careers_page":
            route_status = "general_careers_page_review"
        elif candidate["type"] == "unknown":
            route_status = "unknown_destination"
        elif not syntactically_valid:
            route_status = "invalid_destination"
        else:
            route_status = "observed_unverified"
        destination_candidates.append({**candidate, "syntactically_valid": syntactically_valid,
                                       "destination_status": route_status,
                                       "reachability_status": "not_checked_by_recipient",
                                       "posting_specificity": "not_independently_assessed"})
    destination_status = "observed_unverified" if routes else "invalid_or_requires_review"
    # 2. Explicit expired/closed/conflicting evidence outranks unresolved positive signals.
    if passed or availability == "expired":
        classification = "explicitly_expired"
        reasons = ["Explicit deadline or expiration is in the past"]
    elif closures or availability == "confirmed_closed":
        classification = "explicitly_closed"
        reasons = ["Producer observation records explicit closure evidence"]
    elif availability == "conflicting" or conflicting_dates:
        classification = "insufficient_evidence"
        reasons = ["Producer observation contains conflicting availability or temporal evidence"]
    elif geography_status == "explicitly_ineligible":
        classification = "explicitly_ineligible"
        reasons = geographic_evidence
    else:
        classification = "promising_requires_verification"
        reasons = ["Producer-side availability is not independent current verification"]
        if geography_status == "eligibility_uncertain":
            reasons.append("West Virginia eligibility needs review")
        if not routes:
            reasons.append("No supported application destination candidate was observed")
    # 3. Return evidence dimensions separately so fit never substitutes for eligibility or availability.
    return {"classification": classification, "availability_observation": availability,
            "availability_verified": False, "geographic_eligibility": geography_status,
            "geographic_evidence": geographic_evidence, "application_destination_status": destination_status,
            "application_destinations": routes, "destination_candidates": destination_candidates,
            "temporal_evidence": observation["temporal"], "geography_observations": observation["geography"],
            "work_authorization_requirements": observation["geography"].get("work_authorization", []),
            "timezone_restrictions": observation["geography"].get("timezone_restrictions", []),
            "expired_dates": passed, "future_dates": future,
            "rolling_application": observation["temporal"].get("rolling_application", False), "reasons": reasons}


def _applicant_skills(raw: dict[str, Any], conn: Any) -> list[str]:
    """Return applicant skill labels from legacy or canonical local evidence."""
    skills: list[str] = []
    values = raw.get("skills") if isinstance(raw, dict) else None
    if isinstance(values, dict):
        for group in values.values():
            if isinstance(group, list):
                skills.extend(str(item) for item in group if str(item).strip())
    elif isinstance(values, list):
        skills.extend(str(item) for item in values if str(item).strip())
    if not skills:
        try:
            active = conn.execute("SELECT active FROM applicant_profiles WHERE id='candidate'").fetchone()
            if active and active[0]:
                from jobpipe.applicant.profile import candidate_projection
                projection = candidate_projection()
                for group in getattr(projection, "skills", {}).values():
                    if isinstance(group, list):
                        skills.extend(str(item) for item in group if str(item).strip())
        except Exception:
            skills = []
    return list(dict.fromkeys(skills))


def _normalize_outcome(status: str | None) -> str:
    """Map legacy and v0.6.4 verification statuses to canonical availability evidence."""
    return {"confirmed_open": "confirmed_open", "verified_active": "confirmed_open",
            "confirmed_closed": "confirmed_closed", "verified_closed": "confirmed_closed",
            "expired": "expired", "removed_or_unavailable": "removed_or_unavailable",
            "accessible_unknown": "accessible_unknown", "verification_blocked": "verification_blocked",
            "conflicting_evidence": "conflicting_evidence", "unknown": "unknown"}.get(str(status or ""), str(status or "unknown"))


def _availability_dimension(observation: dict[str, Any] | None, temporal: dict[str, Any],
                            verification_status: str, fresh: bool, verification_fresh: bool) -> tuple[str, str]:
    """Return v0.6.4 availability status and a concise reason."""
    if verification_status == "conflicting_evidence":
        return "conflicting_evidence", "Fresh verification sources conflict on current availability"
    if temporal["conflicting"]:
        return "conflicting_evidence", "Posting contains conflicting availability/temporal evidence"
    if temporal["expired"]:
        return "expired", "Explicit producer deadline or expiration is in the past"
    if temporal["closed"] and not (verification_status == "confirmed_open" and verification_fresh):
        return "closed_or_removed", "Producer observation records closure/removal evidence"
    if fresh and verification_status == "confirmed_open":
        return "confirmed_current", "Fresh independent/authoritative evidence explicitly states current open status"
    if fresh and verification_status == "confirmed_closed":
        return "closed_or_removed", "Fresh independent/authoritative evidence explicitly states closed status"
    if fresh and verification_status == "removed_or_unavailable":
        return "closed_or_removed", "Fresh posting lookup returned 404/410 removed or unavailable evidence"
    if fresh and verification_status == "verification_blocked":
        return "inaccessible", "Verification was blocked by access, robots, network or response limits"
    if fresh and verification_status == "expired":
        return "expired", "Fresh independent evidence indicates an explicit expiration"
    if fresh and verification_status == "accessible_unknown":
        return "accessible_unverified", "Fresh independent check found an accessible page without explicit current-open/closed status"
    if observation is not None:
        status = (observation.get("availability") or {}).get("status")
        if status == "confirmed_open" or status == "accessible_unknown":
            return "accessible_unverified", "Posting is accessible but independent current-open evidence is absent"
        if status == "unknown":
            return "unknown", "No availability evidence is available"
        return "accessible_unverified", "Producer observation is not independent current verification"
    return "unknown", "No intelligence observation is available"


def _destination_dimension(observation: dict[str, Any] | None,
                           destination_reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Assess application destination readiness independently of fit/availability."""
    if observation is None:
        return {"status": "requires_destination_review", "route_verified": False,
                "human_review_needed": True, "routes": [], "email_candidates": [],
                "posting_review_urls": [], "reasons": ["No intelligence observation or destination evidence"]}
    reviews_by_index = {item["candidate_index"]: item for item in destination_reviews}
    routes: list[dict[str, Any]] = []
    emails: list[dict[str, Any]] = []
    posting_pages: list[dict[str, Any]] = []
    verified_route_url: str | None = None
    for index, candidate in enumerate(observation.get("application_destinations", [])):
        review = reviews_by_index.get(index)
        syntax = _destination_syntax(candidate)
        kind = candidate.get("type")
        if kind in {"direct_application_url", "application_form", "external_recruitment_portal"} and candidate.get("url") and syntax:
            status = "observed_unverified"
            if review and review.get("status") == "verified_application_route":
                status = "human_reviewed_route"
                if verified_route_url is None:
                    verified_route_url = candidate.get("url")
            elif review and review.get("status") in {"requires_authentication", "requires_human_review", "invalid", "unavailable"}:
                status = review["status"]
            routes.append({"candidate_index": index, "type": kind, "url": candidate.get("url"),
                           "label": candidate.get("label"), "destination_status": status,
                           "human_reviewed": bool(review), "review_status": review.get("status") if review else None,
                           "evidence": review.get("evidence") if review else None,
                           "functionality_verified": bool(candidate.get("functionality_verified"))})
        elif kind == "application_email" and candidate.get("email") and syntax:
            status = review.get("status") if review else "email_manual_only"
            emails.append({"candidate_index": index, "type": kind, "email": candidate.get("email"),
                           "label": candidate.get("label"), "destination_status": status,
                           "human_reviewed": bool(review), "evidence": review.get("evidence") if review else None})
        elif kind in {"posting_review_url", "general_careers_page"}:
            posting_pages.append({"candidate_index": index, "type": kind, "url": candidate.get("url"),
                                  "destination_status": "posting_review_only" if kind == "posting_review_url" else "general_careers_page_review"})
    if verified_route_url:
        status = "human_reviewed_route"
        reason = "Human-reviewed supported application route is present"
    elif routes:
        status = "observed_unverified"
        reason = "Observed application destination is syntactically valid but not human-reviewed"
    elif emails:
        status = "email_only_manual"
        reason = "Only an email route is observed; manual preparation remains necessary and no email is sent"
    elif posting_pages:
        status = "requires_destination_review"
        reason = "Only a posting review page or general careers page is observed; neither is an application route"
    else:
        status = "invalid_or_unknown"
        reason = "No supported application destination is observed"
    return {"status": status, "route_verified": bool(verified_route_url), "verified_route_url": verified_route_url,
            "human_review_needed": not bool(verified_route_url), "routes": routes, "email_candidates": emails,
            "posting_review_pages": posting_pages, "reasons": [reason]}


def _destination_review_rows(conn: Any, crawl_ids: list[str]) -> dict[tuple[str, str, str, int], dict[str, Any]]:
    """Return latest human destination reviews in one bounded read."""
    if not crawl_ids:
        return {}
    placeholders = ",".join("?" for _ in crawl_ids)
    latest: dict[tuple[str, str, str, int], dict[str, Any]] = {}
    for row in conn.execute(
            f"""SELECT crawl_id,record_id,observation_id,candidate_index,status,evidence,reviewed_at,id
                FROM intelligence_destination_reviews WHERE crawl_id IN ({placeholders})
                ORDER BY id ASC""", crawl_ids):
        latest[(row["crawl_id"], row["record_id"], row["observation_id"], row["candidate_index"])] = dict(row)
    return latest


def _observation_and_records(conn: Any) -> list[dict[str, Any]]:
    """Read every employment record and its latest observation/verification in one snapshot."""
    rows = conn.execute("""SELECT s.crawl_id,s.id,s.record_json,s.discovery_id,s.resolution,
        i.record_json AS intelligence_json,i.id AS observation_id,i.observed_at AS observation_observed_at,
        v.status AS verification_status,v.verified_at,v.attempted_at,v.evidence_json AS independent_evidence,
        v.reason AS independent_reason,v.response_status,v.bytes_read,
        a.status AS ats_verification_status,a.verified_at AS ats_verified_at,
        a.stale_after AS ats_stale_after,a.authoritative_source_json AS ats_source,
        a.evidence_json AS ats_evidence,a.error_code AS ats_error_code
        FROM structured_records s
        LEFT JOIN intelligence_observations i ON i.crawl_id=s.crawl_id AND i.record_id=s.id
          AND i.id=(SELECT i2.id FROM intelligence_observations i2
            WHERE i2.crawl_id=s.crawl_id AND i2.record_id=s.id
            ORDER BY i2.observed_at DESC,i2.id DESC LIMIT 1)
        LEFT JOIN independent_verification_attempts v ON v.crawl_id=s.crawl_id AND v.record_id=s.id
          AND v.id=(SELECT max(v2.id) FROM independent_verification_attempts v2
            WHERE v2.crawl_id=s.crawl_id AND v2.record_id=s.id)
        LEFT JOIN discovery_verification_attempts a ON a.discovery_id=s.discovery_id
          AND a.id=(SELECT max(a2.id) FROM discovery_verification_attempts a2 WHERE a2.discovery_id=s.discovery_id)
        WHERE json_extract(s.record_json,'$.extractor.schema')='employment'
        ORDER BY s.crawl_id,s.id""").fetchall()
    return [dict(row) for row in rows]


def _bulk_discovery_context(conn: Any, rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Load public discovery payloads and observation provenance in bulk."""
    ids = sorted({int(row["discovery_id"]) for row in rows if row["discovery_id"] is not None})
    context: dict[int, dict[str, Any]] = {did: {"payload": {}, "observations": []} for did in ids}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT discovery_id,payload FROM discovery_public WHERE discovery_id IN ({placeholders})", chunk):
            context.setdefault(int(row["discovery_id"]), {"payload": {}, "observations": []})["payload"] = json.loads(row["payload"])
        for row in conn.execute(f"""SELECT discovery_id,source_type,source_id,document_id,source_url,observed_at
            FROM job_observations WHERE private=0 AND discovery_id IN ({placeholders})
            ORDER BY discovery_id,id""", chunk):
            context.setdefault(int(row["discovery_id"]), {"payload": {}, "observations": []})["observations"].append(dict(row))
    return context


def _peer_profiles(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Map discovery IDs to structured record profiles for duplicate evidence."""
    result: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        if row["discovery_id"] is None:
            continue
        record = json.loads(row["record_json"])
        values = record.get("values") or {}
        profile = _dedup.opportunity_profile({
            "company": values.get("employer"), "title": values.get("title"),
            "location": values.get("location"), "source_url": record.get("source", {}).get("source_url"),
            "sources": [f"neon:{row['crawl_id']}"],
        }, source_url=record.get("source", {}).get("source_url"))
        profile.update({"record_id": row["id"], "crawl_id": row["crawl_id"],
                        "document_id": record.get("source", {}).get("document_id")})
        result.setdefault(int(row["discovery_id"]), []).append(profile)
    return result


def _load_evaluation_context(conn: Any) -> dict[str, Any]:
    """Load search profile, scoring catalog, learned weights and verified applicant once."""
    from jobpipe.assessment.context import selected_profile
    from jobpipe.assessment.eligibility import load_applicant
    from jobpipe.assessment.knowledge import load_knowledge
    from jobpipe.assessment.learning import load_learned_weights
    profile = selected_profile()
    return {"profile": profile, "catalog": load_knowledge(), "weights": load_learned_weights(),
            "applicant": load_applicant()}


def _evaluate_item(row: dict[str, Any], observation: dict[str, Any] | None, record: dict[str, Any],
                   job: dict[str, Any], *, context: dict[str, Any], destination_reviews: list[dict[str, Any]],
                   now: datetime, today: date) -> dict[str, Any]:
    """Evaluate one employment record across all independent dimensions."""
    from jobpipe.assessment.classification import classify_job
    from jobpipe.assessment.experience import extract_experience_requirements
    from jobpipe.assessment.facts import extract_job_facts
    from jobpipe.assessment.opportunity_assessment import (
        assess_hard_eligibility,
        build_competitive_factors,
        classify_occupational_relevance,
    )
    from jobpipe.assessment.score import score_job_fit_v1

    profile = context["profile"]
    weights = context["weights"]
    catalog = context["catalog"]
    applicant, raw = context["applicant"]
    # 1. Relevance and hard eligibility use configured profile + verified facts.
    classification = classify_job(job)
    relevance = classify_occupational_relevance(job, profile, classification=classification)
    hard = assess_hard_eligibility(job, applicant, profile, raw=raw, observation=observation)
    # 2. Canonical scoring is computed once with shared goal/catalog/feedback inputs.
    scoring_job = {**job, "primary_role_family": job.get("primary_role_family"),
                   "canonical_seniority": job.get("canonical_seniority") or job.get("seniority") or "unknown"}
    try:
        score, fit_notes = score_job_fit_v1(scoring_job, learned_weights=weights, profile=profile, catalog=catalog)
    except Exception:
        score, fit_notes = None, []
    description = str(job.get("description") or job.get("raw_text") or "")
    facts = extract_job_facts(scoring_job)
    experience = extract_experience_requirements(description)
    competitive = build_competitive_factors(scoring_job, profile, applicant, fit_score=score,
                                            fit_notes=fit_notes, skills=context.get("skills"),
                                            raw=raw, job_facts=facts, classification=classification,
                                            experience=experience)
    # The canonical preference-inclusive assessment remains available through
    # structured_employment.assess/get_job_eligibility; queue evaluation avoids
    # recomputing it per row and keeps hard eligibility separate.
    canonical_eligibility = {"status": "not_assessed_in_queue",
                             "note": "Use structured_employment.assess or get_job_eligibility for canonical preference-inclusive checks."}
    # 3. Temporal and verification evidence remain separate from availability.
    temporal = _temporal_signals(observation, today)
    verification_sources: list[dict[str, Any]] = []
    # Request time bounds freshness for all outcomes; verified_at remains the
    # explicit successful-verification timestamp and is null for accessible
    # unknown/blocked outcomes. A fresh inaccessible or accessible-unknown
    # attempt is evidence of the check, never evidence of current openness.
    attempted_at = datetime.fromisoformat(row["attempted_at"]) if row.get("attempted_at") else None
    independent_fresh = bool(attempted_at and timedelta(0) <= now - attempted_at <= timedelta(days=1))
    ats_verified_at = datetime.fromisoformat(row["ats_verified_at"]) if row.get("ats_verified_at") else None
    ats_stale_after = datetime.fromisoformat(row["ats_stale_after"]) if row.get("ats_stale_after") else None
    ats_fresh = bool(row.get("ats_verification_status") in {"verified_active", "verified_closed"} and
                     ats_verified_at and ats_stale_after and ats_verified_at <= now <= ats_stale_after)
    if independent_fresh:
        verification_sources.append({"mechanism": "bounded_same_origin_http_get",
            "status": row["verification_status"], "attempted_at": row["attempted_at"],
            "verified_at": row["verified_at"],
            "reason": row["independent_reason"], "response_status": row["response_status"],
            "bytes_read": row["bytes_read"],
            "evidence": json.loads(row["independent_evidence"]) if row.get("independent_evidence") else {}})
    if ats_fresh:
        verification_sources.append({"mechanism": "authoritative_ats",
            "status": row["ats_verification_status"], "verified_at": row["ats_verified_at"],
            "authoritative_source": json.loads(row["ats_source"]) if row.get("ats_source") else None,
            "error_code": row["ats_error_code"],
            "evidence": json.loads(row["ats_evidence"]) if row.get("ats_evidence") else {}})
    normalized_outcomes = {_normalize_outcome(item["status"]) for item in verification_sources}
    verification_conflict = len(normalized_outcomes) > 1
    verification_status = ("conflicting_evidence" if verification_conflict else
        next(iter(normalized_outcomes), _normalize_outcome(row.get("verification_status") or row.get("ats_verification_status") or "unknown")))
    verification_fresh = bool(verification_sources) and not verification_conflict
    availability_verified = verification_status == "confirmed_open" and verification_fresh
    availability_status, availability_reason = _availability_dimension(
        observation, temporal, verification_status, bool(verification_sources), verification_fresh)
    # 4. Destination readiness with exact human route review evidence.
    destinations = _destination_dimension(observation, destination_reviews)
    destination_verified = bool(destinations["route_verified"])
    # 5. Evidence completeness summarizes gaps rather than collapsing into fit.
    completeness = build_evidence_completeness(
        record, observation, destination_verified=destination_verified,
        availability_verified=availability_verified)
    # 6. Classification respects hard blockers, relevance, availability, eligibility, and route.
    reasons: list[str] = []
    classification = "promising_requires_verification"
    if record.get("validation") != "valid" or record.get("assessment") != "individual":
        classification = "insufficient_evidence"
        reasons = ["Structured record is not a validated individual employment posting"]
    elif temporal["expired"] or (verification_status == "expired" and verification_fresh):
        classification = "explicitly_expired"
        reasons = ["Explicit deadline or expiration is in the past"]
    elif temporal["closed"]:
        classification = "explicitly_closed"
        reasons = ["Producer observation records explicit closure evidence"]
    elif temporal["conflicting"] or verification_status == "conflicting_evidence":
        classification = "insufficient_evidence"
        reasons = ["Fresh or producer availability evidence conflicts"]
    elif hard["status"] == "ineligible":
        classification = "explicitly_ineligible"
        reasons = [item["evidence"][0] for item in hard["blockers"] if item.get("evidence")] or [
            "Explicit hard eligibility restriction conflicts with verified applicant facts"]
    elif relevance["status"] == "irrelevant":
        classification = "occupationally_irrelevant"
        reasons = relevance["evidence"]
    elif relevance["status"] == "unknown":
        classification = "insufficient_evidence"
        reasons = ["Occupational relevance could not be established from title or description evidence"]
    elif verification_status == "confirmed_closed" and verification_fresh:
        classification = "explicitly_closed"
        reasons = ["Current verification evidence confirms the posting is closed"]
    elif verification_status == "removed_or_unavailable" and bool(verification_sources):
        classification = "insufficient_evidence"
        reasons = ["The posting URL is removed or unavailable; this does not establish that it was filled"]
    elif availability_verified:
        if (hard["status"] != "eligible" or
                hard["geography"]["status"] != "eligible"):
            classification = "requires_eligibility_review"
            reasons = ["Independent availability is confirmed, but hard eligibility is not established",
                       *[item["evidence"][0] for item in hard["unknowns"] if item.get("evidence")][:2]]
        elif not destination_verified:
            classification = "requires_destination_review"
            reasons = ["Availability and hard eligibility are established, but no human-reviewed application route is present"]
            if destinations["email_candidates"]:
                reasons.append("Email route is reviewed but cannot populate application_url; manual preparation remains necessary")
        else:
            classification = "verified_actionable_opportunity"
            reasons = ["Fresh open evidence, established hard eligibility, compatible geography, and a human-reviewed application route are present"]
    else:
        classification = "promising_requires_verification"
        if verification_fresh and verification_status == "accessible_unknown":
            reasons = ["Fresh independent check found an accessible page without explicit current-open/closed status"]
        elif verification_fresh and verification_status == "verification_blocked":
            reasons = ["Fresh independent verification was inaccessible or blocked"]
        elif verification_fresh:
            reasons = ["Fresh independent verification did not establish current availability"]
        else:
            reasons = ["Independent current availability verification is missing or stale"]
        if relevance["status"] == "unknown":
            reasons.append("Occupational relevance could not be established from title/description")
        if hard["status"] == "unknown":
            reasons.append("Hard eligibility evidence is incomplete or unknown")
        if availability_status == "inaccessible":
            reasons.append(availability_reason)
    item_duplicate_status = "no_candidate_recorded"
    duplicate_candidates: list[dict[str, Any]] = []
    if row.get("discovery_id") is not None:
        duplicate_candidates = context.get("duplicate_lookup", {}).get(int(row["discovery_id"]), [])
    if duplicate_candidates:
        item_duplicate_status = "identity_conflict" if any("conflict" in str(c.get("evidence", "")) for c in duplicate_candidates) else "potential_duplicate"
        if classification not in {"explicitly_expired", "explicitly_closed", "explicitly_ineligible", "insufficient_evidence", "occupationally_irrelevant"}:
            classification = "potential_duplicate"
            reasons = ["Potential duplicate identity requires review; records were not merged"]
    if not reasons:
        reasons = ["Review evidence and choose the next action"]
    fit_band = competitive.get("band") if score is not None else "not_assessed"
    # 7. Display/action views derive from dimensions, never a merged score.
    next_action = _next_action(classification, availability_status, destination_verified,
                               bool(duplicate_candidates), relevance["status"], hard["status"])
    legacy_eligibility_status = {"eligible": "eligible", "ineligible": "ineligible",
                                 "unknown": "needs_review", "conflicting": "needs_review"}[hard["status"]]
    work_auth_requirements = (observation or {}).get("geography", {}).get("work_authorization", [])
    work_auth_checks = [check for check in hard["checks"] if check["kind"] == "work_authorization"]
    work_auth_review = ("requires_verified_profile_comparison" if any(check["status"] != "eligible" for check in work_auth_checks)
                        else "satisfied_by_verified_facts" if work_auth_checks else
                        "requires_verified_profile_comparison" if work_auth_requirements else "no_explicit_requirement_observed")
    geographic_legacy = hard["geography"]["legacy_status"]
    destination_candidates = []
    if observation:
        for candidate in observation.get("application_destinations", []):
            syntax = _destination_syntax(candidate)
            kind = candidate.get("type")
            route_status = ("posting_review_only" if kind == "posting_review_url" else
                            "general_careers_page_review" if kind == "general_careers_page" else
                            "unknown_destination" if kind == "unknown" else
                            "invalid_destination" if not syntax else "observed_unverified")
            destination_candidates.append({**candidate, "syntactically_valid": syntax,
                "destination_status": route_status, "reachability_status": "not_checked_by_recipient",
                "posting_specificity": "not_independently_assessed"})
    fit_block = {"score": score, "notes": fit_notes, "method": "canonical_jobpipe_scorer",
                 "band": fit_band}
    dimensions = {
        "occupational_relevance": relevance["status"],
        "applicant_eligibility": hard["status"],
        "competitive_fit": {"score": score, "band": fit_band, "method": "canonical_jobpipe_scorer"},
        "posting_availability": availability_status,
        "application_destination_readiness": destinations["status"],
        "evidence_completeness": completeness["status"],
        "duplicate_status": item_duplicate_status,
    }
    return {
        "classification": classification,
        "availability_observation": temporal["availability"],
        "availability_verified": availability_verified,
        "availability_status": availability_status,
        "availability_reason": availability_reason,
        "posting_availability": availability_status,
        "applicant_eligibility_status": legacy_eligibility_status,
        "hard_eligibility_status": hard["status"],
        "applicant_eligibility": {**hard, "canonical_status": canonical_eligibility.get("status"),
                                  "canonical_concerns": canonical_eligibility.get("concerns", []),
                                  "canonical_checks": canonical_eligibility.get("checks", {})},
        "eligibility": hard,
        "canonical_eligibility_assessment": canonical_eligibility,
        "occupational_relevance": relevance["status"],
        "occupational_relevance_evidence": relevance["evidence"],
        "occupational_relevance_detail": relevance,
        "competitive_fit": competitive,
        "fit_score": score,
        "fit": fit_block,
        "fit_band": fit_band,
        "geographic_eligibility": geographic_legacy,
        "geographic_evidence": hard["geography"].get("evidence", []),
        "geography_observations": (observation or {}).get("geography"),
        "application_destination_status": ("observed_unverified" if destinations["routes"] else
                                           "invalid_or_requires_review"),
        "application_destination_readiness": destinations["status"],
        "destination_readiness": destinations,
        "destination_candidates": destination_candidates,
        "application_destinations": destinations["routes"],
        "destination_reviews": destination_reviews,
        "evidence_completeness": completeness["status"],
        "evidence_completeness_detail": completeness,
        "duplicate_status": item_duplicate_status,
        "duplicate_candidates": duplicate_candidates,
        "duplicate_assessment": {"status": item_duplicate_status, "candidates": duplicate_candidates},
        "dimensions": dimensions,
        "promising": classification in {"promising_requires_verification", "requires_eligibility_review",
                                        "requires_destination_review", "verified_actionable_opportunity"},
        "recommended_next_action": next_action,
        "next_action": next_action,
        "reasons": list(dict.fromkeys(reasons)),
        "temporal_evidence": (observation or {}).get("temporal"),
        "work_authorization_requirements": work_auth_requirements,
        "work_authorization_review_status": work_auth_review,
        "timezone_restrictions": (observation or {}).get("geography", {}).get("timezone_restrictions", []),
        "expired_dates": temporal["passed"],
        "future_dates": temporal["future"],
        "rolling_application": temporal["rolling"],
        "verification_status": verification_status,
        "verification_sources": verification_sources,
        "verification_attempted_at": row.get("attempted_at") or row.get("ats_verified_at"),
        "verification_reason": row.get("independent_reason") or row.get("ats_error_code"),
        "verification_fresh": verification_fresh,
    }


def _next_action(classification: str, availability: str, destination_verified: bool,
                 duplicate: bool, relevance: str, hard_status: str) -> str:
    """Choose a concise deterministic operator/agent next action."""
    if classification in {"explicitly_expired", "explicitly_closed"}:
        return "archive_expired_or_closed"
    if classification == "occupationally_irrelevant":
        return "exclude_irrelevant_occupation"
    if classification == "explicitly_ineligible":
        return "review_hard_eligibility_restriction"
    if classification == "insufficient_evidence":
        return "inspect_missing_or_conflicting_evidence"
    if classification == "potential_duplicate":
        return "review_possible_duplicate"
    if classification == "requires_eligibility_review":
        return "review_hard_eligibility_evidence"
    if classification == "requires_destination_review":
        return "review_application_destination"
    if classification == "verified_actionable_opportunity":
        return "prepare_application"
    if availability == "inaccessible":
        return "retry_verification_later"
    if availability in {"accessible_unverified", "unknown"}:
        return "verify_posting_availability"
    if hard_status != "eligible":
        return "resolve_eligibility_evidence"
    if not destination_verified:
        return "review_application_destination"
    return "review_opportunity"


def _item_sort_key(item: dict[str, Any], sort_by: str) -> tuple[Any, ...]:
    """Return a deterministic ordering key without a merged numeric score."""
    relevance_rank = {"relevant": 0, "related": 1, "unknown": 2, "irrelevant": 3}.get(item["occupational_relevance"], 4)
    eligibility_rank = {"eligible": 0, "unknown": 1, "conflicting": 2, "ineligible": 3}.get(item["hard_eligibility_status"], 4)
    availability_rank = {"confirmed_current": 0, "accessible_unverified": 1, "unknown": 2,
                         "inaccessible": 3, "conflicting_evidence": 4, "expired": 5, "closed_or_removed": 6}.get(item["availability_status"], 9)
    fit = item.get("fit_score")
    fit_sort = -(fit if isinstance(fit, int) else -1)
    identity = (item["discovery_id"] if item.get("discovery_id") is not None else 10**12, item["crawl_id"], item["record_id"])
    if sort_by == "record":
        return (item["crawl_id"], item["record_id"])
    if sort_by in {"fit", "fit_score"}:
        return (fit_sort, relevance_rank, availability_rank, identity)
    if sort_by == "relevance":
        return (relevance_rank, fit_sort, eligibility_rank, availability_rank, identity)
    if sort_by == "eligibility":
        return (eligibility_rank, relevance_rank, fit_sort, availability_rank, identity)
    if sort_by == "availability":
        return (availability_rank, relevance_rank, fit_sort, identity)
    if sort_by == "source":
        host = (urlsplit(item.get("posting_url") or "").hostname or "").casefold()
        return (host, relevance_rank, fit_sort, identity)
    if sort_by == "employer":
        return (str(item.get("employer") or "").casefold(), fit_sort, identity)
    if sort_by == "title":
        return (str(item.get("title") or "").casefold(), fit_sort, identity)
    if sort_by in {"readiness", "destination", "destination_status"}:
        readiness_rank = {"human_reviewed_route": 0, "observed_unverified": 1, "email_only_manual": 2,
                          "requires_destination_review": 3, "invalid_or_unknown": 4}.get(item["application_destination_readiness"], 9)
        return (readiness_rank, relevance_rank, fit_sort, identity)
    if sort_by in {"next_action", "action"}:
        return (str(item.get("recommended_next_action") or ""), relevance_rank, fit_sort, identity)
    if sort_by == "classification":
        return (str(item.get("classification") or ""), relevance_rank, fit_sort, identity)
    # Default rank: genuinely promising, relevant, unblocked, stronger fit first.
    promising_first = 0 if item.get("classification") in {
        "verified_actionable_opportunity", "requires_destination_review", "requires_eligibility_review",
        "promising_requires_verification"} else 1
    return (promising_first, relevance_rank, eligibility_rank, availability_rank, fit_sort, identity)


def review_queue(limit: int = 100, offset: int = 0, *, today: date | None = None,
                 min_fit: int | None = None, max_fit: int | None = None,
                 sort_by: str = "rank", relevance: str | None = None,
                 eligibility: str | None = None, availability: str | None = None,
                 source: str | None = None, readiness: str | None = None,
                 destination_status: str | None = None, classification: str | None = None,
                 include_irrelevant: bool = True, crawl_id: str | None = None,
                 record_id: str | None = None, exclude_irrelevant: bool = False) -> dict[str, Any]:
    """Return current employment opportunities with independent evidence dimensions.

    Args:
        limit: Maximum number of rows (1 to 500).
        offset: Number of rows to skip.
        today: Optional deterministic UTC date for temporal classification.
        min_fit: Optional inclusive canonical fit-score floor.
        max_fit: Optional inclusive canonical fit-score ceiling.
        sort_by: Deterministic ordering: rank, relevance, fit, eligibility,
            availability, source, readiness, employer, title, next_action,
            classification, or record.
        relevance: Optional ``relevant``/``related``/``irrelevant``/``unknown``/``all`` filter.
        eligibility: Optional ``eligible``/``ineligible``/``unknown``/``conflicting``
            or legacy ``needs_review`` eligibility filter.
        availability: Optional v0.6.4 availability status filter.
        source: Optional posting host/source-channel substring filter.
        readiness: Optional destination readiness status filter.
        destination_status: Optional legacy destination-status filter.
        classification: Optional resulting classification filter.
        include_irrelevant: Include occupationally irrelevant records (default true
            for compatibility; operators may exclude them explicitly).
        crawl_id: Optional producer crawl filter.
        record_id: Optional producer record filter.
    Returns:
        Bounded candidate page, filtered counts, dimensions, and source-host yield.
    Raises:
        ExternalAcquisitionError: If pagination/filter/sort bounds are invalid.
    """
    allowed_sorts = {"rank", "relevance", "fit", "fit_score", "eligibility", "availability", "source",
                     "employer", "title", "readiness", "destination", "destination_status",
                     "next_action", "action", "classification", "record"}
    allowed_relevance = {"relevant", "related", "irrelevant", "unknown", "all", None}
    allowed_eligibility = {"eligible", "ineligible", "unknown", "conflicting", "needs_review", "all", None}
    if not 1 <= limit <= 500 or offset < 0:
        raise ExternalAcquisitionError("invalid opportunity review bounds")
    if sort_by not in allowed_sorts:
        raise ExternalAcquisitionError("invalid opportunity sort order")
    if relevance not in allowed_relevance or eligibility not in allowed_eligibility:
        raise ExternalAcquisitionError("invalid opportunity filter")
    if exclude_irrelevant:
        include_irrelevant = False
    if min_fit is not None and not 0 <= min_fit <= 100:
        raise ExternalAcquisitionError("invalid opportunity fit bound")
    if max_fit is not None and not 0 <= max_fit <= 100:
        raise ExternalAcquisitionError("invalid opportunity fit bound")
    if min_fit is not None and max_fit is not None and min_fit > max_fit:
        raise ExternalAcquisitionError("invalid opportunity fit range")
    # 1. Read one consistent snapshot and load shared configuration only once.
    with closing(connect(mode="ro")) as conn:
        conn.execute("BEGIN")
        rows = _observation_and_records(conn)
        context = _load_evaluation_context(conn)
        context["skills"] = _applicant_skills(context["applicant"][1], conn)
        all_discovery_ids = sorted({int(row["discovery_id"]) for row in rows if row["discovery_id"] is not None})
        pairs_by_discovery, peer_ids = _duplicate_pairs(conn, all_discovery_ids)
        payloads = _load_payloads(conn, sorted(set(all_discovery_ids) | peer_ids))
        observation_provenance = _load_observations(conn, all_discovery_ids)
        peer_profiles = _peer_profiles(rows)
        crawl_ids = sorted({row["crawl_id"] for row in rows})
        destination_lookup = _destination_review_rows(conn, crawl_ids)
    # 2. Build one filterable record set. The read snapshot is closed before
    #    scoring deterministic text so no database lock is held.
    now = datetime.now(timezone.utc)
    current_day = today or now.date()
    selected_items: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    source_hosts: dict[str, dict[str, Any]] = {}
    for row in rows:
        if crawl_id is not None and row["crawl_id"] != crawl_id:
            continue
        if record_id is not None and row["id"] != record_id:
            continue
        record = json.loads(row["record_json"])
        observation = json.loads(row["intelligence_json"]) if row.get("intelligence_json") else None
        discovery_id = row.get("discovery_id")
        payload = payloads.get(discovery_id, {}) if discovery_id is not None else {}
        values = record.get("values") or {}
        record_source = record.get("source") or {}
        job = {
            "provider": payload.get("provider") or "external_structured",
            "external_id": payload.get("external_id") or values.get("external_id"),
            "title": values.get("title") or payload.get("title") or "",
            "company": values.get("employer") or payload.get("company") or "",
            "location": values.get("location") or payload.get("location") or "",
            "description": values.get("description") or payload.get("description") or "",
            "remote_type": values.get("remote_work") or payload.get("remote_type") or "",
            "employment_type": values.get("employment_type") or payload.get("employment_type") or "",
            "salary_text": values.get("compensation") or payload.get("salary_text") or "",
            "source_url": record_source.get("source_url") or payload.get("source_url"),
            "apply_url": values.get("application_url") or payload.get("application_url") or payload.get("apply_url"),
            "review_url": record_source.get("source_url"),
            "posted_at": values.get("posting_date") or payload.get("posted_at"),
            "expires_at": values.get("expiration_date") or payload.get("expires_at"),
            "availability": values.get("availability"),
            "remote": payload.get("remote"),
            "primary_role_family": payload.get("role_family"),
            "canonical_seniority": payload.get("seniority"),
            "secondary_role_families": payload.get("secondary_role_families") or [],
            "geographic_restrictions": values.get("geographic_restrictions"),
        }
        own_profile = _dedup.opportunity_profile({
            "company": job["company"], "title": job["title"], "location": job["location"],
            "source_url": job["source_url"], "apply_url": job["apply_url"],
            "sources": [f"neon:{row['crawl_id']}"],
        }, source_url=job["source_url"], apply_url=job["apply_url"])
        duplicate_lookup = _duplicate_details_from_pairs(
            pairs_by_discovery.get(discovery_id or -1, []), own_profile, peer_profiles, payloads)
        context["duplicate_lookup"] = {int(discovery_id): duplicate_lookup} if discovery_id is not None else {}
        reviews = []
        if observation:
            for index in range(len(observation.get("application_destinations", []))):
                review = destination_lookup.get((row["crawl_id"], row["id"], observation["id"], index))
                if review:
                    reviews.append({"candidate_index": index,
                                    "candidate_type": observation["application_destinations"][index]["type"],
                                    **review})
        evaluated = _evaluate_item(row, observation, record, job, context=context,
                                   destination_reviews=reviews, now=now, today=current_day)
        # 3. Preserve compatibility fields and add provenance/identity evidence.
        confirmed_identity_sources = []
        if discovery_id is not None:
            for peer in observation_provenance.get(discovery_id, []):
                if peer.get("source_type") == "external_structured" and not (
                        peer.get("source_id") == f"neon:{row['crawl_id']}" and peer.get("document_id") == row["id"]):
                    confirmed_identity_sources.append({key: peer.get(key) for key in
                        ("source_type", "source_id", "document_id", "source_url")})
        item = {
            "crawl_id": row["crawl_id"], "record_id": row["id"],
            "opportunity_id": f"{row['crawl_id']}:{row['id']}",
            "discovery_id": discovery_id,
            "employer": values.get("employer") or payload.get("company"),
            "title": values.get("title") or payload.get("title"),
            "posting_url": record_source.get("source_url"),
            "posting_location": values.get("location"),
            "source_channel": "neon_crawler_structured",
            "producer_record_id": record.get("id"),
            "source_document_id": record_source.get("document_id"),
            "acquisition_id": record_source.get("acquisition_id"),
            "source_urls": sorted({url for url in (record_source.get("source_url"), job.get("apply_url"),
                                                     payload.get("source_url"), payload.get("apply_url")) if url}),
            "observation_id": observation.get("id") if observation else None,
            "observed_at": observation.get("observed_at") if observation else None,
            "fit_score": evaluated.get("fit_score"), "fit": evaluated.get("fit"),
            "fit_band": evaluated.get("fit_band"),
            "applicant_eligibility_status": evaluated.get("applicant_eligibility_status"),
            "hard_eligibility_status": evaluated.get("hard_eligibility_status"),
            "work_authorization_review_status": evaluated.get("work_authorization_review_status"),
            "verification_status": evaluated.get("verification_status"),
            "verification_sources": evaluated.get("verification_sources"),
            "verification_attempted_at": evaluated.get("verification_attempted_at"),
            "verification_reason": evaluated.get("verification_reason"),
            "verification_fresh": evaluated.get("verification_fresh"),
            "duplicate_candidates": evaluated.get("duplicate_candidates", []),
            "duplicate_status": evaluated.get("duplicate_status"),
            "identity_status": "confirmed_exact_identity" if confirmed_identity_sources else "independent_discovery",
            "confirmed_identity_sources": confirmed_identity_sources,
            **{k: v for k, v in evaluated.items() if k not in {
                "duplicate_candidates", "duplicate_status", "fit", "fit_score", "fit_band",
                "applicant_eligibility_status", "hard_eligibility_status", "verification_status",
                "verification_sources", "verification_attempted_at", "verification_reason",
                "verification_fresh", "work_authorization_review_status"}},
        }
        # Provenance of all structured records represented by this discovery.
        item["provenance"] = {
            "producer_record_ids": sorted({profile["record_id"] for profile in peer_profiles.get(discovery_id, [])}) if discovery_id is not None else [row["id"]],
            "source_document_ids": sorted({profile.get("document_id") for profile in peer_profiles.get(discovery_id, []) if profile.get("document_id")}) if discovery_id is not None else [record_source.get("document_id")],
            "source_urls": item["source_urls"],
            "source_ids": sorted({obs.get("source_id") for obs in observation_provenance.get(discovery_id, []) if obs.get("source_id")}) if discovery_id is not None else [f"neon:{row['crawl_id']}"],
        }
        # 4. Apply filters only after independent dimensions are computed.
        if relevance not in {None, "all"} and item["occupational_relevance"] != relevance:
            continue
        if eligibility not in {None, "all"}:
            wanted = {"needs_review": "unknown"}.get(eligibility, eligibility)
            if item["hard_eligibility_status"] != wanted and not (
                    eligibility == "needs_review" and item["applicant_eligibility_status"] == "needs_review"):
                continue
        if availability not in {None, "all"} and item["availability_status"] != availability:
            continue
        if classification not in {None, "all"} and item["classification"] != classification:
            continue
        if readiness not in {None, "all"} and item["application_destination_readiness"] != readiness:
            continue
        if destination_status not in {None, "all"} and item["application_destination_status"] != destination_status:
            continue
        if source:
            host = (urlsplit(item.get("posting_url") or "").hostname or "").casefold()
            haystack = " ".join([host, item.get("source_channel") or "",
                                 *item.get("provenance", {}).get("source_ids", [])]).casefold()
            if source.casefold() not in haystack:
                continue
        if min_fit is not None and (not isinstance(item.get("fit_score"), int) or item["fit_score"] < min_fit):
            continue
        if max_fit is not None and (not isinstance(item.get("fit_score"), int) or item["fit_score"] > max_fit):
            continue
        if not include_irrelevant and item["occupational_relevance"] == "irrelevant":
            continue
        selected_items.append(item)
        counts[item["classification"]] = counts.get(item["classification"], 0) + 1
        host = (urlsplit(item.get("posting_url") or "").hostname or "unknown").casefold()
        summary = source_hosts.setdefault(host, {"records": 0, "classifications": {}, "observed_destination_candidates": 0})
        summary["records"] += 1
        summary["observed_destination_candidates"] += len(item.get("destination_candidates", []))
        summary["classifications"][item["classification"]] = summary["classifications"].get(item["classification"], 0) + 1
    # 5. Deterministic ordering and bounded page; total is the filtered count.
    selected_items.sort(key=lambda item: _item_sort_key(item, sort_by))
    total = len(selected_items)
    return {"items": selected_items[offset:offset + limit], "counts": counts, "total": total,
            "limit": limit, "offset": offset, "next_offset": offset + limit if offset + limit < total else None,
            "sort_by": sort_by,
            "verified_actionable": counts.get("verified_actionable_opportunity", 0),
            "source_host_yield": dict(sorted(source_hosts.items()))}


def _load_payloads(conn: Any, ids: list[int]) -> dict[int, dict[str, Any]]:
    """Load only the requested discovery payloads using bounded SQL chunks."""
    result: dict[int, dict[str, Any]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT discovery_id,payload FROM discovery_public WHERE discovery_id IN ({placeholders})", chunk):
            result[int(row["discovery_id"])] = json.loads(row["payload"])
    return result


def _duplicate_pairs(conn: Any, ids: list[int]) -> tuple[dict[int, list[dict[str, Any]]], set[int]]:
    """Return reviewable duplicate pairs touching the selected discoveries."""
    if not ids:
        return {}, set()
    watched = set(ids)
    by_id: dict[int, list[dict[str, Any]]] = {did: [] for did in ids}
    peer_ids: set[int] = set()
    for row in conn.execute("SELECT left_id,right_id,evidence FROM discovery_duplicates WHERE private=0 ORDER BY left_id,right_id"):
        left, right = int(row["left_id"]), int(row["right_id"])
        if left not in watched and right not in watched:
            continue
        evidence = row["evidence"]
        if left in watched:
            by_id.setdefault(left, []).append({"other_id": right, "evidence": evidence})
            peer_ids.add(right)
        if right in watched:
            by_id.setdefault(right, []).append({"other_id": left, "evidence": evidence})
            peer_ids.add(left)
    return by_id, peer_ids


def _duplicate_details_from_pairs(pairs: list[dict[str, Any]], own_profile: dict[str, Any],
                                  peer_profiles: dict[int, list[dict[str, Any]]],
                                  payloads: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich duplicate pairs with matched field evidence and peer provenance."""
    details: list[dict[str, Any]] = []
    for pair in sorted(pairs, key=lambda item: item["other_id"]):
        other = int(pair["other_id"])
        peer_list = peer_profiles.get(other) or []
        peer_payload = payloads.get(other) or {}
        peer_profile = peer_list[0] if peer_list else _dedup.opportunity_profile(peer_payload)
        evidence = _dedup.match_opportunity_profiles(own_profile, peer_profile) if peer_profile else None
        details.append({"discovery_id": other, "evidence": pair["evidence"], "match": evidence,
                        "peer": {"employer": peer_profile.get("employer"),
                                 "title": peer_profile.get("title"),
                                 "location": peer_profile.get("location"),
                                 "source_url": peer_profile.get("source_url"),
                                 "record_ids": sorted({item.get("record_id") for item in peer_list if item.get("record_id")}),
                                 "source_ids": sorted(set(peer_profile.get("source_ids") or []))}})
    return details


def _load_observations(conn: Any, ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """Load bounded public observation provenance for the requested discoveries."""
    result: dict[int, list[dict[str, Any]]] = {did: [] for did in ids}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        placeholders = ",".join("?" for _ in chunk)
        for row in conn.execute(f"""SELECT discovery_id,source_type,source_id,document_id,source_url,observed_at
            FROM job_observations WHERE private=0 AND discovery_id IN ({placeholders})
            ORDER BY discovery_id,id""", chunk):
            result[int(row["discovery_id"])].append(dict(row))
    return result


def prepare_independent(crawl_id: str, record_id: str) -> dict[str, Any]:
    """Explicitly add one reviewed independent discovery to canonical preparation.

    This operation creates or reuses a canonical saved job and its tracker row
    only after an explicit CLI/MCP request. Import and verification never call
    it. An unresolved route is retained as unknown and does not use the posting
    review URL as an application destination.

    Args:
        crawl_id: Producer crawl identity.
        record_id: Immutable structured employment record identity.
    Returns:
        Canonical job ID, destination review state, and next local preparation step.
    Raises:
        ExternalAcquisitionError: If the structured employment record is missing
            or it is explicitly expired, closed, or geographically ineligible.
    """
    from jobpipe.discovery.index import add_observation, insert_job

    # 1. Resolve the producer record and latest intelligence; missing information stays unknown.
    with closing(connect(mode="ro")) as conn:
        row = conn.execute("""SELECT s.record_json,i.record_json FROM structured_records s
            LEFT JOIN intelligence_observations i ON i.crawl_id=s.crawl_id AND i.record_id=s.id
             AND i.id=(SELECT max(i2.id) FROM intelligence_observations i2
                WHERE i2.crawl_id=s.crawl_id AND i2.record_id=s.id)
            WHERE s.crawl_id=? AND s.id=? AND json_extract(s.record_json,'$.extractor.schema')='employment'""",
            (crawl_id, record_id)).fetchone()
    if row is None:
        raise ExternalAcquisitionError("structured employment record not found")
    record = json.loads(row[0])
    if record.get("validation") != "valid" or record.get("assessment") != "individual":
        raise ExternalAcquisitionError("only validated individual employment postings can enter preparation")
    observation = json.loads(row[1]) if row[1] else None
    # Evaluate with the same independent dimensions as the operator queue so
    # preparation never relies on hardcoded applicant geography or preferences.
    current = review_queue(limit=5, crawl_id=crawl_id, record_id=record_id, sort_by="record")
    if not current["items"]:
        raise ExternalAcquisitionError("structured employment record not found")
    current_item = current["items"][0]
    if current_item["classification"] in {
        "explicitly_expired", "explicitly_closed", "explicitly_ineligible",
        "occupationally_irrelevant", "insufficient_evidence"}:
        raise ExternalAcquisitionError("explicit or insufficient evidence blocks independent preparation")
    state = {"classification": current_item["classification"],
             "geographic_eligibility": current_item.get("geographic_eligibility", "eligibility_uncertain")}

    # 2. Require an existing applicant profile and use the established eligibility service where indexed.
    eligibility = None
    with closing(connect(mode="ro")) as conn:
        discovery = conn.execute("SELECT discovery_id FROM structured_records WHERE crawl_id=? AND id=?", (crawl_id, record_id)).fetchone()
    if discovery is None or discovery[0] is None:
        raise ExternalAcquisitionError("integrate structured employment before preparation")
    from jobpipe.discovery.structured_employment import assess
    eligibility = assess(discovery[0])["eligibility"]
    if eligibility.get("status") == "ineligible":
        raise ExternalAcquisitionError("existing applicant assessment reports an explicit hard restriction")

    # 3. Use only an explicitly reviewed URL route; email and unresolved candidates remain review states.
    route_url = None
    if observation:
        with closing(connect(mode="ro")) as conn:
            for index, candidate in enumerate(observation["application_destinations"]):
                if candidate["type"] not in {"direct_application_url", "application_form", "external_recruitment_portal"} or not candidate.get("url"):
                    continue
                review = conn.execute("""SELECT status FROM intelligence_destination_reviews
                    WHERE crawl_id=? AND record_id=? AND observation_id=? AND candidate_index=?
                    ORDER BY id DESC LIMIT 1""", (crawl_id, record_id, observation["id"], index)).fetchone()
                if review and review[0] == "verified_application_route":
                    route_url = candidate["url"]
                    break

    # 4. Persist canonical preparation entry and an explicit destination-unknown observation atomically.
    facts = record["values"]
    data = {"provider": "manual", "external_id": f"neon:{crawl_id}:{record_id}",
            "source_id": f"neon:{crawl_id}", "source_url": record["source"]["source_url"],
            "title": facts.get("title") or "", "company": facts.get("employer") or "",
            "location": facts.get("location") or "", "remote_type": facts.get("remote_work") or "",
            "employment_type": facts.get("employment_type") or "", "salary_text": facts.get("compensation") or "",
            "description": facts.get("description") or "", "apply_url": route_url or "",
            "status": "saved", "application_url_unknown": route_url is None}
    with closing(connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        job_id = insert_job(data, connection=conn)
        projection_facts = {"provider": "manual", "title": data["title"], "company": data["company"],
            "location": data["location"], "description": data["description"],
            "source_url": data["source_url"], "apply_url": route_url,
            "application_url_unknown": route_url is None, "review_url": data["source_url"],
            "application_destination_status": "human_reviewed_route" if route_url else "requires_destination_review",
            "intelligence_record_id": record_id, "intelligence_observation_id": observation["id"] if observation else None}
        add_observation(conn, projection_facts, source_type="external_structured",
                        source_id=f"neon-intelligence:{crawl_id}", document_id=record_id)
        conn.commit()
    return {"crawl_id": crawl_id, "record_id": record_id, "job_id": job_id,
            "application_destination_status": "human_reviewed_route" if route_url else "requires_destination_review",
            "application_url": route_url, "eligibility": eligibility,
            "availability_verification_required": state["classification"] != "verified_actionable_opportunity",
            "next_action": f"jobpipe package {job_id}", "submission_performed": False}


def opportunity_detail(crawl_id: str, record_id: str) -> dict[str, Any]:
    """Return one opportunity's full dimension, evidence, history and preparation detail.

    Args:
        crawl_id: Producer crawl identity.
        record_id: Immutable structured employment record identity.
    Returns:
        The current queue item, raw structured field evidence (untrusted),
        intelligence observation history, verification history, destination
        reviews, duplicate evidence, and any existing canonical package status.
    Raises:
        ExternalAcquisitionError: If the record is missing.
    """
    queue = review_queue(limit=5, offset=0, crawl_id=crawl_id, record_id=record_id, sort_by="record")
    if not queue["items"]:
        raise ExternalAcquisitionError("structured employment record not found")
    item = queue["items"][0]
    with closing(connect(mode="ro")) as conn:
        record_row = conn.execute("SELECT record_json FROM structured_records WHERE crawl_id=? AND id=?", (crawl_id, record_id)).fetchone()
        record = json.loads(record_row[0])
        observation_rows = [dict(row) for row in conn.execute("""SELECT * FROM intelligence_observations
            WHERE crawl_id=? AND record_id=? ORDER BY observed_at,id""", (crawl_id, record_id))]
        destination_reviews = [dict(row) for row in conn.execute("""SELECT * FROM intelligence_destination_reviews
            WHERE crawl_id=? AND record_id=? ORDER BY id DESC LIMIT 100""", (crawl_id, record_id))]
        job = conn.execute("SELECT id FROM jobs WHERE provider='manual' AND external_id=?",
                           (f"neon:{crawl_id}:{record_id}",)).fetchone()
    for row in observation_rows:
        row["observation"] = json.loads(row.pop("record_json"))
    verification = verification_events.history(crawl_id, record_id, limit=20)["attempts"]
    package = None
    if job:
        package = _package_summary(int(job[0]))
    return {**item, "structured_record": record,
            "intelligence_history": observation_rows,
            "intelligence_observation": observation_rows[-1]["observation"] if observation_rows else None,
            "independent_verification_history": verification,
            "destination_review_history": destination_reviews,
            "prepared_job_id": int(job[0]) if job else None,
            "package": package}


def _package_summary(job_id: int) -> dict[str, Any]:
    """Summarize existing deterministic local package artifacts and readiness."""
    from jobpipe.assessment.context import require_job
    from jobpipe.preparation.package import application_package_paths, existing_package
    from jobpipe.preparation.readiness import get_application_readiness, package_record
    job = require_job(job_id)
    paths = application_package_paths(job)
    files = []
    try:
        complete = existing_package(job)
    except (ValueError, OSError) as exc:
        complete = None
        files_error = str(exc)
    else:
        files_error = None
    for path in (paths.job_md, paths.fit_md, paths.resume_tailored_md, paths.cover_note_md, paths.apply_md):
        if path.is_file() and not path.is_symlink():
            files.append({"name": path.name, "path": str(path), "bytes": path.stat().st_size})
    try:
        readiness = get_application_readiness(job_id)
    except Exception as exc:
        readiness = {"job_id": job_id, "submission_readiness": "blocked", "next_action": "inspect_readiness",
                     "error": type(exc).__name__}
    provenance = package_record(job_id)
    return {"job_id": job_id, "status": job.get("status"), "package_directory": str(paths.directory),
            "complete": complete is not None, "files": files, "file_error": files_error,
            "mode": provenance["mode"] if provenance else None,
            "profile_revision": provenance["profile_revision"] if provenance else None,
            "readiness": readiness, "submission_readiness": readiness.get("submission_readiness", "blocked"),
            "grounding": {"basis": "deterministic_local_profile_and_posting_only",
                          "package_provenance_present": provenance is not None,
                          "submission_performed": False}}


def prepare_opportunity(crawl_id: str, record_id: str, *, build_package: bool = True) -> dict[str, Any]:
    """Prepare one reviewed opportunity through the deterministic local workflow.

    The operation refuses hard-ineligible, expired, closed, invalid, and
    occupationally irrelevant records. It reuses the existing canonical save and
    bundle builder; unresolved eligibility, routes, and questions remain
    explicit draft blockers and are never invented or submitted.
    """
    from jobpipe.core.errors import ServiceError
    queue = review_queue(limit=5, crawl_id=crawl_id, record_id=record_id, sort_by="record")
    if not queue["items"]:
        raise ExternalAcquisitionError("structured employment record not found")
    item = queue["items"][0]
    blocked = {
        "explicitly_expired": "explicitly expired or closed evidence blocks preparation",
        "explicitly_closed": "explicitly expired or closed evidence blocks preparation",
        "explicitly_ineligible": "explicit hard eligibility restriction blocks preparation",
        "occupationally_irrelevant": "occupational relevance gate blocks preparation",
        "insufficient_evidence": "valid individual employment evidence is required before preparation",
    }
    if item["classification"] in blocked:
        raise ServiceError("eligibility_unresolved", blocked[item["classification"]])
    if item["occupational_relevance"] not in {"relevant", "related"}:
        raise ServiceError("eligibility_unresolved", "occupational relevance is not established for preparation")
    prepared = prepare_independent(crawl_id, record_id)
    result = {**prepared, "classification": item["classification"],
              "occupational_relevance": item["occupational_relevance"],
              "hard_eligibility_status": item["hard_eligibility_status"],
              "application_destination_readiness": item["application_destination_readiness"],
              "deterministic_packaging": True, "submission_performed": False}
    if build_package:
        import jobpipe.use_cases.services as services
        try:
            package = services.prepare_application(prepared["job_id"], mode="draft_preparation", require_eligible=False)
        except ServiceError:
            raise
        except (ValueError, OSError) as exc:
            raise ServiceError("application_preparation_failure", str(exc)) from exc
        summary = _package_summary(prepared["job_id"])
        result.update({"package": package, "files": summary["files"],
                       "package_directory": package["package_directory"],
                       "submission_readiness": package["readiness"]["submission_readiness"],
                       "readiness": package["readiness"],
                       "unknown_questions": package["readiness"].get("blocking_facts", []),
                       "deterministic_packaging": True,
                       "submission_ready": package["readiness"]["submission_readiness"] == "ready_for_human_review"})
        result["next_action"] = ("review_generated_materials" if pkg_ready(package) else
                                 "resolve_package_blockers_before_submission")
    else:
        result["package"] = None
        result["submission_readiness"] = "not_prepared"
        result["next_action"] = f"jobpipe package {prepared['job_id']}"
    return result


def pkg_ready(package: dict[str, Any]) -> bool:
    """Return whether a package readiness report is ready for human review."""
    return package.get("readiness", {}).get("submission_readiness") == "ready_for_human_review"


def prepare_batch(targets: list[dict[str, str]] | None = None, *, request_id: str | None = None,
                  dry_run: bool = False, build_package: bool = True,
                  max_targets: int = 20) -> dict[str, Any]:
    """Prepare a bounded batch of explicitly approved opportunities.

    Args:
        targets: Explicit list of ``{"crawl_id": ..., "record_id": ...}`` items.
            No implicit bulk selection is performed.
        request_id: Optional idempotency key for exact replay receipts.
        dry_run: Preview without canonical jobs, packages, or receipt writes.
        build_package: Build/reuse existing deterministic local bundles.
        max_targets: Maximum explicit targets (1–20).
    Returns:
        Per-target prepared/blocked outcomes and aggregate counts.
    """
    from jobpipe.discovery.opportunity_actions import run_idempotent

    if not 1 <= max_targets <= 20:
        raise ExternalAcquisitionError("invalid preparation batch bound")
    if not targets:
        raise ExternalAcquisitionError("explicit approved opportunity targets are required")
    if len(targets) > max_targets:
        raise ExternalAcquisitionError("approved preparation batch exceeds target limit")
    normalized: list[tuple[str, str]] = []
    for target in targets:
        if not isinstance(target, dict) or not target.get("crawl_id") or not target.get("record_id"):
            raise ExternalAcquisitionError("each preparation target requires crawl_id and record_id")
        normalized.append((str(target["crawl_id"]), str(target["record_id"])))
    if len(set(normalized)) != len(normalized):
        raise ExternalAcquisitionError("preparation targets must be unique")
    arguments = {"targets": normalized, "dry_run": dry_run, "build_package": build_package, "max_targets": max_targets}

    def execute() -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for crawl, record in normalized:
            try:
                if dry_run:
                    queue = review_queue(limit=5, crawl_id=crawl, record_id=record, sort_by="record")
                    if not queue["items"]:
                        results.append({"crawl_id": crawl, "record_id": record, "status": "error",
                                        "reason": "structured employment record not found"})
                        continue
                    item = queue["items"][0]
                    allowed = (item["occupational_relevance"] in {"relevant", "related"} and
                               item["classification"] not in {"explicitly_expired", "explicitly_closed",
                                                               "explicitly_ineligible", "occupationally_irrelevant",
                                                               "insufficient_evidence"})
                    results.append({"crawl_id": crawl, "record_id": record,
                                    "status": "would_prepare" if allowed else "blocked",
                                    "classification": item["classification"],
                                    "occupational_relevance": item["occupational_relevance"],
                                    "hard_eligibility_status": item["hard_eligibility_status"],
                                    "application_destination_readiness": item["application_destination_readiness"],
                                    "next_action": item["recommended_next_action"]})
                    continue
                prepared = prepare_opportunity(crawl, record, build_package=build_package)
                results.append({"crawl_id": crawl, "record_id": record, "status": "prepared",
                                "job_id": prepared["job_id"], "package": prepared.get("package"),
                                "package_directory": prepared.get("package_directory"),
                                "submission_readiness": prepared.get("submission_readiness"),
                                "deterministic_packaging": True,
                                "submission_performed": False,
                                "next_action": prepared.get("next_action")})
            except ExternalAcquisitionError as exc:
                results.append({"crawl_id": crawl, "record_id": record, "status": "error", "reason": str(exc)})
            except Exception as exc:
                from jobpipe.core.errors import ServiceError
                code = exc.code if isinstance(exc, ServiceError) else type(exc).__name__
                results.append({"crawl_id": crawl, "record_id": record, "status": "blocked",
                                "reason": str(exc)[:300] if isinstance(exc, ServiceError) else "preparation failed safely",
                                "code": code})
        counts: dict[str, int] = {}
        for result in results:
            counts[result["status"]] = counts.get(result["status"], 0) + 1
        return {"mode": "dry_run" if dry_run else "live", "results": results, "counts": counts,
                "total": len(results), "build_package": build_package,
                "submission_performed": False, "explicit_targets_only": True}

    if request_id is None:
        from jobpipe.discovery.opportunity_actions import action_lock
        with action_lock():
            result = execute()
        result.setdefault("idempotent_replay", False)
        return result
    return run_idempotent("prepare_batch", request_id, arguments, execute)


def list_packages(limit: int = 20, offset: int = 0, discovery_id: int | None = None) -> dict[str, Any]:
    """List existing local application packages linked to imported opportunities."""
    if not 1 <= limit <= 100 or offset < 0:
        raise ExternalAcquisitionError("invalid package listing bounds")
    with closing(connect(mode="ro")) as conn:
        rows = conn.execute("""SELECT s.crawl_id,s.id AS record_id,s.discovery_id,s.record_json,j.id AS job_id,
                j.title,j.company,j.status,a.status AS application_status
            FROM structured_records s
            JOIN jobs j ON j.provider='manual' AND j.external_id='neon:' || s.crawl_id || ':' || s.id
            LEFT JOIN applications a ON a.job_id=j.id
            LEFT JOIN discovered_jobs d ON d.id=s.discovery_id
            WHERE json_extract(s.record_json,'$.extractor.schema')='employment'
              AND (? IS NULL OR s.discovery_id=?)
            ORDER BY j.id DESC""", (discovery_id, discovery_id)).fetchall()
    items = []
    for row in rows[offset:offset + limit]:
        summary = _package_summary(int(row["job_id"]))
        record = json.loads(row["record_json"])
        items.append({"crawl_id": row["crawl_id"], "record_id": row["record_id"],
                      "discovery_id": row["discovery_id"], "job_id": int(row["job_id"]),
                      "employer": (record.get("values") or {}).get("employer") or row["company"],
                      "title": (record.get("values") or {}).get("title") or row["title"],
                      "application_status": row["application_status"],
                      **summary})
    return {"items": items, "total": len(rows), "limit": limit, "offset": offset,
            "next_offset": offset + limit if offset + limit < len(rows) else None}
