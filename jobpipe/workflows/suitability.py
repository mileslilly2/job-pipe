"""Cheap, evidence-backed suitability checks for shortlist-first workflows."""
from __future__ import annotations

import re
from typing import Any

from jobpipe.assessment.facts import classify_role_family, classify_seniority
from jobpipe.assessment.eligibility import _countries
from jobpipe.assessment.classification import normalize_role_family
from jobpipe.assessment.experience import experience_dicts


ROLE_ALIASES = {
    "junior_software_engineer": "software_engineering",
    "software_engineer": "software_engineering",
    "frontend_engineer": "frontend",
    "data_engineer": "data_engineering",
    "technical_operations": "infrastructure",
    "ml_research": "ai_research",
    "security_only": "security",
    "it_support": "technical_support",
    "customer_support": "customer_support",
    "sales": "sales",
}
CLEAR_NON_DEVELOPMENT_TITLE = re.compile(
    r"\b(recruit(?:er|ing)|human resources|\bhr\b|sales representative|account executive|"
    r"marketing manager|payroll|talent acquisition)\b", re.I
)
SUPPORT_TITLE = re.compile(r"\b(support|help desk|helpdesk|service desk)\b", re.I)
QA_TITLE = re.compile(r"\b(qa|quality assurance|sdet|test automation)\b", re.I)
SENIOR_LEVELS = {"senior", "staff", "principal", "manager", "director", "executive"}
JUNIOR_LEVELS = {"junior", "entry", "apprenticeship", "internship"}
FRICTION_PATTERNS = {
    "schedule": re.compile(r"\b(overnight|night shift|midnight|graveyard|rotating shift|shift work)\b", re.I),
    "on_site": re.compile(r"\b(on.site|in.office|onsite|office based)\b", re.I),
    "travel": re.compile(r"\b(travel up to|travel required|frequent travel|\d+% travel)\b", re.I),
    "citizenship_or_clearance": re.compile(r"\b(citizenship required|citizens only|security clearance|clearance required)\b", re.I),
    "license": re.compile(r"\b(valid .*license|professional license|licensed .*required)\b", re.I),
    "authorization": re.compile(r"\b(no sponsorship|must be authorized|work authorization required|right to work)\b", re.I),
}


