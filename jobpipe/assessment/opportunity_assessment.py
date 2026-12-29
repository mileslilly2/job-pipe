"""Explainable occupational relevance, hard eligibility, and competitive fit.

This module keeps the v0.6.4 opportunity dimensions independent:

* occupational relevance is relative to the configured target occupations and
  uses both the title and selected posting text;
* hard eligibility uses only explicit employer restrictions and verified
  applicant facts (geography, authorization, licenses, clearance, mandatory
  attendance);
* competitive fit explains canonical scoring gaps without turning preferences
  or competitive disadvantages into hard exclusions.

Functions are pure and read no files, databases, or network. Callers supply
the configured :class:`SearchProfile`, verified :class:`ApplicantFacts`, and
any already-selected posting or intelligence evidence.
"""
from __future__ import annotations

import re
from typing import Any

from jobpipe.assessment.classification import classify_job, classify_seniority
from functools import lru_cache
from jobpipe.assessment.eligibility import _countries, _states
from jobpipe.assessment.experience import extract_experience_requirements
from jobpipe.assessment.job_requirements import extract_job_requirements
from jobpipe.applicant.models import ApplicantFacts
from jobpipe.core.models import SearchProfile

# Employer restriction vocabularies are domain evidence, not applicant data.
TECHNICAL_OCCUPATION_PATTERNS: tuple[tuple[str, str], ...] = (
    ("software", r"\b(?:software|application|systems?|programming|computer)\s+(?:engineer|developer|programmer|architect)\b"),
    ("backend", r"\b(?:back[\s-]?end|server[\s-]?side|api|platform)\s+(?:engineer|developer|architect)\b"),
    ("frontend", r"\b(?:front[\s-]?end|ui|web|client)\s+(?:engineer|developer|architect)\b"),
    ("fullstack", r"\bfull[\s-]?stack\s+(?:engineer|developer|architect)\b"),
    ("data", r"\bdata\s+(?:engineer|engineering|platform|pipeline|integration|architect|analyst|scientist)\b"),
    ("ml_ai", r"\b(?:machine\s+learning|ml|ai|artificial\s+intelligence|agentic|llm|genai|generative\s+ai)\s+(?:engineer|developer|scientist|researcher|architect|specialist|automation)\b"),
    ("ai_engineering", r"\b(?:python|typescript|javascript|java|go|rust|c\+\+|software)\s+(?:engineer|developer)\b"),
    ("forward_deployed", r"\b(?:forward[\s-]?deployed|solutions?|implementation|integration|integrations|deployment|customer\s+success)\s+(?:engineer|developer|architect|specialist)\b"),
    ("agentic", r"\b(?:agent|agentic|automation|workflow)\s+(?:engineer|developer|architect|automation)\b"),
    ("ai_evaluation", r"\b(?:ai|model|llm)?\s*(?:evaluation|evals?|annotation|annotator|rater|labeling|quality)\s*(?:engineer|specialist|analyst|lead|manager|associate|trainer)?\b|\bai\s+trainer\b"),
    ("technical_support", r"\b(?:technical\s+support|support\s+engineer|help\s?desk|service\s+desk|it\s+support|technical\s+solutions)\b"),
    ("infrastructure", r"\b(?:devops|site\s+reliability|sre|infrastructure|platform|cloud|security|qa|quality\s+assurance|sdet|test\s+automation)\s*(?:engineer|developer|architect|analyst|specialist)?\b"),
    ("developer_advocate", r"\b(?:developer|devrel)\s+advocate\b"),
    ("founding_technical", r"\b(?:founding|member\s+of\s+technical\s+staff|technical\s+staff|product|build|release|integrity)\s+(?:engineer|developer|architect)\b|\b(?:quantitative|research|applied)\s+(?:researcher|scientist|engineer)\b"),
    ("unconventional_engineering", r"\b(?:engineer|developer|programmer|scientist|architect|analyst|specialist|technician|researcher)\b"),
)

NON_TECHNICAL_TITLE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("legal", r"\b(?:paralegal|legal\s+(?:assistant|counsel|intern|ops)|counsel|attorney|lawyer|litigation|compliance\s+officer)\b"),
    ("sales", r"\b(?:sales|sdr|bdr|account\s+executive|business\s+development|outbound\s+sales|partnerships?|revenue\s+operations)\b"),
    ("marketing", r"\b(?:marketing|seo|social\s+media|brand\s+(?:manager|strategist)|content\s+(?:marketer|writer)|events?\s*(?:manager|coordinator)|sponsorships?|revenue\s+marketing)\b"),
    ("finance_accounting", r"\b(?:accountant|accounting|bookkeeper|controller|financial\s+analyst|finance|payroll|tax\s+(?:analyst|specialist)|auditor)\b"),
    ("people_hr", r"\b(?:recruiter|recruiting|talent\s+(?:acquisition|partner)|human\s+resources|hiring\s+coordinator|people\s+operations|hr\s+(?:manager|partner|generalist|business|operations|director|coordinator|assistant))\b"),
    ("facilities_admin", r"\b(?:facilities|office\s+manager|administrative\s+assistant|executive\s+assistant|receptionist|front\s+desk)\b"),
    ("management_nontechnical", r"\b(?:chief\s+of\s+staff|chief\s+operating\s+officer|head\s+of\s+(?:sales|marketing|operations|people|talent|finance|legal|growth|revenue|customer\s+success)|(?:project|program|product|operations|office|community|events?|partnerships?)\s+manager|account\s+manager|business\s+analyst)\b"),
    ("healthcare_clinical", r"\b(?:nurse|physician|medical|clinical|patient|pharmacist|therapist|dentist|veterinarian)\b"),
    ("manual_industrial", r"\b(?:machine\s+operator|production\s+technician|warehouse|forklift|assembler|driver|truck\s+driver|packaging|baker|line\s+cook|janitor|custodian|packer|cleaner|data\s+entry|clerk|dispatcher|scheduler)\b"),
    ("customer_service", r"\b(?:customer\s+service\s+representative|call\s+center|contact\s+center|receptionist)\b"),
)

NON_TECHNICAL_EXEMPTION = {
    "legal": r"\b(?:software|developer|engineer|python|api|data|automation)\b",
    "finance_accounting": r"\b(?:software|developer|engineer|python|api|automation)\b",
}

