"""Explainable review projections for imported independent employment records."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
import re
from typing import Any
from urllib.parse import urlsplit

from jobpipe.core.persistence.database import connect
from jobpipe.discovery.external_contracts import ExternalAcquisitionError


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
    """Classify explicit evidence for a US applicant residing in West Virginia.

    United States wide language remains uncertain because it does not explicitly
    establish state coverage. Worldwide remote or a direct WV match is positive
    geographic evidence, while missing or contradictory evidence stays review.
    """
    positive = []
    negative = []
    workplace = str(geography.get("workplace_location") or "").casefold()
    if "west virginia" in workplace or re.search(r"\bwv\b", workplace):
        positive.append("West Virginia workplace is explicitly stated")
    for item in geography.get("excluded_locations", []):
        text = " ".join(str(item.get(key, "")) for key in ("value", "original")).casefold()
        if "west virginia" in text or re.search(r"\bwv\b", text):
            negative.append("West Virginia is explicitly excluded")
    for item in geography.get("permitted_locations", []):
        text = " ".join(str(item.get(key, "")) for key in ("value", "original")).casefold()
        if "west virginia" in text or re.search(r"\bwv\b", text):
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
    if any("explicitly permitted" in item or "West Virginia workplace" in item for item in positive):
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


def review_queue(limit: int = 100, offset: int = 0, *, today: date | None = None) -> dict[str, Any]:
    """Return current employment observations with exact unresolved reasons.

    The query uses only the latest observation per structured record, ordered by
    producer identity. It intentionally keeps unknown and low-fit records visible.
    No canonical job, application, or packet is created.

    Args:
        limit: Maximum number of rows (1 to 500).
        offset: Number of rows to skip.
        today: Optional deterministic UTC date for temporal classification.
    Returns:
        Bounded candidate page and classification counts.
    Raises:
        ExternalAcquisitionError: If pagination bounds are invalid.
    """
    # 1. Read every employment row, using an outer join so missing intelligence stays visible.
    if not 1 <= limit <= 500 or offset < 0:
        raise ExternalAcquisitionError("invalid opportunity review bounds")
    with closing(connect(mode="ro")) as conn:
        rows = conn.execute("""SELECT s.crawl_id,s.id,s.record_json,s.discovery_id,i.record_json AS intelligence_json,
              v.status AS verification_status,v.verified_at,v.attempted_at,v.evidence_json AS independent_evidence,
              v.reason AS independent_reason,v.response_status,v.bytes_read,
              a.status AS ats_verification_status,a.verified_at AS ats_verified_at,
              a.stale_after AS ats_stale_after,a.authoritative_source_json AS ats_source,
              a.evidence_json AS ats_evidence,a.error_code AS ats_error_code
            FROM structured_records s LEFT JOIN intelligence_observations i
              ON i.crawl_id=s.crawl_id AND i.record_id=s.id
              AND i.id=(SELECT i2.id FROM intelligence_observations i2
                WHERE i2.crawl_id=s.crawl_id AND i2.record_id=s.id
                ORDER BY i2.observed_at DESC,i2.id DESC LIMIT 1)
            LEFT JOIN independent_verification_attempts v ON v.crawl_id=s.crawl_id AND v.record_id=s.id
              AND v.id=(SELECT max(v2.id) FROM independent_verification_attempts v2
                WHERE v2.crawl_id=s.crawl_id AND v2.record_id=s.id)
            LEFT JOIN discovery_verification_attempts a ON a.discovery_id=s.discovery_id
              AND a.id=(SELECT max(a2.id) FROM discovery_verification_attempts a2 WHERE a2.discovery_id=s.discovery_id)
            WHERE json_extract(s.record_json,'$.extractor.schema')='employment'
            ORDER BY s.crawl_id,s.id LIMIT ? OFFSET ?""", (limit, offset)).fetchall()
        total = conn.execute("SELECT count(*) FROM structured_records WHERE json_extract(record_json,'$.extractor.schema')='employment'").fetchone()[0]
    # 2. Combine the latest intelligence with only the existing applicant assessment service.
    items = []
    counts: dict[str, int] = {}
    source_hosts: dict[str, dict[str, Any]] = {}
    for row in rows:
        record = json.loads(row["record_json"])
        observation = json.loads(row["intelligence_json"]) if row["intelligence_json"] else None
        assessment = (classify_observation(observation, today=today) if observation else {
            "classification": "insufficient_evidence", "availability_observation": "unknown",
            "availability_verified": False, "geographic_eligibility": "eligibility_uncertain",
            "geographic_evidence": ["No intelligence observation is available"],
            "application_destination_status": "requires_destination_review",
            "application_destinations": [], "destination_candidates": [], "temporal_evidence": None,
            "geography_observations": None, "work_authorization_requirements": [],
            "timezone_restrictions": [], "expired_dates": [], "future_dates": [],
            "rolling_application": False, "reasons": ["No intelligence observation is available"]})
        destinations = assessment["application_destinations"]
        destination_reviews = []
        if observation:
            with closing(connect(mode="ro")) as conn:
                for candidate_index, candidate in enumerate(observation["application_destinations"]):
                    latest = conn.execute("""SELECT status,evidence,reviewed_at FROM intelligence_destination_reviews
                        WHERE crawl_id=? AND record_id=? AND observation_id=? AND candidate_index=?
                        ORDER BY id DESC LIMIT 1""", (row["crawl_id"], row["id"], observation["id"], candidate_index)).fetchone()
                    destination_reviews.append({"candidate_index": candidate_index,
                        "candidate_type": candidate["type"],
                        "status": latest["status"] if latest else (
                            "syntactically_valid_unverified" if _destination_syntax(candidate) else "invalid_or_unknown"),
                        "reachability_status": ("human_reviewed_reachable" if latest and latest["status"] == "verified_application_route" and candidate.get("url")
                                                else latest["status"] if latest and latest["status"] in {"unavailable", "requires_authentication"}
                                                else "not_checked_by_recipient"),
                        "posting_specificity": ("human_reviewed_for_record" if latest and latest["status"] == "verified_application_route"
                                                else "not_independently_assessed"),
                        "evidence": latest["evidence"] if latest else None})
        fit = None
        eligibility = {}
        eligibility_status = "not_assessed"
        if row["discovery_id"] is not None:
            from jobpipe.discovery.structured_employment import assess
            fit = assess(row["discovery_id"])
            eligibility = fit.get("eligibility", {})
            eligibility_status = eligibility.get("status", "needs_review")
        work_authorization_requirements = assessment.get("work_authorization_requirements", [])
        now = datetime.now(timezone.utc)
        verified_at = datetime.fromisoformat(row["verified_at"]) if row["verified_at"] else None
        independent_fresh = bool(verified_at and timedelta(0) <= now - verified_at <= timedelta(days=1))
        ats_verified_at = datetime.fromisoformat(row["ats_verified_at"]) if row["ats_verified_at"] else None
        ats_stale_after = datetime.fromisoformat(row["ats_stale_after"]) if row["ats_stale_after"] else None
        ats_fresh = bool(row["ats_verification_status"] in {"verified_active", "verified_closed"} and
                         ats_verified_at and ats_stale_after and ats_verified_at <= now <= ats_stale_after)
        verification_sources = []
        if independent_fresh:
            verification_sources.append({"mechanism": "bounded_same_origin_http_get",
                "status": row["verification_status"], "verified_at": row["verified_at"],
                "reason": row["independent_reason"], "response_status": row["response_status"],
                "bytes_read": row["bytes_read"],
                "evidence": json.loads(row["independent_evidence"]) if row["independent_evidence"] else {}})
        if ats_fresh:
            verification_sources.append({"mechanism": "authoritative_ats",
                "status": row["ats_verification_status"], "verified_at": row["ats_verified_at"],
                "authoritative_source": json.loads(row["ats_source"]) if row["ats_source"] else None,
                "error_code": row["ats_error_code"],
                "evidence": json.loads(row["ats_evidence"]) if row["ats_evidence"] else {}})
        normalized_outcomes = {"confirmed_open" if item["status"] in {"confirmed_open", "verified_active"}
            else "confirmed_closed" if item["status"] in {"confirmed_closed", "verified_closed"}
            else item["status"] for item in verification_sources}
        verification_conflict = len(normalized_outcomes) > 1
        verification_status = ("conflicting_evidence" if verification_conflict else
            next(iter(normalized_outcomes), row["verification_status"] or row["ats_verification_status"] or "unverified"))
        verification_fresh = bool(verification_sources) and not verification_conflict
        availability_verified = verification_status == "confirmed_open" and verification_fresh
        destination_verified = any(item["status"] == "verified_application_route" and
                                   item["candidate_type"] in {"direct_application_url", "application_form", "external_recruitment_portal"}
                                   for item in destination_reviews)
        if observation and assessment["classification"] not in {"explicitly_expired", "explicitly_closed", "explicitly_ineligible", "insufficient_evidence"}:
            if (availability_verified and eligibility_status == "eligible" and not work_authorization_requirements and
                    assessment["geographic_eligibility"] == "eligible_geography_evidence" and destination_verified):
                assessment["classification"] = "verified_actionable_opportunity"
                assessment["reasons"] = ["Current open evidence, eligible applicant assessment, WV-compatible geography, and a human-reviewed application route are present"]
            elif verification_conflict:
                assessment["classification"] = "insufficient_evidence"
                assessment["reasons"] = ["Fresh independent and authoritative availability evidence conflicts"]
            elif verification_status == "confirmed_closed":
                assessment["classification"] = "explicitly_closed"
                assessment["reasons"] = ["Current verification evidence confirms the posting is closed"]
            elif verification_status == "removed_or_unavailable":
                assessment["classification"] = "insufficient_evidence"
                assessment["reasons"] = ["The posting URL is removed or unavailable; this does not establish that it was filled"]
            elif not availability_verified:
                assessment["classification"] = "promising_requires_verification"
                if "Independent current availability verification is missing or stale" not in assessment["reasons"]:
                    assessment["reasons"].append("Independent current availability verification is missing or stale")
            elif (eligibility_status != "eligible" or work_authorization_requirements or
                  assessment["geographic_eligibility"] == "eligibility_uncertain"):
                assessment["classification"] = "requires_eligibility_review"
                if eligibility_status != "eligible":
                    assessment["reasons"].append("Existing applicant eligibility assessment is not an established eligible result")
                if work_authorization_requirements:
                    assessment["reasons"].append("Producer work-authorization requirements require comparison with verified applicant facts")
            elif not destination_verified:
                assessment["classification"] = "requires_destination_review"
                if any(item["candidate_type"] == "application_email" and
                       item["status"] == "verified_application_route" for item in destination_reviews):
                    assessment["reasons"].append("Email route is reviewed but cannot populate application_url; manual preparation remains necessary")
        if fit is not None:
            if (eligibility.get("status") == "ineligible" and assessment["classification"] not in
                    {"explicitly_expired", "explicitly_closed"}):
                assessment["classification"] = "explicitly_ineligible"
                assessment["reasons"] = list(eligibility.get("reasons", [])) or [
                    "Existing applicant eligibility assessment reports an explicit restriction"]
        fit_score = fit.get("fit", {}).get("score") if fit else None
        if type(fit_score) is int:
            fit_band = ("strong_potential_fit" if fit_score >= 80 else
                        "reasonable_potential_fit" if fit_score >= 60 else
                        "stretch_opportunity" if fit_score >= 40 else "low_fit")
        else:
            fit_band = "not_assessed"
        duplicate_candidates = []
        confirmed_identity_sources = []
        if row["discovery_id"] is not None:
            with closing(connect(mode="ro")) as conn:
                peer_rows = conn.execute("""SELECT DISTINCT source_type,source_id,document_id
                    FROM job_observations WHERE discovery_id=? AND private=0
                    AND NOT (source_id=? AND document_id=?) ORDER BY source_type,source_id,document_id""",
                    (row["discovery_id"], f"neon:{row['crawl_id']}", row["id"])).fetchall()
                duplicate_rows = conn.execute("""SELECT CASE WHEN left_id=? THEN right_id ELSE left_id END AS other_id,
                    evidence FROM discovery_duplicates WHERE left_id=? OR right_id=? ORDER BY other_id""",
                    (row["discovery_id"], row["discovery_id"], row["discovery_id"])).fetchall()
            confirmed_identity_sources = [dict(peer) for peer in peer_rows]
            duplicate_candidates = [{"discovery_id": duplicate["other_id"], "evidence": duplicate["evidence"]}
                                    for duplicate in duplicate_rows]
            if duplicate_candidates and assessment["classification"] not in {
                "explicitly_expired", "explicitly_closed", "explicitly_ineligible", "insufficient_evidence"
            }:
                assessment["classification"] = "potential_duplicate"
                assessment["reasons"].append("Existing discovery identity service has an unresolved duplicate candidate")
        item = {"crawl_id": row["crawl_id"], "record_id": row["id"],
                "discovery_id": row["discovery_id"], "employer": record["values"].get("employer"),
                "title": record["values"].get("title"), "posting_url": record["source"]["source_url"],
                "source_channel": "neon_crawler_structured", "observation_id": observation["id"] if observation else None,
                "observed_at": observation["observed_at"] if observation else None, "fit": fit,
                "applicant_eligibility_status": eligibility_status,
                "work_authorization_review_status": ("requires_verified_profile_comparison"
                    if work_authorization_requirements else "no_explicit_requirement_observed"),
                "fit_band": fit_band,
                "verification_status": verification_status,
                "verification_sources": verification_sources,
                "verification_attempted_at": row["attempted_at"] or row["ats_verified_at"],
                "verification_reason": row["independent_reason"] or row["ats_error_code"],
                "verification_fresh": verification_fresh,
                "destination_reviews": destination_reviews, "duplicate_candidates": duplicate_candidates,
                "duplicate_status": "potential_duplicate" if duplicate_candidates else "no_candidate_recorded",
                "identity_status": "confirmed_exact_identity" if confirmed_identity_sources else "independent_discovery",
                "confirmed_identity_sources": confirmed_identity_sources,
                **assessment}
        if record.get("validation") != "valid" or record.get("assessment") != "individual":
            item["classification"] = "insufficient_evidence"
            item["reasons"] = ["Structured record is not a validated individual employment posting"]
        counts[item["classification"]] = counts.get(item["classification"], 0) + 1
        items.append(item)
        host = (urlsplit(item["posting_url"]).hostname or "unknown").casefold()
        summary = source_hosts.setdefault(host, {"records": 0, "classifications": {}, "observed_destination_candidates": 0})
        summary["records"] += 1
        summary["observed_destination_candidates"] += len(item.get("destination_candidates", []))
        host_counts = summary["classifications"]
        host_counts[item["classification"]] = host_counts.get(item["classification"], 0) + 1
    # 3. Counts summarize this page; total remains the complete matching employment row count.
    return {"items": items, "counts": counts, "total": total, "limit": limit, "offset": offset,
            "verified_actionable": counts.get("verified_actionable_opportunity", 0),
            "source_host_yield": dict(sorted(source_hosts.items()))}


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
    state = classify_observation(observation) if observation else {
        "classification": "insufficient_evidence", "geographic_eligibility": "eligibility_uncertain"}
    if state["classification"] in {"explicitly_expired", "explicitly_closed", "explicitly_ineligible"}:
        raise ExternalAcquisitionError("explicit evidence blocks independent preparation")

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

