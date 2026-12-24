"""Deterministic, explainable job scoring for jobpipe.

Responsibility
    Canonical job-fit ranking lives in ``score_job_fit_v1`` (0-100, higher is
    better), with ``score_job_fit_breakdown`` decomposing the same arithmetic for
    audit and UI use. This module also provides auxiliary scoring components:
    ``score_fit`` (profile/role-pack fit), ``score_risk`` (0-100 scam/red-flag
    risk, higher is riskier), ``score_quality`` (0-100 posting completeness),
    and location-cap helpers. All functions are pure: no I/O, network, clock,
    randomness, or persistence.

Public interfaces
    - ``score_job_fit_v1(job, learned_weights=None, profile=None, *, catalog=None)``
      -> ``(int 0..100, list[str] notes)``.
    - ``score_job_fit_breakdown(job, learned_weights=None, profile=None)``
      -> ``ScoreBreakdown`` (raises ``AssertionError`` if arithmetic drifts).
    - ``score_fit(job, role_type, seniority, pack, candidate,
      matched_keywords, profile=None)`` -> ``(int 0..100, list[str] notes)``.
    - ``score_risk(job, pack)`` -> ``(int 0..100, list[str] flags)``.
    - ``score_quality(job, role_type, seniority)``
      -> ``(int 0..100, list[str] notes)``.
    - Frozen dataclasses ``ScoreContribution`` and ``ScoreBreakdown``;
      ``ScoreBreakdown.goal_specific_total`` sums goal-specific categories.
    - Constants ``RESUME_KEYWORDS``, ``TECHNICAL_OPS_TERMS``,
      ``PROGRAMMING_TERMS`` and the ``classify_role_family`` alias.

Inputs and outputs
    ``job`` may be a mapping or an attribute-based object. Missing
    title/company/location/description fields become empty strings (mappings use
    ``.get``; objects use ``getattr``). Optional job fields include
    ``remote``/``remote_type``, ``source_url``, ``salary_text``,
    ``primary_role_family``, and ``secondary_role_families``. Other inputs:
    - ``profile``: ``SearchProfile`` with preferred work styles, role levels,
      excluded levels, allowed locations, skills/projects/constraints,
      active goal, and facts.
    - ``catalog``: optional ``KnowledgeCatalog`` for knowledge/goal lookups.
    - ``learned_weights``: optional ``{"role_families": {name: int},
      "keywords": {term: int}}`` additive adjustments; when supplied they are
      still applied.
    - ``pack``: ``RolePack`` with required skill groups, common tools, red flags.
    - ``candidate``: ``CandidateProfile`` with profile, skills, projects, and
      constraints.
    Text checks lowercase inputs. Pack/risk phrase checks are substring checks;
    ``_has_phrase`` and keyword/programming checks require word boundaries.
    Score functions return integer points and deterministic human-readable notes
    or flags; notes use ``+N``/``-N`` prefixes for point-bearing reasons.

Scales and units
    All public scores are integer point totals clamped to 0-100 inclusive;
    the only out-of-range value is the raw additive total
    ``ScoreBreakdown.pre_cap_score``. Higher fit/quality is better; higher risk
    means more red flags. Weights are raw additive points, not percentages.
    Starting baselines: ``score_job_fit_v1`` 10, ``score_fit`` 20,
    ``score_quality`` 20, ``score_risk`` 5. Location caps are ceilings applied
    after every additive term (never floors): 92 for foreign onsite, 88 for
    Canada-only when no profile allowed-location term matches.

Assumptions and invariants
    - Dict jobs with a persisted ``primary_role_family`` are authoritative;
      otherwise role family is derived by ``classify_role_family``. Primary
      role goal modifiers use their full value; secondary roles are deduped,
      truncated toward zero to one quarter, then capped (3 when the primary
      modifier is 0, otherwise ``abs(primary_modifier) // 2``).
    - ``score_job_fit_v1`` always records a base score, role-family evidence,
      and a final score. Its displayed value is
      ``max(0, min(raw_points, location_cap, 100))``, because the ceiling is
      applied before the final clamp.
    - ``score_job_fit_breakdown`` mirrors the canonical scorer as ordered
      ``ScoreContribution`` rows and asserts that
      ``max(0, min(sum(contributions), location_cap, 100))`` equals the
      displayed score. A drift ``AssertionError`` indicates an internal
      consistency failure, not an input-validation error.
    - Breakdown and canonical scoring are deterministic for equal inputs and
      append notes in fixed source order. Risk flags are deduped and sorted
      case-insensitively. Breakdown accepts no catalog, so it assumes default
      knowledge/goal lookup; a custom catalog passed to ``score_job_fit_v1``
      is outside the breakdown contract.

Error behavior
    No exceptions are caught internally. Missing job fields default to
    empty/false, but malformed profile or ``learned_weights`` values that cannot
    be converted to or added to an int may raise ``TypeError``/``ValueError``;
    unknown active goals may raise from ``require_goal``. Breakdown raises
    ``AssertionError("score breakdown drift")`` on arithmetic disagreement.
    ``_amount`` returns 0 for notes without a leading or parenthesized signed
    integer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from jobpipe.assessment.facts import build_fact_report, classify_role_family as _classify_role_family, extract_job_facts
from jobpipe.assessment.knowledge import KnowledgeCatalog, build_knowledge_report, require_goal
from jobpipe.core.models import CandidateProfile, ParsedJob, RolePack, SearchProfile


# Default keyword vocabulary: canonical scoring uses these only as lookup keys for
# optional learned keyword weights (word-boundary matched).
RESUME_KEYWORDS = [
    "python",
    "data engineering",
    "automation",
    "sql",
    "etl",
    "backend",
    "ai evaluation",
    "react",
    "api",
]

# Shared role-family vocabulary and programming signals exported for related helpers.
TECHNICAL_OPS_TERMS = (
    "devops",
    "site reliability",
    "sre",
    "platform operations",
    "release engineer",
    "systems engineer",
    "technical operations",
    "ops engineer",
    "infrastructure engineer",
)

PROGRAMMING_TERMS = ("python", "automation", "scripting", "cli", "pipeline", "pipelines", "sql", "api", "testing", "terraform", "bash", "git")

# Backwards-compatible public alias for the role-family classifier.
classify_role_family = _classify_role_family


def score_fit(
    job: ParsedJob,
    role_type: str,
    seniority: str,
    pack: RolePack | None,
    candidate: CandidateProfile,
    matched_keywords: list[str],
    profile: SearchProfile | None = None,
) -> tuple[int, list[str]]:
    """Legacy profile-and-role-pack fit score in the 0-100 range.

    Combines a base score with capped matched-keyword credit, RolePack skill
    groups and common tools, candidate profile relevance, remote preference,
    coarse seniority bias, optional fact-report adjustment, and an unknown-role
    penalty. Returns ``(clamped_score, notes)``; notes include matched skill
    groups, seniority mismatch, and fact-report reasons. Assumes candidate
    profile/skills/projects/constraints are structured mappings/lists; malformed
    structures may propagate AttributeError/TypeError.
    """
    text = f"{job.title} {job.description}".lower()
    score = 20
    notes: list[str] = []
    # 1. Seed the base score and add capped matched-keyword credit (up to 24).
    score += min(len(matched_keywords) * 4, 24)

    # 2. Award partial credit for required skill groups (up to 25) and common tools
    #    (up to 8); substring terms are matched case-insensitively.
    if pack:
        required_hits = 0
        for name, terms in pack.required_skill_groups.items():
            if any(term.lower() in text for term in terms):
                required_hits += 1
                notes.append(f"matched skill group: {name}")
        if pack.required_skill_groups:
            score += int(required_hits / max(len(pack.required_skill_groups), 1) * 25)

        tool_hits = [tool for tool in pack.common_tools if tool.lower() in text]
        score += min(len(tool_hits) * 2, 8)

    # 3. Measure overlap between long job words and candidate profile/skill/project
    #    text, capped at 18 so boilerplate cannot dominate.
    profile_blob = " ".join(
        candidate.profile.get("target_roles", [])
        + [item for values in candidate.skills.values() for item in values]
        + [project.description for project in candidate.projects]
        + [bullet for project in candidate.projects for bullet in project.bullets]
    ).lower()
    relevance_terms = [term for term in text.split() if len(term) > 4 and term in profile_blob]
    score += min(len(set(relevance_terms)), 18)

    # 4. Apply remote preference and coarse seniority bias; the large senior
    #    penalty intentionally outweighs modest keyword/tool credit.
    preferred_roles = " ".join(candidate.constraints.get("preferred_roles", [])).lower()
    if "remote" in preferred_roles and job.remote_type == "remote":
        score += 5
    if seniority in {"senior", "manager", "director"}:
        score -= 60
        notes.append("seniority mismatch")
    elif seniority in {"entry_level", "junior"}:
        score += 6

    # 5. Fold in practical-fit facts when a profile is supplied, penalize
    #    unclassified roles, then clamp to the 0-100 contract.
    fact_report = build_fact_report(job, profile) if profile is not None else None
    if fact_report is not None:
        score += fact_report.score_adjustment
        notes.extend(fact_report.notes)

    if role_type == "unknown":
        score -= 15
    return max(0, min(score, 100)), notes


def score_risk(job: ParsedJob, pack: RolePack | None) -> tuple[int, list[str]]:
    """Heuristic scam/red-flag risk score in the 0-100 range (higher is riskier).

    Scans title, description, and source URL case-insensitively for fixed risky
    phrases, RolePack red flags, high-pay/no-experience patterns, missing product
    or service context, and suspicious TLDs. Returns ``(clamped_score, flags)``;
    flags are deduped and sorted case-insensitively. Each phrase check fires at
    most once even if several synonyms match; the "no experience" bonus depends
    on at least two flags having been collected so far.
    """
    text = f"{job.title} {job.description} {job.source_url or ''}".lower()
    flags: list[str] = []
    score = 5

    # 1. Start from a low baseline and add each fixed suspicious-phrase weight
    #    once, recording a human-readable flag for explainability.
    checks = {
        "Telegram interview": (["telegram"], 25),
        "WhatsApp interview": (["whatsapp"], 25),
        "deposit a check": (["deposit a check", "send a check"], 35),
        "buy equipment": (["buy equipment", "purchase equipment"], 35),
        "commission only": (["commission only", "commission-only"], 30),
        "door to door": (["door to door"], 20),
        "training fee": (["training fee"], 30),
        "chat only": (["chat only", "no phone calls"], 15),
        "flexible schedule": (["flexible schedule"], 5),
    }
    for label, (phrases, weight) in checks.items():
        if any(phrase in text for phrase in phrases):
            score += weight
            flags.append(label)

    # 2. Add role-pack-specific red flags, pay-without-experience amplification,
    #    and missing-context or suspicious-domain signals, then clamp and sort.
    if pack:
        for phrase in pack.red_flags:
            if phrase.lower() in text:
                score += 12
                flags.append(phrase)

    if re.search(r"\$\d{2,3},?\d{3}\+?.*no experience", text):
        score += 20
        flags.append("high pay plus no experience")
    if "no experience" in text and len(flags) >= 2:
        score += 8
    if not any(term in text for term in ["product", "platform", "software", "company", "team", "customers"]):
        score += 10
        flags.append("no clear product or service described")
    if "http" in text and any(bad in text for bad in [".xyz", ".click", ".top"]):
        score += 20
        flags.append("strange domain")
    return max(0, min(score, 100)), sorted(set(flags), key=str.lower)


def score_quality(job: ParsedJob, role_type: str, seniority: str) -> tuple[int, list[str]]:
    """Posting-quality/completeness score in the 0-100 range (higher is better).

    Rewards a company name, salary text, structured role/benefit language,
    recognized role type, substantive description length, and team/product/
    customer/platform context; applies a small senior-only deduction. Returns
    ``(clamped_score, notes)`` with only a missing-company note.
    """
    text = f"{job.title} {job.description}".lower()
    score = 20
    notes: list[str] = []

    # 1. Reward concrete evidence of a real, complete posting: identity, pay,
    #    structured sections, recognized role type, and benefit language.
    if job.company:
        score += 12
    else:
        notes.append("missing company name")
    if job.salary_text:
        score += 8
    if any(term in text for term in ["responsibilities", "requirements", "about the role", "what you'll do"]):
        score += 20
    if any(term in text for term in ["benefits", "compensation", "salary"]):
        score += 10
    if role_type != "unknown":
        score += 12
    # 2. Slightly discount senior-only postings, reward longer context-rich
    #    descriptions, then clamp to the 0-100 contract.
    if seniority == "senior":
        score -= 8
    if len(job.description.split()) > 80:
        score += 10
    if any(term in text for term in ["team", "product", "customers", "platform"]):
        score += 10
    return max(0, min(score, 100)), notes


def score_job_fit_v1(job: Any, learned_weights: dict[str, Any] | None = None, profile: SearchProfile | None = None,
                     *, catalog: KnowledgeCatalog | None = None) -> tuple[int, list[str]]:
    """Return the canonical deterministic 0-100 fit score and human-readable reasons.

    Inputs accept dict or attribute-based job records. ``profile`` drives goal,
    knowledge, practical-fit, remote-style, and role-level preferences;
    ``catalog`` overrides knowledge/goal lookup; supplied ``learned_weights``
    role-family/keyword adjustments are applied additively (kept for API
    compatibility). Higher scores are better. Notes follow fixed phase order and
    include ``base score: 10``, role-family evidence, point-bearing modifiers,
    and ``final score: N``. Goal-specific primary-role modifiers use full value;
    secondary roles are deduped, truncated toward zero to one quarter, and
    capped (3 when the primary modifier is 0, else ``abs(primary) // 2``) so
    incidental classifications cannot dominate the primary role. A location
    ceiling can only lower the score; the result is finally clamped to 0-100.
    Exceptions from profile/catalog lookups or malformed numeric weights are not
    caught.
    """
    # 1. Normalize job text, remote status, and role-family evidence so every
    #    later phase reads stable lowercased inputs and notes start with an
    #    auditable base score.
    text = " ".join(
        str(value or "")
        for value in [
            _field(job, "title"),
            _field(job, "company"),
            _field(job, "location"),
            _field(job, "description"),
        ]
    ).lower()
    remote_flag = _remote_flag(job)
    score = 10
    notes: list[str] = ["base score: 10"]

    if isinstance(job, dict) and job.get("primary_role_family"):
        family = str(job["primary_role_family"])
        family_matches = ["persisted classification"]
        family_reason = "persisted primary role family"
    else:
        family, family_matches, family_reason = _classify_role_family(job)
    notes.append(f"role family: {family}")
    if family_matches:
        notes.append("matched role signals: " + ", ".join(family_matches))
    if family_reason:
        notes.append(family_reason)

    primary_role = str(job.get("primary_role_family") or "") if isinstance(job, dict) else ""
    secondary_roles = tuple(
        str(value) for value in job.get("secondary_role_families", ())
        if str(value) != primary_role
    ) if isinstance(job, dict) else ()
    # 2. Apply the active goal to the primary role with full weight, then add
    #    quarter-weight secondary effects under a cap so incidental family
    #    matches cannot dominate the primary role.
    if profile is not None and profile.active_goal and primary_role:
        modifiers = require_goal(profile.active_goal, catalog=catalog).role_family_modifiers
        primary_modifier = int(modifiers.get(primary_role, 0))
        score += primary_modifier
        notes.append(f"{primary_modifier:+d} primary role goal modifier: {primary_role}")
        secondary_values = [(role, int(modifiers.get(role, 0) / 4)) for role in dict.fromkeys(secondary_roles)]
        secondary_cap = 3 if primary_modifier == 0 else abs(primary_modifier) // 2
        secondary_modifier = max(-secondary_cap, min(sum(value for _, value in secondary_values), secondary_cap))
        for role, value in secondary_values:
            notes.append(f"{value:+d} secondary role goal modifier: {role}")
        if secondary_modifier:
            score += secondary_modifier
        if secondary_modifier != sum(value for _, value in secondary_values):
            notes.append(f"secondary role goal cap: {secondary_modifier:+d}")


    # 3. Fold goal notes/modifier and knowledge-report concept, profile-boost,
    #    and conflict adjustments; each branch is a no-op when evidence is absent.
    knowledge_report = build_knowledge_report(job, profile=profile, catalog=catalog)
    if knowledge_report.goal_notes:
        notes.append(f"goal: {knowledge_report.goal_label}")
        notes.extend(knowledge_report.goal_notes)
        score += knowledge_report.goal_modifier
    if knowledge_report.matches or knowledge_report.profile_boosts or knowledge_report.conflict_penalties:
        score += knowledge_report.score_adjustment
        notes.extend(knowledge_report.notes)

    # 4. Collect word-boundary resume keyword hits only as lookup keys for
    #    optional learned keyword adjustments; they add no direct base points.
    keyword_hits: list[str] = []
    for keyword in RESUME_KEYWORDS:
        if _has_phrase(text, keyword):
            keyword_hits.append(keyword)

    # 5. Apply seniority signals: boost early-career levels and penalize
    #    senior/staff/principal/manager levels.
    job_facts = extract_job_facts(job)
    if job_facts.seniority in {"junior", "entry", "entry_level", "internship", "apprenticeship"}:
        bonus = 6 if job_facts.seniority in {"entry", "entry_level", "internship"} else 4
        score += bonus
        notes.append(f"+{bonus} boost: {job_facts.seniority}")
    if job_facts.seniority in {"senior", "staff", "principal", "manager"}:
        penalty = 10 if job_facts.seniority == "senior" else 14
        score -= penalty
        notes.append(f"-{penalty} penalty: seniority signal '{job_facts.seniority}'")

    # 6. Credit remote friendliness from an explicit flag or word-boundary text
    #    match, otherwise give smaller hybrid credit.
    if remote_flag or _has_phrase(text, "remote"):
        score += 5
        notes.append("+5 boost: remote-friendly")
    elif "hybrid" in text:
        score += 2
        notes.append("+2 boost: hybrid-friendly")

    # 7. With a profile, add practical-fit facts plus remote-work-style and
    #    preferred/excluded role-level preferences.
    fact_report = build_fact_report(job, profile, job_facts=job_facts) if profile is not None else None
    if fact_report is not None:
        score += fact_report.score_adjustment
        if fact_report.notes:
            notes.extend(fact_report.notes)

        if job_facts.remote and "remote" in {value.strip().lower() for value in profile.preferred_work_styles if value and value.strip()}:
            score += 4
            notes.append("+4 profile boost: remote work style")
        elif not job_facts.remote and "remote" in {value.strip().lower() for value in profile.preferred_work_styles if value and value.strip()}:
            score -= 3
            notes.append("-3 profile penalty: remote work style")

        preferred_levels = {value.strip().lower() for value in profile.preferred_role_levels if value and value.strip()}
        excluded_levels = {value.strip().lower() for value in profile.excluded_levels if value and value.strip()}
        if job_facts.seniority in preferred_levels:
            score += 6
            notes.append(f"+6 profile boost: preferred role level {job_facts.seniority}")
        if job_facts.seniority in excluded_levels:
            score -= 30
            notes.append(f"-30 profile penalty: excluded role level {job_facts.seniority}")

    # 8. Optionally apply caller-supplied learned weights for the resolved role
    #    family and matched keywords, preserving deterministic note order.
    if learned_weights:
        role_adjustments = learned_weights.get("role_families", {})
        if family in role_adjustments:
            adj = role_adjustments[family]
            score += adj
            notes.append(f"{adj:+d} learned adjustment: role family '{family}'")

        keyword_adjustments = learned_weights.get("keywords", {})
        for kw in keyword_hits:
            if kw in keyword_adjustments:
                adj = keyword_adjustments[kw]
                score += adj
                notes.append(f"{adj:+d} learned adjustment: keyword '{kw}'")

    # 9. Apply the hard location ceiling after all additive terms (ceilings
    #    never raise a score), then clamp to 0-100 and record the final total.
    location_cap, location_reason = _location_score_cap(_field(job, "location"), profile)
    if score > location_cap:
        score = location_cap
        if location_reason:
            notes.append(f"hard location ceiling: {location_reason} ({location_cap})")

    score = max(0, min(score, 100))
    notes.append(f"final score: {score}")
    return score, notes


def _field(job: Any, name: str) -> str:
    """Read a job field from a mapping or attribute object; missing/None -> ``""``."""
    if isinstance(job, dict):
        return str(job.get(name) or "")
    return str(getattr(job, name, "") or "")


def _remote_flag(job: Any) -> bool:
    """Return remote state from a dict ``remote`` flag or object remote/remote_type."""
    if isinstance(job, dict):
        return bool(job.get("remote"))
    return bool(getattr(job, "remote", False) or getattr(job, "remote_type", "") == "remote")


def _has_programming_signals(text: str) -> bool:
    """Return true if text contains any PROGRAMMING_TERMS with word boundaries."""
    return any(_has_phrase(text, phrase) for phrase in PROGRAMMING_TERMS)


def _has_phrase(text: str, phrase: str) -> bool:
    """Case-insensitive whole-word match using an escaped phrase regex."""
    phrase = phrase.lower()
    return phrase in text and re.search(r"\b" + re.escape(phrase) + r"\b", text) is not None


def _location_score_cap(location: str, profile: SearchProfile | None) -> tuple[int, str | None]:
    """Return ``(ceiling, reason)``; 100 means no ceiling.

    Precedence: empty location -> 100; foreign onsite -> 92; Canada location
    not covered by any profile allowed-location term -> 88.
    """
    normalized = _normalize_location(location)
    if not normalized:
        return 100, None
    if _location_is_foreign_onsite(location):
        return 92, "foreign onsite location"
    if _location_mentions_canada(location):
        allowed = profile is not None and any(_location_term_matches(location, term) for term in profile.allowed_locations)
        if not allowed:
            return 88, "Canada-only location not allowed"
    return 100, None


def _normalize_location(value: str) -> str:
    """Lowercase alphanumerics and collapse every other character to a space."""
    cleaned = "".join(char.lower() if char.isalnum() else " " for char in value)
    return " ".join(cleaned.split())


def _location_term_matches(location: str, term: str) -> bool:
    """Match a profile location term against a job location.

    Special-cases remote US, US, US/Canada, Canada, UK, Europe, and named
    cities before falling back to normalized substring matching; empty values
    never match.
    """
    normalized_location = _normalize_location(location)
    normalized_term = _normalize_location(term)
    if not normalized_location or not normalized_term:
        return False
    if normalized_term in {"remote us", "remote united states", "remote usa"}:
        return _location_is_remote(location) and _location_mentions_us(location)
    if normalized_term in {"united states", "usa", "us"}:
        return _location_mentions_us(location)
    if normalized_term in {"us canada okay", "us canada", "us/canada okay", "north america"}:
        return _location_mentions_us(location) or _location_mentions_canada(location)
    if normalized_term in {"canada", "canada only"}:
        return _location_mentions_canada(location)
    if normalized_term in {"uk", "united kingdom", "uk only"}:
        return any(term in normalized_location for term in ("uk", "united kingdom", "london", "britain", "british"))
    if normalized_term in {"europe", "europe only"}:
        return any(term in normalized_location for term in ("europe", "european union", "eu", "paris", "dublin", "berlin", "amsterdam", "madrid", "frankfurt"))
    if normalized_term in {"paris", "london", "dublin", "sydney"}:
        return normalized_term in normalized_location
    return normalized_term in normalized_location


def _location_is_remote(location: str) -> bool:
    """Detect remote/work-from-home markers in normalized location text."""
    normalized = _normalize_location(location)
    return any(term in normalized for term in ("remote", "work from home", "wfh", "fully remote"))


def _location_mentions_us(location: str) -> bool:
    """Detect US markers, including standalone ``us``, in location text."""
    normalized = _normalize_location(location)
    return any(term in normalized for term in ("united states", "usa", "u s a", "us based", "us only", "remote us", "us remote")) or re.search(r"\bus\b", normalized) is not None


def _location_mentions_canada(location: str) -> bool:
    """Detect Canada and major Canadian city markers in location text."""
    normalized = _normalize_location(location)
    return any(term in normalized for term in ("canada", "toronto", "vancouver", "montreal", "calgary", "ottawa", "waterloo"))


def _location_is_foreign_onsite(location: str) -> bool:
    """Detect explicit non-US/Canada onsite foreign locations; remote never counts."""
    if _location_is_remote(location):
        return False
    normalized = _normalize_location(location)
    if _location_mentions_us(location) or _location_mentions_canada(location):
        return False
    return any(term in normalized for term in ("paris", "london", "dublin", "sydney", "uk", "united kingdom", "europe", "france", "germany", "spain", "netherlands", "ireland", "australia"))


@dataclass(frozen=True)
class ScoreContribution:
    """One additive score row: signed integer points plus audit labels."""

    category: str
    label: str
    amount: int


@dataclass(frozen=True)
class ScoreBreakdown:
    """Auditable decomposition of the canonical fit score.

    ``pre_cap_score`` is the sum of contribution amounts before the location
    ceiling and 0-100 clamp; ``location_cap`` is that ceiling;
    ``displayed_score`` is the clamped canonical result; ``notes`` mirrors the
    canonical scorer's reasons and ``fact_evidence`` holds profile fact notes.
    """

    primary_role_family: str
    secondary_role_families: tuple[str, ...]
    contributions: tuple[ScoreContribution, ...]
    fact_evidence: tuple[str, ...]
    pre_cap_score: int
    location_cap: int
    displayed_score: int
    notes: tuple[str, ...]

    @property
    def goal_specific_total(self) -> int:
        return sum(item.amount for item in self.contributions if item.category in {"primary_role_goal", "secondary_role_goal", "secondary_role_goal_cap", "goal"})


def score_job_fit_breakdown(job: Any, learned_weights: dict[str, Any] | None = None, profile: SearchProfile | None = None) -> ScoreBreakdown:
    """Decompose the canonical fit score into ordered audit contributions.

    Calls ``score_job_fit_v1`` with the supplied weights/profile (no catalog),
    mirrors each scoring phase as ``ScoreContribution`` rows, and raises
    ``AssertionError`` if the decomposed total clamped by the location cap and
    0-100 differs from the displayed score. Persisted role-family context rows
    carry amount 0 and are informational. Because no catalog is accepted,
    breakdown assumes default knowledge/goal lookup; callers using a custom
    catalog with ``score_job_fit_v1`` are outside this decomposition contract.
    """
    # 1. Obtain the canonical result first so the decomposition is validated
    #    against the real displayed score and note stream.
    displayed, notes = score_job_fit_v1(job, learned_weights=learned_weights, profile=profile)
    primary = _field(job, "primary_role_family")
    secondary = tuple(job.get("secondary_role_families", ()) if isinstance(job, dict) else ())
    family, _, _ = _classify_role_family(job)
    if primary:
        family = primary
    # 2. Record the base score, zero-amount persisted role context, and
    #    goal-specific primary/secondary modifiers mirroring scoring phase 2.
    items = [ScoreContribution("base", "base score", 10)]
    if primary:
        items.append(ScoreContribution("persisted_primary", primary, 0))
    items.extend(ScoreContribution("secondary_context", str(item), 0) for item in secondary)
    if profile is not None and profile.active_goal and primary:
        modifiers = require_goal(profile.active_goal).role_family_modifiers
        primary_modifier = int(modifiers.get(primary, 0))
        items.append(ScoreContribution("primary_role_goal", primary, primary_modifier))
        values = [(str(role), int(modifiers.get(str(role), 0) / 4)) for role in dict.fromkeys(secondary)]
        cap = 3 if primary_modifier == 0 else abs(primary_modifier) // 2
        total = max(-cap, min(sum(value for _, value in values), cap))
        for role, value in values: items.append(ScoreContribution("secondary_role_goal", role, value))
        if total != sum(value for _, value in values): items.append(ScoreContribution("secondary_role_goal_cap", "combined secondary cap", total - sum(value for _, value in values)))
    # 3. Mirror knowledge-report concept matches, profile boosts/conflicts, and
    #    goal note amounts so every canonical knowledge adjustment is auditable.
    knowledge = build_knowledge_report(job, profile=profile)
    items.extend(ScoreContribution(f"kr_{match.match_type}", match.concept, match.score) for match in knowledge.matches)
    items.extend(ScoreContribution("kr_profile", note, _amount(note)) for note in knowledge.profile_boosts + knowledge.conflict_penalties)
    items.extend(ScoreContribution("goal", note, _amount(note)) for note in knowledge.goal_notes)
    # 4. Mirror seniority, remote/hybrid, profile practical-fit/preference, and
    #    learned-weight contributions in the same order as the canonical scorer.
    text = " ".join(_field(job, name) for name in ("title", "company", "location", "description")).lower()
    facts = extract_job_facts(job)
    if facts.seniority in {"junior", "entry", "entry_level", "internship", "apprenticeship"}:
        items.append(ScoreContribution("seniority", facts.seniority, 6 if facts.seniority in {"entry", "entry_level", "internship"} else 4))
    elif facts.seniority in {"senior", "staff", "principal", "manager"}:
        items.append(ScoreContribution("seniority", facts.seniority, -10 if facts.seniority == "senior" else -14))
    if _remote_flag(job) or _has_phrase(text, "remote"):
        items.append(ScoreContribution("remote", "remote-friendly", 5))
    elif "hybrid" in text:
        items.append(ScoreContribution("remote", "hybrid-friendly", 2))
    evidence: tuple[str, ...] = ()
    if profile is not None:
        report = build_fact_report(job, profile)
        evidence = tuple(report.notes)
        items.append(ScoreContribution("profile_practical_fit", "fact report", report.score_adjustment))
        styles = {value.strip().lower() for value in profile.preferred_work_styles if value and value.strip()}
        items.append(ScoreContribution("profile_remote", "remote work style", 4 if facts.remote and "remote" in styles else -3 if not facts.remote and "remote" in styles else 0))
        preferred = {value.strip().lower() for value in profile.preferred_role_levels if value and value.strip()}
        excluded = {value.strip().lower() for value in profile.excluded_levels if value and value.strip()}
        if facts.seniority in preferred: items.append(ScoreContribution("profile_seniority", facts.seniority, 6))
        if facts.seniority in excluded: items.append(ScoreContribution("profile_seniority", facts.seniority, -30))
    if learned_weights:
        role = learned_weights.get("role_families", {})
        if family in role: items.append(ScoreContribution("learned_role", family, int(role[family])))
        keywords = learned_weights.get("keywords", {})
        for keyword in RESUME_KEYWORDS:
            if keyword in keywords and _has_phrase(text, keyword): items.append(ScoreContribution("learned_keyword", keyword, int(keywords[keyword])))
    # 5. Verify the arithmetic invariant before returning; a mismatch is an
    #    internal contract violation rather than a user-input error.
    pre_cap = sum(item.amount for item in items)
    cap, _ = _location_score_cap(_field(job, "location"), profile)
    if max(0, min(pre_cap, cap, 100)) != displayed:
        raise AssertionError("score breakdown drift")
    return ScoreBreakdown(primary, secondary, tuple(items), evidence, pre_cap, cap, displayed, tuple(notes))


def _amount(note: str) -> int:
    """Extract a leading or parenthesized signed integer; return 0 if absent."""
    match = re.search(r"\(([+-]\d+)\)|^([+-]\d+)", note)
    return int(next(value for value in match.groups() if value is not None)) if match else 0