def _text(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(str(value.get(key) or "") for key in ("title", "location", "remote_type", "description"))
    return ""


def _family(job: dict[str, Any]) -> tuple[str, list[str], str | None]:
    title = str(job.get("title") or "")
    if CLEAR_NON_DEVELOPMENT_TITLE.search(title):
        return "other", [f"title identifies a non-development occupation: {title.strip()}"], "explicit_non_development_title"
    if SUPPORT_TITLE.search(title):
        return "technical_support", [f"title identifies a support occupation: {title.strip()}"], None
    if QA_TITLE.search(title):
        return "qa_automation", [f"title identifies a QA/testing occupation: {title.strip()}"], None
    if re.search(r"\bfull[\s-]?stack\s+(?:software\s+)?(?:developer|engineer)\b", title, re.I):
        return "full_stack", ["title identifies full-stack software development"], None
    if re.search(r"\bsalesforce\s+(?:software\s+)?(?:developer|engineer)\b", title, re.I):
        return "software_engineering", ["title identifies Salesforce software development"], None
    family, evidence, reason = classify_role_family(job)
    family = ROLE_ALIASES.get(family, normalize_role_family(family))
    # The existing classifier labels Python developer titles as automation. Keep
    # automation roles distinct unless the title explicitly describes software development.
    if family == "python_automation" and re.search(r"\b(python\s+)?(software\s+)?(developer|engineer)\b", title, re.I):
        family = "software_engineering"
    return family, list(evidence), reason


def _target_families(criteria: Any, profile: Any) -> set[str]:
    values = list(getattr(criteria, "role_families", []) or [])
    if not values:
        values = [*(getattr(profile, "target_role_families", []) or []),
                  *(getattr(profile, "preferred", []) or []), *(getattr(profile, "acceptable", []) or [])]
    return {ROLE_ALIASES.get(str(value).strip().casefold(), normalize_role_family(str(value))) for value in values}


def _location(job: dict[str, Any], criteria: Any, profile: Any) -> tuple[str, list[str]]:
    location = " ".join(str(job.get(key) or "") for key in ("location", "remote_type"))
    remote_text = location.casefold()
    asks_remote = getattr(criteria, "remote", None)
    target_text = str(getattr(criteria, "location", None) or "")
    allowed = list(getattr(profile, "allowed_locations", []) or [])
    preferred = list(getattr(profile, "preferred_locations", []) or [])
    target_location_text = target_text if target_text else " ".join([*allowed, *preferred])
    target_countries = _countries(target_location_text)
    if re.search(r"\b(?:u\.?s\.?|usa)\b|us.only|us states", target_location_text, re.I):
        target_countries.add("US")
    if asks_remote is True:
        if re.search(r"\b(hybrid|on.site|onsite|in.office)\b", remote_text) and not re.search(r"\bfully remote\b", remote_text):
            return "incompatible", ["posting metadata indicates hybrid or on-site work, not remote"]
        if re.search(r"\bremote\b", remote_text):
            arrangement = "remote arrangement is explicit in posting metadata"
        elif job.get("remote") is True and location.strip():
            arrangement = "source marks the posting remote"
        elif job.get("remote") is False and (location.strip() or job.get("remote_type")):
            return "incompatible", ["posting metadata does not allow remote work"]
        else:
            return "unknown", ["remote arrangement is not established by posting metadata"]
    elif asks_remote is False:
        if re.search(r"\bremote\b", remote_text) or job.get("remote") is True:
            return "incompatible", ["posting metadata indicates remote work, contrary to the requested arrangement"]
        if not location.strip():
            return "unknown", ["work arrangement is missing"]
        arrangement = "posting lists a non-remote work location"
    else:
        arrangement = "no remote arrangement constraint was requested"

    if target_countries:
        listed = _countries(location)
        if re.search(r"\b(?:u\.?s\.?|usa)\b|us.only|us states", location, re.I):
            listed.add("US")
        if listed.intersection(target_countries):
            return "compatible", [arrangement, "listed hiring geography includes a requested country"]
        if listed and not re.search(r"\b(worldwide|anywhere|global)\b", location, re.I):
            return "incompatible", [arrangement, "listed hiring geography excludes the requested country"]
        return "unknown", [arrangement, "posting does not identify whether the requested country is eligible"]
    return "compatible", [arrangement]


def assess_candidate(job: dict[str, Any], criteria: Any, profile: Any) -> dict[str, Any]:
    """Classify hard mismatches and unresolved evidence before ATS verification."""
    title = str(job.get("title") or "")
    description = str(job.get("description") or "")
    family, role_evidence, role_reason = _family(job)
    targets = _target_families(criteria, profile)
    if "software_engineering" in targets:
        targets.update({"backend_api", "full_stack", "frontend"})
    if role_reason == "explicit_non_development_title":
        role_status = "incompatible"
    elif targets and family not in targets:
        role_status = "unknown" if family in {"other", "unknown"} else "incompatible"
    elif family in {"other", "unknown"}:
        role_status = "unknown"
    else:
        role_status = "compatible"
    role_reasons = role_evidence or (["role family could not be established from title and description"] if role_status == "unknown" else [])

    location_status, location_evidence = _location(job, criteria, profile)
    level, level_evidence = classify_seniority(job)
    experience_requirements = experience_dicts(description)
    desired_levels = {str(value).strip().casefold().replace("entry_level", "entry") for value in
                      (getattr(criteria, "seniority", []) or getattr(profile, "preferred_role_levels", []) or [])}
    seniority_status = "not_requested"
    if desired_levels:
        normalized = {"entry_level": "entry", "junior": "junior", "entry": "entry", "internship": "internship", "intern": "internship"}
        desired_levels = {normalized.get(value, value) for value in desired_levels}
        level_normalized = normalized.get(level, level)
        explicit_intermediate = bool(re.search(r"\b(intermediate|mid.level|mid level)\b", title, re.I))
        if level in SENIOR_LEVELS or (explicit_intermediate and desired_levels <= {"junior", "entry", "internship"}):
            seniority_status = "incompatible"
        elif level_normalized in desired_levels:
            seniority_status = "compatible"
        elif level_normalized in JUNIOR_LEVELS | {"entry"}:
            seniority_status = "compatible" if level_normalized in desired_levels else "potentially_compatible"
        elif level in {"unknown", "mid"}:
            seniority_status = "unknown" if level == "unknown" or not level_evidence else "potentially_compatible"
    seniority_evidence = list(level_evidence)
    if re.search(r"\b(intermediate|mid.level|mid level)\b", title, re.I):
        seniority_evidence.append("title explicitly identifies an intermediate-level role")

    text = f"{title}\n{description}"
    technologies = list(getattr(criteria, "technologies", []) or [])
    matched_technologies = [term for term in technologies if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I)]
    technology_status = "compatible" if not technologies or matched_technologies else "unknown" if not description else "incompatible"
    technology_evidence = [f"posting mentions requested technology {term!r}"
                           for term in matched_technologies]
    if technologies and not description:
        technology_evidence = ["posting description is unavailable; technology compatibility is unknown"]
    elif technologies and not matched_technologies:
        technology_evidence = ["posting text contains none of the requested technology terms"]
    friction_evidence = {}
    for pattern, regex in FRICTION_PATTERNS.items():
        matches = [" ".join(text[max(0, match.start() - 60):min(len(text), match.end() + 100)].split())
                   for match in list(regex.finditer(text))[:3]]
        if matches:
            friction_evidence[pattern] = matches
    requirements = [f"{kind}: {evidence}" for kind, excerpts in friction_evidence.items() for evidence in excerpts]
    reasons = []
    if matched_technologies:
        reasons.append("matches requested technologies: " + ", ".join(matched_technologies))
    if role_status == "compatible":
        reasons.extend(role_reasons[:2])
    if location_status == "compatible":
        reasons.extend(location_evidence[:2])
    uncertainties = []
    if role_status == "unknown":
        uncertainties.extend(role_reasons)
    if location_status == "unknown":
        uncertainties.extend(location_evidence)
    if seniority_status == "unknown":
        uncertainties.extend(seniority_evidence or ["role seniority is not established"])
    elif seniority_status == "potentially_compatible" and desired_levels:
        uncertainties.extend(seniority_evidence or ["seniority may fit the requested level but is not established"])

    blockers = []
    if role_status == "incompatible":
        blockers.append("role_family")
    if location_status == "incompatible":
        blockers.append("location")
    if seniority_status == "incompatible":
        blockers.append("seniority")
    if technology_status == "incompatible":
        blockers.append("technologies")
    suitability = "excluded" if blockers else "needs_review" if uncertainties or seniority_status in {"unknown", "potentially_compatible"} or technology_status == "unknown" else "candidate"
    priority = (40 if role_status == "compatible" else 0) + (35 if location_status == "compatible" else 0) + \
        (25 if seniority_status == "compatible" else 10 if seniority_status == "potentially_compatible" else 0) + \
        (20 if matched_technologies else 0) - (5 * len(requirements))
    return {
        "role_family": family, "role_family_compatibility": role_status,
        "role_family_evidence": role_reasons,
        "location_compatibility": location_status, "location_evidence": location_evidence,
        "seniority": level, "seniority_compatibility": seniority_status,
        "seniority_evidence": seniority_evidence,
        "technology_compatibility": technology_status, "technology_evidence": technology_evidence,
        "matched_technologies": matched_technologies, "experience_requirements": experience_requirements,
        "target_role_families": sorted(targets),
        "hard_blockers": blockers, "uncertainties": list(dict.fromkeys(uncertainties)),
        "important_requirements": requirements,
        "friction_evidence": friction_evidence,
        "preliminary_reasons": list(dict.fromkeys(reasons)), "priority": priority,
        "preliminary_suitability": suitability,
    }