DESCRIPTION_TECHNICAL_TERMS: tuple[tuple[str, str], ...] = (
    ("python", r"\bpython\b"), ("typescript", r"\btypescript\b"),
    ("javascript", r"\bjavascript\b|\bnode\.?js\b"), ("java", r"\bjava\b"),
    ("go", r"\bgolang\b|\bgo\s+(?:developer|engineer|services?)\b"),
    ("rust", r"\brust\b"), ("c++", r"\bc\+\+\b"), ("c#", r"\bc#\b"),
    ("sql", r"\bsql\b"), ("api", r"\bapis?\b|\brestful?\b"),
    ("backend", r"\bback[\s-]?end\b|\bserver[\s-]?side\b"),
    ("frontend", r"\bfront[\s-]?end\b|\breact\b|\bnext\.?js\b"),
    ("software", r"\bsoftware\s+(?:engineer|developer|development|architecture|applications?|systems?)\b"),
    ("data_pipeline", r"\b(?:data\s+(?:pipeline|pipelines|engineering|platform|integration)|etl|elt|airflow|dbt|warehouse)\b"),
    ("automation", r"\b(?:automation|workflow\s+automation|orchestration|agentic)\b"),
    ("ai_ml", r"\b(?:machine\s+learning|ml|llm|ai\s+agents?|artificial\s+intelligence|model\s+evaluation|prompt\s+engineering|inference)\b"),
    ("annotation", r"\b(?:annotation|annotating|labeling|data\s+quality|evaluation\s+rubric)\b"),
    ("integrations", r"\bintegrations?\b|\bintegrate\b"),
    ("cloud_devops", r"\b(?:aws|azure|gcp|docker|kubernetes|terraform|devops|ci/cd|linux)\b"),
    ("testing", r"\b(?:pytest|playwright|unit\s+test|integration\s+test|test\s+automation|qa)\b"),
    ("code_duty", r"\b(?:write|build|develop|implement|ship|debug|maintain|refactor|program|script)\b[^.;\n]{0,80}\b(?:(?<!no-)(?<!low-)code|software|services?|apis?|applications?|pipelines?|agents?|automation|scripts?|integrations?|models?|backend|frontend|endpoints?|programs?)\b"),
    ("quantitative_research", r"\b(?:quantitative|research|applied)\s+(?:researcher|scientist|engineer)\b"),
)

PRESTIGE_NONDEV_PHRASES = re.compile(
    r"\b(?:sales|selling|sell|quota|pipeline of customers|outreach|marketing campaigns?|seo|legal research|litigation|paralegal|recruiting|sourcing candidates)\b",
    re.I,
)

TOP_TIER_TARGETS = {
    "software_engineering", "backend_api", "python_automation", "data_engineering",
    "full_stack", "frontend", "machine_learning", "ai_research", "ai_evaluation",
    "infrastructure", "security", "data_analytics", "qa_automation",
}
RELATED_TARGETS = {"technical_support", "help_desk", "other", "unknown", "data_analytics"}

EXTRA_COUNTRIES: tuple[tuple[str, str], ...] = (
    ("EE", r"\bestonia\b|\btallinn\b"),
    ("RO", r"\bromania\b|\bbucharest\b"),
    ("IL", r"\bisrael\b|\btel\s+aviv\b"),
    ("UA", r"\bukraine\b|\bkyiv\b|\bkiev\b"),
    ("AR", r"\bargentina\b|\bbuenos\s+aires\b"),
    ("CO", r"\bcolombia\b|\bbogot[aá]\b"),
    ("CL", r"\bchile\b|\bsantiago\b"),
    ("PE", r"\bperu\b"),
    ("CR", r"\bcosta\s+rica\b"),
    ("PA", r"\bpanama\b"),
    ("UY", r"\buruguay\b"),
    ("VE", r"\bvenezuela\b"),
    ("AT", r"\baustria\b|\bvienna\b"),
    ("BE", r"\bbelgium\b|\bbrussels\b"),
    ("BG", r"\bbulgaria\b|\bsofia\b"),
    ("HR", r"\bcroatia\b|\bzagreb\b"),
    ("CY", r"\bcyprus\b"),
    ("CZ", r"\bczechia\b|\bczech\s+republic\b|\bprague\b"),
    ("DK", r"\bdenmark\b|\bcopenhagen\b"),
    ("GR", r"\bgreece\b|\bathens\b"),
    ("HU", r"\bhungary\b|\bbudapest\b"),
    ("LT", r"\blithuania\b|\bvilnius\b"),
    ("LV", r"\blatvia\b|\briga\b"),
    ("NO", r"\bnorway\b|\boslo\b"),
    ("SE", r"\bsweden\b|\bstockholm\b"),
    ("CH", r"\bswitzerland\b|\bzurich\b"),
    ("FI", r"\bfinland\b|\bhelsinki\b"),
    ("SK", r"\bslovakia\b"),
    ("SI", r"\bslovenia\b"),
    ("RS", r"\bserbia\b"),
    ("TR", r"\bturkey\b|\bistanbul\b"),
    ("ZA", r"\bsouth\s+africa\b"),
    ("AE", r"\bunited\s+arab\s+emirates\b|\bdubai\b"),
)

LICENSE_PATTERN = re.compile(
    r"\b(?:(?:valid|active|current|professional|state|practi[cs]ing|registered|nursing|medical|engineering|driver'?s?|real\s+estate|insurance|teaching)\s+){0,3}"
    r"licen[sc]e\b|\blicen[sc]ed\s+(?:attorney|lawyer|nurse|physician|engineer|cpa|registered|driver)\b|"
    r"\b(?:cpa|registered\s+nurse|active\s+rn|state\s+bar|bar\s+admission|pe\s+license)\b",
    re.I,
)
CLEARANCE_PATTERN = re.compile(
    r"\b(?:(?:active|current|required|existing|government|security)\s+){0,2}"
    r"(?:security\s+)?clearance\b|\b(?:ts|ts/sci|top\s+secret|secret)\s+clearance\b|"
    r"\bability\s+to\s+obtain\s+(?:a\s+)?(?:security\s+)?clearance\b|"
    r"\b(?:must|required\s+to)\s+(?:hold|have|obtain)\s+(?:a\s+)?(?:security\s+)?clearance\b",
    re.I,
)
ONSITE_MANDATORY_PATTERN = re.compile(
    r"\b(?:must\s+(?:work|be)\s+on[\s-]?site|on[\s-]?site\s+only|fully\s+on[\s-]?site|"
    r"in[\s-]?office\s+only|must\s+work\s+(?:in|from)\s+(?:the\s+)?office|must\s+be\s+in\s+(?:the\s+)?office|"
    r"100%\s+on[\s-]?site|required\s+to\s+be\s+on[\s-]?site|relocation\s+to\s+[^.]{0,50}\s+required|"
    r"work\s+from\s+(?:the\s+)?office\s+(?:only|required))\b",
    re.I,
)
NO_SPONSORSHIP_PATTERN = re.compile(
    r"\b(?:no\s+(?:visa\s+)?sponsorship|without\s+(?:employer\s+)?sponsorship|"
    r"cannot\s+sponsor|unable\s+to\s+sponsor|do\s+not\s+sponsor|does\s+not\s+sponsor|"
    r"not\s+able\s+to\s+sponsor|sponsorship\s+(?:is\s+)?not\s+available)\b",
    re.I,
)
SPONSORSHIP_PATTERN = re.compile(r"\bsponsor(?:ship|ing)?\b|\bvisa\s+support\b", re.I)
WORK_AUTH_PATTERN = re.compile(
    r"\b(?:work\s+authori[sz]ation|authori[sz]ed\s+to\s+work|right\s+to\s+work|"
    r"eligible\s+to\s+work|citizens?\s+only|citizenship\s+(?:required|is\s+required)|"
    r"must\s+be\s+a\s+(?:us|u\.s\.)?\s*citizen|security\s+clearance)\b",
    re.I,
)
CITIZEN_PATTERN = re.compile(r"\bcitizens?\s+only\b|\bcitizenship\s+(?:required|is\s+required)\b|\bmust\s+be\s+a\s+(?:us|u\.s\.)?\s*citizen\b|\b(?:us|u\.s\.)\s+citizen(?:ship)?\b", re.I)


def _norm(value: Any) -> str:
    """Normalize free text to lowercase words for deterministic comparisons."""
    return " ".join(re.sub(r"[^a-z0-9+#./-]+", " ", str(value or "").lower()).split())


def _fact_value(fact: Any) -> Any:
    """Return a verified fact value or None without inventing a fact."""
    return fact.value if fact is not None and getattr(fact, "verified", False) else None


@lru_cache(maxsize=8192)
def _all_countries(text: str) -> set[str]:
    """Extract country codes with the eligibility vocabulary plus extra names."""
    found = set(_countries(text or ""))
    for code, pattern in EXTRA_COUNTRIES:
        if re.search(pattern, text or "", re.I):
            found.add(code)
    # Explicit uppercase ISO-style tokens in structured geography segments.
    if re.search(r"(?:\bUS\b|\bU\.S\.)", text or ""):
        found.add("US")
    if re.search(r"\bGB\b|\bUK\b", text or ""):
        found.add("GB")
    return found


@lru_cache(maxsize=8192)
def _all_states(text: str) -> set[str]:
    """Extract US state/DC codes only from explicit full names or uppercase codes."""
    return set(_states(text or ""))


def _geo_texts(geography: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return employer-permitted and explicitly excluded geographic phrases."""
    permitted, excluded = [], []
    for key, target in (("permitted_locations", permitted), ("excluded_locations", excluded)):
        for item in geography.get(key, []) or []:
            if isinstance(item, dict):
                target.append(" ".join(str(item.get(k) or "") for k in ("value", "original")).strip())
            else:
                target.append(str(item))
    return [t for t in permitted if t.strip()], [t for t in excluded if t.strip()]


def classify_occupational_relevance(job: dict[str, Any], profile: SearchProfile | None = None,
                                    *, classification: Any = None) -> dict[str, Any]:
    """Classify occupational relevance from title, description, and configured targets.

    Args:
        job: Posting mapping containing ``title``, ``description`` and optional
            location/company fields. All posting text is untrusted evidence.
        profile: Selected search profile. Its preferred/acceptable/avoid
            families and keywords provide alignment evidence; no personal
            fields are hardcoded.

    Returns:
        A deterministic mapping with ``status`` (``relevant``, ``related``,
        ``irrelevant``, or ``unknown``), ``alignment`` (``preferred``,
        ``acceptable``, ``avoid``, ``outside_profile`` or ``unconfigured``),
        matched title/description evidence, and the canonical role family.
        This is a relevance decision only; eligibility and fit are separate.
    """
    title = str(job.get("title") or "").strip()
    description = str(job.get("description") or job.get("raw_text") or "")
    combined = f"{title}\n{description}"
    title_norm = _norm(title)
    profile = profile or SearchProfile(name="default")
    classification = classification or classify_job({"title": title, "description": description})
    family = classification.primary_role_family
    preferred = set(profile.preferred) | set(profile.target_role_families)
    acceptable = set(profile.acceptable)
    avoid = set(profile.avoid) | set(profile.excluded_role_families)
    if family in preferred:
        alignment = "preferred"
    elif family in acceptable:
        alignment = "acceptable"
    elif family in avoid:
        alignment = "avoid"
    elif preferred or acceptable or avoid:
        alignment = "outside_profile"
    else:
        alignment = "unconfigured"

    # 1. Hard non-technical title families stay irrelevant even when boilerplate
    #    mentions engineers or APIs; explicit engineering exceptions are honored.
    nontechnical = []
    technical_role_title = bool(re.search(r"\b(?:software|backend|front[\s-]?end|full[\s-]?stack|data|ml|ai|machine\s+learning|python|typescript|javascript|java|api|platform|devops|security|qa|automation|game|web|mobile|embedded|systems?|cloud|founding|technical)\s+(?:engineer|developer|programmer|architect|scientist)\b", title, re.I))
    for category, pattern in NON_TECHNICAL_TITLE_PATTERNS:
        if re.search(pattern, title, re.I):
            if category == "legal" and re.search(r"\b(?:engineer|developer|software|python|api)\b", title, re.I):
                continue
            if category == "sales" and technical_role_title and not re.search(r"\b(?:sales|outbound|account)\b", title, re.I):
                continue
            if category == "sales" and re.search(r"\bsalesforce\b", title, re.I):
                continue
            if category == "marketing" and technical_role_title:
                continue
            nontechnical.append(category)
    description_terms = sorted({label for label, pattern in DESCRIPTION_TECHNICAL_TERMS if re.search(pattern, combined, re.I)})
    code_pattern = next(pattern for label, pattern in DESCRIPTION_TECHNICAL_TERMS if label == "code_duty")
    code_duty = any(re.search(code_pattern, part, re.I) and not PRESTIGE_NONDEV_PHRASES.search(part)
                    for part in _clauses(combined))
    strong_description = len(description_terms) >= 3 and code_duty and not PRESTIGE_NONDEV_PHRASES.search(title + " " + description[:600])
    if nontechnical and not strong_description:
        return {"status": "irrelevant", "alignment": "avoid" if alignment == "avoid" else alignment,
                "role_family": family, "matched_terms": [], "evidence": [f"selected title identifies non-technical occupation category: {', '.join(sorted(set(nontechnical)))}"],
                "title": True, "description_supported": False}

    # 2. Technical title signals, including unconventional/related titles.
    matched_title = [label for label, pattern in TECHNICAL_OCCUPATION_PATTERNS[:-1] if re.search(pattern, title, re.I)]
    occupation_noun = bool(re.search(TECHNICAL_OCCUPATION_PATTERNS[-1][1], title, re.I))
    technical_title_terms = bool(re.search(r"\b(?:python|typescript|javascript|java|go|rust|c\+\+|c#|software|backend|back[\s-]?end|frontend|front[\s-]?end|full[\s-]?stack|data|ml|ai|machine\s+learning|api|platform|devops|cloud|security|qa|automation|game|web|mobile|embedded|systems?|integration|integrations|forward[\s-]?deployed|agentic)\b", title, re.I))
    if occupation_noun and technical_title_terms and "unconventional_engineering" not in matched_title:
        matched_title.append("technical_occupation_title")
    title_technical = bool(matched_title) or family in TOP_TIER_TARGETS or family in {"technical_support", "help_desk"}
    # "AI Evaluation / Annotation" titles without a standard engineer noun still qualify.
    if re.search(r"\b(?:evaluation|evals?|annotation|annotator|labeling|rater|model\s+quality)\b", title, re.I) and re.search(r"\b(?:ai|ml|model|llm|data|technical)\b", title, re.I):
        matched_title.append("ai_evaluation")
        title_technical = True
    # Data/technical contract roles with a recognized technical term are related.
    contract_technical = bool(re.search(r"\b(?:contract|contractor|freelance|hourly|part[\s-]?time)\b", combined, re.I)) and (matched_title or "data" in family)
    if title_technical:
        status = "relevant" if (matched_title or family in TOP_TIER_TARGETS or family in {"technical_support", "help_desk"}) else "related"
        # Developer advocate / generic related roles remain related rather than
        # primary target occupations when no target family matches.
        if family in {"other", "unknown"} and "developer_advocate" in matched_title:
            status = "related"
        if family in {"other", "unknown"} and "technical_support" in matched_title:
            status = "related"
        if alignment == "avoid":
            status = "irrelevant"
        evidence = [f"title matched technical occupation signal: {term}" for term in matched_title[:5]]
        if family not in {"other", "unknown"}:
            evidence.append(f"canonical role family: {family}")
        if code_duty or len(description_terms) >= 2:
            evidence.append("description provides technical work evidence: " + ", ".join(description_terms[:8]))
        if contract_technical:
            evidence.append("technical occupation is configured as contract/part-time work")
        return {"status": status, "alignment": alignment, "role_family": family,
                "matched_terms": matched_title + description_terms[:8], "evidence": list(dict.fromkeys(evidence)),
                "title": True, "description_supported": bool(description_terms), "contract_technical": contract_technical}

    # 3. Unconventional title with description-supported technical work.
    if strong_description and alignment != "avoid":
        evidence = ["unconventional title supported by posting description: " + ", ".join(description_terms[:8])]
        if occupation_noun:
            evidence.append("title contains an occupation noun without a standard technical label")
        return {"status": "relevant", "alignment": alignment, "role_family": family,
                "matched_terms": description_terms[:8], "evidence": evidence,
                "title": False, "description_supported": True, "contract_technical": contract_technical}

    # 4. A recognized technical occupation outside named targets is related when
    #    it has explicit technical evidence and is not in an avoided family.
    if (family in RELATED_TARGETS - {"other", "unknown"} or matched_title) and description_terms and alignment != "avoid":
        return {"status": "related", "alignment": alignment, "role_family": family,
                "matched_terms": matched_title + description_terms[:8],
                "evidence": ["related technical occupation with description evidence: " + ", ".join(description_terms[:8])],
                "title": bool(matched_title), "description_supported": True, "contract_technical": contract_technical}

    # 5. No reliable occupational evidence remains unknown, never promising.
    return {"status": "unknown", "alignment": alignment, "role_family": family,
            "matched_terms": description_terms[:8],
            "evidence": ["no target-occupation title or description evidence established"],
            "title": False, "description_supported": bool(description_terms)}


@lru_cache(maxsize=2048)
def _clauses(text: str) -> tuple[str, ...]:
    """Split posting text into bounded candidate sentences for restriction scans."""
    return tuple(part.strip() for part in re.split(r"[\n\r]+|(?<=[.!?])\s+", text) if part.strip())[:400]


def _extract_work_auth_requirements(job: dict[str, Any], observation: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract explicit authorization restrictions without inferring legal status."""
    description = str(job.get("description") or job.get("raw_text") or "")
    clauses = [part for part in _clauses(description) if WORK_AUTH_PATTERN.search(part) or NO_SPONSORSHIP_PATTERN.search(part)]
    geography = (observation or {}).get("geography") or {}
    items: list[dict[str, Any]] = []
    for item in geography.get("work_authorization", []) or []:
        value = str(item.get("value") or item.get("original") or "") if isinstance(item, dict) else str(item)
        if value.strip():
            items.append({"text": value.strip(), "source": "intelligence_work_authorization", "evidence": item if isinstance(item, dict) else value})
    for clause in clauses:
        # Keep the clause bounded but preserve explicit country/citizenship wording.
        items.append({"text": clause[:700], "source": "posting_description", "evidence": clause[:700]})
    return items


def _requirement_countries(text: str, job: dict[str, Any]) -> set[str]:
    """Infer a requirement country from explicit labels, not incidental prose."""
    found = _all_countries(text)
    if found:
        return found
    location = str(job.get("location") or "")
    return _all_countries(location)


def _geography_assessment(job: dict[str, Any], observation: dict[str, Any] | None,
                          applicant: ApplicantFacts, profile: SearchProfile) -> dict[str, Any]:
    """Assess explicit geographic compatibility against verified applicant residence."""
    geography = (observation or {}).get("geography") or {}
    description = str(job.get("description") or job.get("raw_text") or "")
    location = str(job.get("location") or "")
    workplace = str(geography.get("workplace_location") or location or "")
    workplace_text = " ".join(value for value in (workplace, location) if value)
    arrangement = str(geography.get("remote_arrangement") or "unknown")
    lower = f"{location} {description}".casefold()
    if arrangement == "unknown":
        if re.search(r"\bworldwide\b|work\s+from\s+anywhere|anywhere\s+in\s+the\s+world", lower):
            arrangement = "worldwide_remote"
        elif re.search(r"\bremote\b|telecommut", lower):
            arrangement = "remote_unspecified_geography"
        elif re.search(r"\bhybrid\b", lower):
            arrangement = "hybrid"
        elif re.search(r"\bon[\s-]?site\b|in[\s-]?office\b", lower):
            arrangement = "on_site"
    applicant_country = _fact_value(applicant.residence_country)
    applicant_state = _fact_value(applicant.residence_state)
    state_code = None
    if applicant_state:
        state_text = str(applicant_state).strip()
        if len(state_text) == 2 and state_text.upper() in _states(state_text.upper()):
            state_code = state_text.upper()
        else:
            matched = _states(state_text)
            state_code = next(iter(sorted(matched)), None)
    permitted, excluded = _geo_texts(geography)
    # Explicit clauses in posting text supplement producer structured geography.
    for clause in _clauses(description):
        if re.search(r"\b(?:not\s+available|excluding|except|excludes?|must\s+be\s+located\s+outside|not\s+eligible)\b", clause, re.I) and re.search(r"\b(?:located|residents?|states?|countries?|regions?|candidates?)\b", clause, re.I):
            excluded.append(clause[:500])
        if re.search(r"\b(?:must\s+be\s+(?:located|based|resident)|only\s+(?:open\s+)?to\s+(?:candidates|residents)|remote\s+(?:within|in)\s+(?:the\s+)?(?:united\s+states|us|eu|europe|canada))\b", clause, re.I):
            permitted.append(clause[:500])
    excluded_countries = set()
    excluded_states = set()
    for text in excluded:
        excluded_countries |= _all_countries(text)
        excluded_states |= _all_states(text)
    permitted_countries = set()
    permitted_states = set()
    for text in permitted:
        permitted_countries |= _all_countries(text)
        permitted_states |= _all_states(text)
    workplace_countries = _all_countries(workplace_text)
    workplace_states = _all_states(workplace_text)
    evidence: list[str] = []
    # 1. Explicit exclusions against verified applicant residence are hard blocks.
    if applicant_country and applicant_country in excluded_countries:
        return {"status": "ineligible", "legacy_status": "explicitly_ineligible", "remote_arrangement": arrangement,
                "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                "applicant_residence_state": state_code, "evidence": [f"Posting explicitly excludes applicant country {applicant_country}"],
                "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
    if state_code and state_code in excluded_states:
        return {"status": "ineligible", "legacy_status": "explicitly_ineligible", "remote_arrangement": arrangement,
                "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                "applicant_residence_state": state_code, "evidence": [f"Posting explicitly excludes applicant state {state_code}"],
                "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
    # 2. Explicit permitted lists require a positive match; unknown residence stays unknown.
    if permitted_states:
        if state_code and state_code in permitted_states:
            evidence.append(f"Applicant state {state_code} is explicitly permitted")
        elif state_code:
            return {"status": "ineligible", "legacy_status": "explicitly_ineligible", "remote_arrangement": arrangement,
                    "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                    "applicant_residence_state": state_code, "evidence": [f"Applicant state {state_code} is outside explicitly permitted states/states list"],
                    "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
        else:
            evidence.append("State-specific permitted locations require verified applicant residence state")
    if permitted_countries:
        if applicant_country and applicant_country in permitted_countries:
            evidence.append(f"Applicant country {applicant_country} is explicitly permitted")
        elif applicant_country:
            return {"status": "ineligible", "legacy_status": "explicitly_ineligible", "remote_arrangement": arrangement,
                    "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                    "applicant_residence_state": state_code, "evidence": [f"Applicant country {applicant_country} is outside explicitly permitted countries"],
                    "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
        else:
            evidence.append("Country-specific permitted locations require verified applicant residence country")
    if permitted and not evidence:
        evidence.append("Posting states permitted locations but no verified applicant residence matches them")
    if evidence and (not permitted or any("explicitly permitted" in item for item in evidence)):
        return {"status": "eligible", "legacy_status": "eligible_geography_evidence", "remote_arrangement": arrangement,
                "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                "applicant_residence_state": state_code, "evidence": evidence,
                "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
    # 3. Worldwide remote wording is never conclusive proof of eligibility.
    if arrangement == "worldwide_remote":
        evidence.append("Worldwide remote wording does not by itself establish applicant eligibility")
        if applicant_country:
            evidence.append(f"Verified applicant residence country: {applicant_country}")
        return {"status": "unknown", "legacy_status": "eligibility_uncertain", "remote_arrangement": arrangement,
                "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                "applicant_residence_state": state_code, "evidence": evidence,
                "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
    # 4. Explicit workplace country/state match or conflict against verified residence.
    if workplace_countries:
        if not applicant_country:
            evidence.append("Applicant residence country is unverified; geographic compatibility cannot be established")
            return {"status": "unknown", "legacy_status": "eligibility_uncertain", "remote_arrangement": arrangement,
                    "workplace_location": workplace or None, "applicant_residence_country": None,
                    "applicant_residence_state": state_code, "evidence": evidence,
                    "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
        if applicant_country in workplace_countries:
            if workplace_states and state_code and state_code not in workplace_states:
                return {"status": "ineligible", "legacy_status": "explicitly_ineligible", "remote_arrangement": arrangement,
                        "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                        "applicant_residence_state": state_code, "evidence": [f"Applicant state {state_code} is outside stated workplace state(s)"],
                        "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
            if arrangement in {"hybrid", "on_site"} and not _fact_value(applicant.commute_locations):
                evidence.append(f"Workplace country {applicant_country} matches, but onsite/hybrid attendance or relocation is unverified")
                return {"status": "unknown", "legacy_status": "eligibility_uncertain", "remote_arrangement": arrangement,
                        "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                        "applicant_residence_state": state_code, "evidence": evidence,
                        "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
            evidence.append(f"Verified applicant country {applicant_country} matches stated workplace geography {sorted(workplace_countries)}")
            return {"status": "eligible", "legacy_status": "eligible_geography_evidence", "remote_arrangement": arrangement,
                    "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                    "applicant_residence_state": state_code, "evidence": evidence,
                    "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
        # Different country: explicit relocation evidence leaves review, otherwise
        # non-remote or country/region-restricted remote rules conflict.
        relocation = bool(geography.get("relocation"))
        if relocation or arrangement in {"remote_unspecified_geography", "worldwide_remote"}:
            evidence.append(f"Applicant country {applicant_country} differs from stated workplace {sorted(workplace_countries)}; remote/relocation applicability needs review")
            return {"status": "unknown", "legacy_status": "eligibility_uncertain", "remote_arrangement": arrangement,
                    "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                    "applicant_residence_state": state_code, "evidence": evidence,
                    "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
        return {"status": "ineligible", "legacy_status": "explicitly_ineligible", "remote_arrangement": arrangement,
                "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
                "applicant_residence_state": state_code, "evidence": [f"Verified applicant country {applicant_country} is outside stated workplace geography {sorted(workplace_countries)}"],
                "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}
    # 5. No explicit geography: unknown, never assumed eligible from missing data.
    if not applicant_country:
        evidence.append("Applicant residence country is unverified")
    evidence.append("No explicit permitted/excluded geography establishes applicant geographic eligibility")
    return {"status": "unknown", "legacy_status": "eligibility_uncertain", "remote_arrangement": arrangement,
            "workplace_location": workplace or None, "applicant_residence_country": applicant_country,
            "applicant_residence_state": state_code, "evidence": evidence,
            "excluded_locations": excluded, "permitted_locations": permitted, "workplace_countries": sorted(workplace_countries)}


def assess_hard_eligibility(job: dict[str, Any], applicant: ApplicantFacts,
                            profile: SearchProfile, *, raw: dict[str, Any] | None = None,
                            observation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Assess only hard eligibility restrictions, keeping preferences separate.

    Args:
        job: Canonical/discovery job mapping (title, description, location, etc.).
        applicant: Verified applicant facts.
        profile: Search profile used for explicit work-style constraints.
        raw: Optional legacy/canonical profile metadata (conflicts, constraints).
        observation: Optional current intelligence observation with structured
            geography and work-authorization evidence.

    Returns:
        ``status`` one of ``eligible``, ``ineligible``, ``unknown``, or
        ``conflicting``; per-category checks with evidence; and a deterministic
        list of blockers/unknowns. Missing facts remain unknown and never become
        false or ineligible. No preference score is used as a hard block.
    """
    raw = raw or {}
    description = str(job.get("description") or job.get("raw_text") or "")
    title = str(job.get("title") or "")
    checks: list[dict[str, Any]] = []
    conflicts = set(raw.get("conflicting_keys", []))

    # 1. Geography is an independent explicit restriction.
    geography = _geography_assessment(job, observation, applicant, profile)
    geo_status = geography["status"]
    checks.append({"kind": "geographic_restriction", "status": geo_status,
                   "evidence": geography["evidence"], "details": geography,
                   "hard": True})
    if geo_status == "conflicting":
        conflicts.add("residence")

    # 2. Explicit work authorization, sponsorship, and citizenship clauses.
    auth_requirements = _extract_work_auth_requirements(job, observation)
    auth_text = " ".join(item["text"] for item in auth_requirements)
    auth_country_text = auth_text + " " + str(job.get("location") or "")
    authorization_by_country = {
        item.country: item for item in getattr(applicant, "work_authorizations", [])
        if getattr(item, "verified", False)
    }
    citizenship = _fact_value(getattr(applicant, "citizenship_countries", None))
    if auth_requirements or _all_countries(str(job.get("location") or "")):
        req_countries = _all_countries(auth_text)
        if not req_countries:
            req_countries = _all_countries(str(job.get("location") or ""))
        # If no explicit requirement exists, only evaluate a single stated work country.
        explicit_auth = bool(WORK_AUTH_PATTERN.search(auth_text) or NO_SPONSORSHIP_PATTERN.search(auth_text))
        if explicit_auth or len(req_countries) == 1:
            if not req_countries:
                checks.append({"kind": "work_authorization", "status": "unknown",
                               "evidence": [auth_text[:500] or "Work-authorization restriction lacks an identified country"],
                               "hard": True})
            for country in sorted(req_countries):
                if any(key.startswith("work_authorization.") for key in conflicts):
                    status, evidence = "conflicting", ["Applicant work-authorization facts conflict"]
                elif NO_SPONSORSHIP_PATTERN.search(auth_text) or NO_SPONSORSHIP_PATTERN.search(description):
                    auth = authorization_by_country.get(country)
                    if auth is None:
                        status, evidence = "unknown", [f"Verified work authorization for {country} is required by a no-sponsorship clause"]
                    elif auth.authorized is False:
                        status, evidence = "ineligible", [f"Verified applicant is not authorized to work in {country}; posting offers no sponsorship"]
                    elif auth.sponsorship_required is None:
                        status, evidence = "unknown", [f"Verified sponsorship requirement for {country} is unknown"]
                    elif auth.sponsorship_required is True:
                        status, evidence = "ineligible", [f"Applicant requires sponsorship in {country} while posting states no sponsorship"]
                    else:
                        status, evidence = "eligible", [f"Verified applicant authorization in {country} requires no sponsorship"]
                elif CITIZEN_PATTERN.search(auth_text):
                    if citizenship is None:
                        status, evidence = "unknown", [f"Posting requires citizenship in {country}; verified citizenship is unset"]
                    elif country in citizenship:
                        status, evidence = "eligible", [f"Verified applicant citizenship includes {country}"]
                    else:
                        status, evidence = "ineligible", [f"Verified applicant citizenship {citizenship} does not meet explicit {country} citizenship requirement"]
                else:
                    auth = authorization_by_country.get(country)
                    if auth is None:
                        status, evidence = "unknown", [f"No verified work authorization for {country} is recorded"]
                    elif auth.authorized is False:
                        status, evidence = "ineligible", [f"Verified applicant is not authorized to work in {country}"]
                    elif auth.authorized is None:
                        status, evidence = "unknown", [f"Verified work authorization status for {country} is unknown"]
                    else:
                        status, evidence = "eligible", [f"Verified applicant is authorized to work in {country}"]
                checks.append({"kind": "work_authorization", "status": status, "country": country,
                               "evidence": evidence, "requirement_excerpt": auth_text[:500] or None, "hard": True})

    # 3. Mandatory professional licenses.
    license_matches = [m.group(0).strip() for m in LICENSE_PATTERN.finditer(description)]
    if license_matches and not re.search(r"\b(?:preferred|nice\s+to\s+have|bonus)\b[^.\n]{0,60}licen[sc]e", description, re.I):
        credentials = _fact_value(getattr(applicant, "credentials", None)) or []
        joined = " ".join(str(item) for item in credentials).lower()
        matched = [item for item in license_matches if any(token in joined for token in re.findall(r"[a-z]{3,}", item.lower()))]
        checks.append({"kind": "professional_license",
                       "status": "eligible" if matched else "unknown",
                       "evidence": [f"Posting states license requirement: {item[:160]}" for item in license_matches[:3]],
                       "verified_credentials": sorted(str(item) for item in credentials) if credentials else [],
                       "hard": True})

    # 4. Explicit security clearance requirements (preferred is not hard).
    clearance_matches = [m.group(0).strip() for m in CLEARANCE_PATTERN.finditer(description)]
    if clearance_matches and not re.search(r"\b(?:preferred|nice\s+to\s+have|not\s+required|no\s+clearance)\b[^.\n]{0,60}clearance", description, re.I):
        credentials = _fact_value(getattr(applicant, "credentials", None)) or []
        holds = any(re.search(r"clearance|ts/sci|secret", str(item), re.I) for item in credentials)
        checks.append({"kind": "security_clearance", "status": "eligible" if holds else "unknown",
                       "evidence": [f"Posting requires security clearance: {item[:160]}" for item in clearance_matches[:3]],
                       "hard": True})

    # 5. Mandatory on-site arrangements versus configured applicant constraints.
    arrangement = (observation or {}).get("geography", {}).get("remote_arrangement") or "unknown"
    remote_evidence = bool(re.search(r"\b(?:remote|worldwide|work\s+from\s+home|telecommut\w*|100%\s+remote)\b", f"{title} {description[:1200]}", re.I))
    mandatory_onsite = bool(ONSITE_MANDATORY_PATTERN.search(description) or
                            (arrangement == "on_site" and not remote_evidence))
    if mandatory_onsite and arrangement == "worldwide_remote" and remote_evidence:
        mandatory_onsite = False
    if mandatory_onsite:
        styles = {str(value).strip().casefold() for value in profile.preferred_work_styles if value}
        allows_onsite = bool(styles & {"onsite", "on-site", "office", "in-office"}) or not styles
        commute = _fact_value(applicant.commute_locations)
        if not allows_onsite and styles & {"remote", "hybrid"}:
            status = "ineligible"
            evidence = [f"Mandatory on-site arrangement is incompatible with configured work-style constraints {sorted(styles)}"]
        elif commute and re.search(r"\b(?:on[\s-]?site|office|relocation\s+required)\b", description, re.I):
            status = "eligible"
            evidence = ["Verified applicant commute location is available for on-site attendance"]
        else:
            status = "unknown"
            evidence = ["Mandatory on-site attendance or relocation is not verified"]
        checks.append({"kind": "mandatory_onsite", "status": status, "evidence": evidence,
                       "hard": True})

    # 6. Explicit student enrollment constraints.
    enrollment_clauses = [part for part in _clauses(description)
                          if re.search(r"(?:must|required|require|eligible|currently).{0,60}(?:enroll|university|student|graduat)|(?:enroll|graduat).{0,60}(?:must|required)", part, re.I)]
    if re.search(r"\b(?:intern|internship|co-op)\b", title, re.I) or enrollment_clauses:
        enrolled = _fact_value(getattr(applicant, "enrolled", None))
        checks.append({"kind": "student_enrollment",
                       "status": "ineligible" if enrolled is False else "eligible" if enrolled is True and enrollment_clauses else "unknown",
                       "evidence": [f"Posting: {part[:220]}" for part in enrollment_clauses[:2]] or ["Internship/co-op title requires student eligibility review"],
                       "hard": True})

    # 7. Applicant dealbreakers and restricted employment types are explicit constraints.
    constraints = raw.get("constraints") or {}
    dealbreakers = [str(item) for item in constraints.get("dealbreakers", []) if str(item).strip()]
    type_text = f"{title} {job.get('employment_type') or ''} {description}".casefold()
    matched_dealbreaker = next((item for item in dealbreakers if item.casefold() in type_text), None)
    if matched_dealbreaker:
        checks.append({"kind": "employment_constraint", "status": "ineligible",
                       "evidence": [f"Posting matches explicit applicant dealbreaker: {matched_dealbreaker}"], "hard": True})

    # 8. Aggregate: proved restriction dominates; unresolved evidence stays unknown.
    statuses = {check["kind"]: check["status"] for check in checks}
    if "ineligible" in statuses.values():
        status = "ineligible"
    elif "conflicting" in statuses.values() or conflicts & {"residence", "work_authorization"}:
        status = "conflicting"
    elif "unknown" in statuses.values() or any(check["status"] not in {"eligible"} for check in checks):
        status = "unknown"
    else:
        status = "eligible"
    blockers = [check for check in checks if check["status"] == "ineligible"]
    unknowns = [check for check in checks if check["status"] in {"unknown", "conflicting"}]
    supports = [check for check in checks if check["status"] == "eligible"]
    return {"status": status, "checks": checks, "blockers": blockers, "unknowns": unknowns,
            "supports": supports, "geography": geography,
            "hard_requirements_found": len(checks),
            "preference_conflicts_excluded": ["seniority", "years_experience", "education", "languages", "preferred_qualifications"]}


def build_competitive_factors(job: dict[str, Any], profile: SearchProfile, applicant: ApplicantFacts,
                              *, fit_score: int | None, fit_notes: list[str] | None = None,
                              skills: list[str] | None = None,
                              raw: dict[str, Any] | None = None,
                              job_facts: Any = None, classification: Any = None,
                              experience: list[Any] | None = None) -> dict[str, Any]:
    """Explain competitive advantages/disadvantages without making them hard gates.

    Args:
        job: Posting mapping. Requirements are extracted deterministically.
        profile: Selected search profile (preferences/goal/weights).
        applicant: Verified applicant facts (experience/education/credentials).
        fit_score: Already-computed canonical fit score; never recomputed here.
        fit_notes: Canonical scorer reasons (already include learned weights once).
        skills: Applicant skill/technology labels from the canonical or legacy
            applicant projection; explanatory matching only.
        raw: Optional profile metadata for conflicts.

    Returns:
        Canonical score, band, notes, and independent factor evidence. Preferred
        qualifications and missing competitive evidence never establish hard
        ineligibility.
    """
    raw = raw or {}
    description = str(job.get("description") or job.get("raw_text") or "")
    if job_facts is None:
        from jobpipe.assessment.facts import extract_job_facts
        job_facts = extract_job_facts(job)
    requirements = type("_Requirements", (), {
        "required_skills": list(getattr(job_facts, "skills_required", []) or []),
        "preferred_skills": list(getattr(job_facts, "skills_preferred", []) or []),
    })()
    experience = experience if experience is not None else extract_experience_requirements(description)
    title = str(job.get("title") or "")
    conflicts = set(raw.get("conflicting_keys", []))
    skills = [str(item) for item in (skills or []) if str(item).strip()]
    profile_terms = [str(item) for item in [*profile.positive_keywords, *profile.preferred, *profile.acceptable] if str(item).strip()]
    # Explicit programming-language / technology matching.
    verified_years = _fact_value(getattr(applicant, "professional_experience_years", None))
    areafacts = {key.replace("_", " "): _fact_value(value)
                 for key, value in (getattr(applicant, "experience_by_area", {}) or {}).items()}
    exp_factors = []
    for req in experience:
        bound_text = req.evidence
        factor = {"evidence": bound_text, "kind": "preferred" if req.preferred else "mandatory",
                  "minimum_years": req.minimum, "maximum_years": req.maximum,
                  "ambiguous": bool(req.ambiguous), "status": "unknown", "explanation": None}
        if req.preferred:
            factor["status"] = "preferred_only"
            factor["explanation"] = "Preferred qualification is not a hard eligibility requirement"
            exp_factors.append(factor)
            continue
        if req.ambiguous:
            factor["explanation"] = "Experience range/alternative is ambiguous; review is required"
        elif verified_years is not None and req.minimum is not None and verified_years < req.minimum:
            factor["status"] = "below_minimum"
            factor["explanation"] = f"Verified professional experience {verified_years} years is below the stated minimum {req.minimum}"
        elif verified_years is not None and req.minimum is not None and verified_years >= req.minimum:
            factor["status"] = "met"
            factor["explanation"] = f"Verified professional experience {verified_years} years meets the stated minimum {req.minimum}"
        elif verified_years is None:
            factor["explanation"] = "Verified professional experience years are unknown; do not infer from projects"
        exp_factors.append(factor)
    # Explicit programming-language / technology matching.
    matched_technologies = []
    unmatched_technologies = []
    all_req_terms = list(dict.fromkeys([*requirements.required_skills, *requirements.preferred_skills]))
    # Include common language/technology terms even when section extraction misses them.
    vocab = ["python", "typescript", "javascript", "sql", "react", "next.js", "node.js", "java", "go", "rust", "c++", "c#", "api", "docker", "kubernetes", "aws", "terraform", "linux", "playwright", "pytest", "airflow", "spark", "dbt", "llm", "machine learning", "evals"]
    for term in vocab:
        if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", description, re.I):
            all_req_terms.append(term)
    all_req_terms = list(dict.fromkeys(all_req_terms))
    for term in all_req_terms:
        if any(term.casefold() in existing.casefold() or existing.casefold() in term.casefold() for existing in skills):
            matched_technologies.append(term)
        elif term in requirements.required_skills or term in profile_terms:
            unmatched_technologies.append(term)
    preferred_terms = list(dict.fromkeys(requirements.preferred_skills))
    preferred_matched = [term for term in preferred_terms if term in matched_technologies]
    preferred_missing = [term for term in preferred_terms if term not in matched_technologies]
    seniority_from_facts, seniority_evidence = classify_seniority(title)
    if classification is None:
        classification = classify_job(job)
    explicit_seniority = str(job.get("canonical_seniority") or job.get("seniority") or seniority_from_facts)
    if explicit_seniority == "unknown":
        explicit_seniority = seniority_from_facts
    preferred_levels = {str(item).casefold() for item in profile.preferred_role_levels if item}
    excluded_levels = {str(item).casefold() for item in profile.excluded_levels if item}
    if explicit_seniority.casefold() in excluded_levels:
        seniority_status = "competitive_disadvantage"
    elif explicit_seniority.casefold() in preferred_levels:
        seniority_status = "aligned"
    elif explicit_seniority == "unknown":
        seniority_status = "unknown"
    else:
        seniority_status = "outside_preferred_range"
    education_requirements = [part for part in _clauses(description) if re.search(r"\b(?:bachelor|master|phd|degree|diploma|bootcamp)\b", part, re.I) and re.search(r"\b(?:required|must|preferred|or equivalent|minimum)\b", part, re.I)]
    credentials = [str(item) for item in (_fact_value(getattr(applicant, "credentials", None)) or [])]
    education_factors = [{"evidence": part[:240], "preferred": bool(re.search(r"\bpreferred\b", part, re.I)),
                          "status": "met" if credentials and re.search(r"bachelor|master|degree|credential", " ".join(credentials), re.I) else "unknown"}
                         for part in education_requirements[:4]]
    project_matches = []
    for term in matched_technologies:
        if term.casefold() in " ".join(skills).casefold():
            project_matches.append(term)
    if "candidate_projects" in raw and isinstance(raw["candidate_projects"], list):
        project_matches = list(dict.fromkeys(project_matches + [str(p) for p in raw["candidate_projects"] if p]))
    if fit_score is None:
        band = "not_assessed"
    elif fit_score >= 80:
        band = "strong_potential_fit"
    elif fit_score >= 60:
        band = "reasonable_potential_fit"
    elif fit_score >= 40:
        band = "stretch_opportunity"
    else:
        band = "low_fit"
    return {
        "method": "canonical_jobpipe_scorer", "score": fit_score, "band": band,
        "notes": list(fit_notes or []), "factors": {
            "years_experience": {"status": "competitive_only", "requirements": exp_factors,
                                 "verified_professional_years": verified_years, "verified_area_years": areafacts},
            "programming_languages_and_technologies": {
                "matched": sorted(dict.fromkeys(matched_technologies)),
                "unmatched_or_unknown": sorted(dict.fromkeys(unmatched_technologies)),
                "required_skills": requirements.required_skills, "preferred_skills": preferred_terms},
            "technical_domain": {"primary_role_family": classification.primary_role_family,
                                 "profile_preferred": list(profile.preferred), "profile_acceptable": list(profile.acceptable),
                                 "profile_avoid": list(profile.avoid)},
            "seniority": {"posting_seniority": explicit_seniority, "preferred_levels": sorted(preferred_levels),
                          "excluded_levels": sorted(excluded_levels), "status": seniority_status,
                          "evidence": seniority_evidence},
            "education": {"requirements": education_factors, "verified_credentials": credentials},
            "project_experience": {"matched_terms": sorted(dict.fromkeys(project_matches)),
                                   "basis": "applicant skills/projects evidence only"},
            "preferred_qualifications": {"matched": preferred_matched, "unmatched": preferred_missing,
                                         "blocking": False,
                                         "note": "Preferred qualifications are competitive signals and never automatic rejection"},
        },
        "preference_conflicts": {
            "excluded_seniority": explicit_seniority.casefold() in excluded_levels,
            "missing_required_skills_for_fit": sorted(unmatched_technologies),
            "ambiguous_or_missing_experience": any(item["status"] == "unknown" for item in exp_factors),
            "conflicting_applicant_facts": sorted(conflicts),
        },
    }


def build_evidence_completeness(record: dict[str, Any] | None, observation: dict[str, Any] | None,
                                *, classification: str | None = None,
                                destination_verified: bool = False,
                                availability_verified: bool = False) -> dict[str, Any]:
    """Summarize required evidence presence without a single opaque score.

    Args:
        record: Structured employment record mapping or None.
        observation: Current intelligence observation mapping or None.
        classification: Resulting review classification, if known.
        destination_verified: Whether a human-reviewed supported route exists.
        availability_verified: Whether fresh independent/A​​TS open evidence exists.

    Returns:
        ``status`` (``complete``, ``partial``, or ``missing``), present/missing
        evidence labels, and required-evidence booleans. Missing critical fields
        make a record insufficient evidence rather than promising.
    """
    present: list[str] = []
    missing: list[str] = []
    values = (record or {}).get("values") or {}
    source = (record or {}).get("source") or {}
    if record is not None:
        present.append("producer_record_identity")
    else:
        missing.append("producer_record_identity")
    if record and record.get("validation") == "valid":
        present.append("schema_valid")
    else:
        missing.append("schema_valid")
    if record and record.get("assessment") == "individual":
        present.append("individual_posting_assessment")
    else:
        missing.append("individual_posting_assessment")
    for field in ("employer", "title", "description"):
        if str(values.get(field) or "").strip():
            present.append(field)
        else:
            missing.append(field)
    if source.get("source_url") and source.get("document_id"):
        present.append("source_provenance")
    else:
        missing.append("source_provenance")
    if record and record.get("evidence"):
        present.append("field_evidence")
    else:
        missing.append("field_evidence")
    if observation is not None:
        present.append("intelligence_observation")
        geography = observation.get("geography") or {}
        if any(geography.get(key) for key in ("workplace_location", "permitted_locations", "excluded_locations", "work_authorization", "timezone_restrictions", "remote_arrangement")):
            present.append("geography_evidence")
        else:
            missing.append("geography_evidence")
        temporal = observation.get("temporal") or {}
        if any(temporal.get(key) for key in ("deadline", "expiration", "closure")):
            present.append("temporal_availability_evidence")
        else:
            missing.append("deadline_or_expiration_evidence")
        destinations = observation.get("application_destinations") or []
        if destinations:
            present.append("application_destination_candidates")
        else:
            missing.append("application_destination_candidates")
        if (observation.get("availability") or {}).get("status") not in (None, "unknown"):
            present.append("producer_availability_observation")
        else:
            missing.append("producer_availability_observation")
    else:
        missing.extend(["intelligence_observation", "geography_evidence", "deadline_or_expiration_evidence", "application_destination_candidates"])
    if availability_verified:
        present.append("independent_current_availability_evidence")
    else:
        missing.append("independent_current_availability_evidence")
    if destination_verified:
        present.append("human_reviewed_application_destination")
    else:
        missing.append("human_reviewed_application_destination")
    critical_missing = [item for item in ("producer_record_identity", "schema_valid", "individual_posting_assessment", "employer", "title", "description", "source_provenance") if item in missing]
    if critical_missing:
        status = "missing"
    elif any(item in missing for item in ("intelligence_observation", "field_evidence", "geography_evidence")):
        status = "partial"
    else:
        status = "complete" if not missing else "partial"
    return {"status": status, "present": sorted(dict.fromkeys(present)),
            "missing": sorted(dict.fromkeys(missing)), "critical_missing": critical_missing,
            "core_evidence_sufficient": not critical_missing and observation is not None,
            "classification": classification}
