"""Job requirement extraction contracts and heuristics.

Module responsibility
---------------------
Turn a raw job posting (mapping or attribute-bearing object) into a stable
``JobRequirements`` contract, then derive resume-tailoring and fit-summary
views for a candidate profile. Extraction is deterministic and text-based; it
does not call external services or mutate its inputs.

Public interfaces
-----------------
* ``extract_job_requirements(job) -> JobRequirements``
* ``build_resume_tailoring(job, profile) -> ResumeTailoring``
* ``build_fit_summary(job, profile) -> FitSummary``

Data contracts
--------------
Jobs may be ``dict``s or objects exposing ``title``, ``company``, ``location``,
``description``, and ``raw_text``. Missing attributes/keys are treated as
empty strings. A dict may also carry ``canonical_seniority``, which overrides
inferred seniority when it is a non-empty value other than ``'unknown'``.
Profiles expose ``summary``, ``skills`` (list or mapping of lists),
``projects`` (dicts or objects), ``education`` (strings or objects with
``school``/``degree``/``dates``), and optional ``verified``. Returned
dataclasses are frozen containers; extracted skill and responsibility lists
are normalized with ``normalize_text`` and deduplicated case-insensitively
while preserving first-seen order, whereas profile-derived skill lists retain
their original spelling.

Units and assumptions
---------------------
The module is unitless except for ``experience`` (a list of structured
experience entries produced by ``experience_dicts``) and ``experience_min_years``
passed to seniority classification when available from extracted facts.
Heuristics assume English postings: section headings are recognized by cue
phrases, skills by the alias table in ``jobpipe.facts``, and responsibilities
by either explicit sections or action verbs. Scores are ordinal point totals
(not probabilities), so only thresholds and relative ordering are meaningful.

Error behavior
--------------
Missing/empty inputs degrade to empty lists or ``'unknown'`` seniority rather
than raising. Helpers expect well-formed mappings/objects but coerce absent
attributes via ``getattr``/``dict.get``. Callers should expect no exceptions
for partial job/profile data; the only implicit failure mode is silently
leaving a field empty when text cannot be interpreted.

Important extraction decisions
------------------------------
* When explicit ``required``/``preferred`` qualification sections exist,
  skill mentions are classified only within their source section; otherwise
  the full posting is scanned as required and preferred skills stay empty.
* Section markers are checked in preferred -> required -> responsibilities
  order so ``"Preferred Qualifications"`` is not swallowed by the generic
  ``"qualifications"`` cue, and only short heading-like lines count.
* Explicit section items are merged with alias-based skill hits.
* ``canonical_seniority`` on a job dict is authoritative over classifier output.
* Risk and seniority concerns are advisory annotations, not scoring inputs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from jobpipe.assessment.facts import classify_seniority, extract_job_facts
from jobpipe.assessment.score import score_risk
from jobpipe.core.utils import normalize_text
from jobpipe.assessment.experience import experience_dicts


@dataclass(frozen=True)
class JobRequirements:
    """Parsed requirements for one job posting.

    ``required_skills`` and ``preferred_skills`` contain normalized,
    deduplicated skill/qualification labels. ``responsibilities`` holds
    normalized duty lines. ``seniority`` is an inferred or persisted label
    (``'unknown'`` when unavailable). ``concerns`` lists advisory warnings,
    and ``experience`` contains structured experience entries.
    """

    required_skills: list[str] = field(default_factory=list)
    preferred_skills: list[str] = field(default_factory=list)
    responsibilities: list[str] = field(default_factory=list)
    seniority: str = 'unknown'
    concerns: list[str] = field(default_factory=list)
    experience: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ResumeTailoring:
    """Profile excerpts selected for a specific job.

    ``summary`` is the (possibly role-emphasized) profile summary;
    ``selected_skills`` and ``selected_projects`` are relevance-ranked subsets;
    ``education`` is copied verbatim from the profile; ``emphasis`` is a list
    of human-readable guidance phrases.
    """

    summary: str
    selected_skills: list[str]
    selected_projects: list[dict[str, Any]]
    education: list[str]
    emphasis: list[str]


@dataclass(frozen=True)
class FitSummary:
    """Comparison of extracted job requirements against a profile.

    ``matched_requirements`` and ``missing_requirements`` contain prefixed
    explanation strings; preferred skills only contribute matches. ``concerns``
    combines requirement-extraction warnings with an empty-extraction warning.
    ``suggested_emphasis`` contains normalized guidance phrases.
    """

    matched_requirements: list[str]
    missing_requirements: list[str]
    concerns: list[str]
    suggested_emphasis: list[str]


def extract_job_requirements(job: Any) -> JobRequirements:
    """Extract normalized requirements from a job posting.

    Accepts a mapping or attribute object as described in the module contract.
    Returns a ``JobRequirements`` with section-scoped skills, responsibilities,
    seniority (honoring ``canonical_seniority``), advisory concerns, and parsed
    experience entries. Never raises for missing fields; empty text yields
    empty collections and ``'unknown'`` seniority.
    """
    # 1. Flatten the posting into stripped, non-empty lines for heading parsing.
    text = _job_text(job)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # 2. Collect explicit section bodies once so skill mentions remain scoped.
    required_items = _find_section_items(lines, 'required')
    preferred_items = _find_section_items(lines, 'preferred')
    has_qualification_sections = any(_section_marker(line) in {'required', 'preferred'} for line in lines)
    if has_qualification_sections:
        # Classify skill mentions within their source section. Scanning the whole
        # description twice made every mentioned skill appear both required and
        # preferred, which erased an important evidence distinction.
        required_hits = _skill_hits(' '.join(required_items), preferred=False)
        preferred_hits = _skill_hits(' '.join(preferred_items), preferred=True)
    else:
        # Without qualification headings, treat alias hits over the full text
        # as required; there is no reliable basis for preferred classification.
        required_hits = _skill_hits(text, preferred=False)
        preferred_hits = []
    # 3. Merge explicit section text with alias hits, then dedupe/normalize.
    required_skills = _dedupe(_merge_lists(required_items + required_hits))
    preferred_skills = _dedupe(_merge_lists(preferred_items + preferred_hits))
    responsibilities = _dedupe(_extract_responsibilities(lines, text))
    # 4. Classify seniority, allowing a persisted dict override to win.
    facts = extract_job_facts(job)
    seniority, seniority_notes = classify_seniority(job, experience_min_years=facts.experience_min_years)
    if isinstance(job, dict):
        canonical = job.get('canonical_seniority')
        if canonical and canonical != 'unknown':
            seniority, seniority_notes = canonical, ['persisted canonical seniority']
    # 5. Derive advisory concerns and structured experience, then assemble.
    concerns = _build_concerns(job, text, responsibilities, seniority, seniority_notes)
    return JobRequirements(
        required_skills=required_skills,
        preferred_skills=preferred_skills,
        responsibilities=responsibilities,
        seniority=seniority,
        concerns=concerns,
        experience=experience_dicts(text),
    )


def build_resume_tailoring(job: Any, profile: Any) -> ResumeTailoring:
    """Select profile content and emphasis for a target job.

    Re-runs requirement extraction, appends up to three emphasis terms to the
    normalized profile summary, ranks skills and projects, and copies
    education. If no summary exists, verified profiles get an empty summary
    while unverified profiles get a generic fallback sentence.
    """
    requirements = extract_job_requirements(job)
    job_text = _job_text(job)
    summary = normalize_text(getattr(profile, 'summary', '') or '')
    emphasis_terms = _emphasis_terms(requirements)
    # 1. Add a short role-directed sentence to the profile summary if useful.
    if emphasis_terms:
        summary = normalize_text(f"{summary} For this role, emphasize {_join_phrases(emphasis_terms[:3])}.")

    # 2. Rank skills/projects by overlap with the posting and requirements.
    selected_skills = _select_skills(getattr(profile, 'skills', []), job_text, requirements)
    selected_projects = _select_projects(getattr(profile, 'projects', []), job_text, requirements)
    education = list(getattr(profile, 'education', []))
    emphasis = _build_emphasis(selected_skills, selected_projects, requirements)
    return ResumeTailoring(
        summary=summary or ('' if getattr(profile, 'verified', False) else 'Project-focused technical problem solver.'),
        selected_skills=selected_skills,
        selected_projects=selected_projects,
        education=education,
        emphasis=emphasis,
    )


def build_fit_summary(job: Any, profile: Any) -> FitSummary:
    """Compare profile evidence against extracted job requirements.

    Builds a lowercased profile text blob and checks each required skill
    (matched or missing), preferred skill (matched only), and up to six
    responsibilities. Returns deduplicated concerns and suggested emphasis;
    if no explicit requirements were extracted, adds a low-evidence concern.
    """
    requirements = extract_job_requirements(job)
    job_text = _job_text(job)
    profile_blob = _profile_blob(profile)
    matched: list[str] = []
    missing: list[str] = []

    # 1. Required skills must resolve to matches or explicit gaps.
    for skill in requirements.required_skills:
        if _matches(profile_blob, skill):
            matched.append(f'Required skill matched: {skill}')
        else:
            missing.append(f'Required skill missing: {skill}')

    # 2. Preferred skills can only add matches; absence is not reported missing.
    for skill in requirements.preferred_skills:
        if _matches(profile_blob, skill):
            matched.append(f'Preferred skill matched: {skill}')

    # 3. Check only the first six responsibilities to keep the summary concise.
    for responsibility in requirements.responsibilities[:6]:
        if _matches(profile_blob, responsibility):
            matched.append(f'Responsibility aligned: {responsibility}')

    # 4. Fall back to profile-only emphasis when requirements yield none.
    emphasis = _build_emphasis([], [], requirements)
    if not emphasis:
        emphasis = _suggest_emphasis_from_profile(profile, job_text)
    concerns = list(requirements.concerns)
    if not requirements.required_skills and not requirements.preferred_skills and not requirements.responsibilities:
        concerns.append('Few explicit requirements detected.')
    return FitSummary(
        matched_requirements=matched,
        missing_requirements=missing,
        concerns=_dedupe(concerns),
        suggested_emphasis=_dedupe(emphasis),
    )


def _build_emphasis(selected_skills: list[str], selected_projects: list[dict[str, Any]], requirements: JobRequirements) -> list[str]:
    """Build guidance phrases from selections and top extracted requirements."""
    emphasis: list[str] = []
    if selected_skills:
        emphasis.append('Selected skills: ' + ', '.join(selected_skills[:5]))
    if selected_projects:
        emphasis.append('Selected projects: ' + ', '.join(project['title'] for project in selected_projects[:3]))
    if requirements.required_skills:
        emphasis.append('Requirements to mirror: ' + ', '.join(requirements.required_skills[:5]))
    if requirements.responsibilities:
        emphasis.append('Responsibilities to echo: ' + ', '.join(requirements.responsibilities[:3]))
    return emphasis


def _suggest_emphasis_from_profile(profile: Any, job_text: str) -> list[str]:
    """Rank profile skills/projects against the job without extracted requirements."""
    skills = _select_skills(getattr(profile, 'skills', []), job_text, JobRequirements())
    projects = _select_projects(getattr(profile, 'projects', []), job_text, JobRequirements())
    emphasis: list[str] = []
    if skills:
        emphasis.append('Selected skills: ' + ', '.join(skills[:5]))
    if projects:
        emphasis.append('Selected projects: ' + ', '.join(project['title'] for project in projects[:3]))
    return emphasis


def _select_skills(skill_groups: Any, job_text: str, requirements: JobRequirements) -> list[str]:
    """Rank profile skills for relevance and return up to eight.

    Accepts a flat iterable or a mapping of category -> iterable, deduping
    case-sensitively before scoring. Scoring awards 10 points for a direct
    substring hit in the posting and 4 per matching requirement/responsibility
    substring. Ties keep original order; positive-score skills are returned
    first, then low-scoring skills backfill up to eight.
    """
    # 1. Flatten and preserve first-seen skill order.
    skills: list[str] = []
    if isinstance(skill_groups, dict):
        for values in skill_groups.values():
            for item in values:
                if item not in skills:
                    skills.append(item)
    else:
        for item in skill_groups:
            if item not in skills:
                skills.append(item)
    # 2. Score each skill; -score sorts descending while index breaks ties.
    scored: list[tuple[int, int, str]] = []
    for index, skill in enumerate(skills):
        score = 0
        lower = skill.lower()
        if lower in job_text:
            score += 10
        for req in requirements.required_skills + requirements.preferred_skills + requirements.responsibilities:
            if lower and lower in req.lower():
                score += 4
        scored.append((-score, index, skill))
    scored.sort()
    # 3. Keep matches first, then backfill to a minimum of six up to eight.
    selected = [skill for neg_score, _, skill in scored if neg_score < 0]
    if len(selected) < 6:
        for _, _, skill in scored:
            if skill not in selected:
                selected.append(skill)
            if len(selected) >= 8:
                break
    return selected[:8]


def _select_projects(projects: Any, job_text: str, requirements: JobRequirements) -> list[dict[str, Any]]:
    """Rank and truncate up to three projects by requirement overlap.

    Each project is normalized with ``_project_dict``. A term common to the
    project blob and requirements/job text adds 3 points; a required/preferred
    skill present in the blob alone adds 2; a generic technical keyword adds 1.
    Ties keep input order. If nothing scores above zero, the first three
    projects are returned as a fallback. Output projects have bullets trimmed
    to at most two via ``_truncate_project``.
    """
    # 1. Score each project against posting/requirement terms.
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, project in enumerate(projects):
        data = _project_dict(project)
        blob = ' '.join([data['title'], data['description'], ' '.join(data['bullets']), ' '.join(data['technologies'])]).lower()
        score = 0
        for term in requirements.required_skills + requirements.preferred_skills + requirements.responsibilities:
            if term.lower() in blob and term.lower() in job_text:
                score += 3
        for term in requirements.required_skills + requirements.preferred_skills:
            if term.lower() in blob:
                score += 2
        if any(keyword in blob for keyword in ['python', 'automation', 'testing', 'debugging', 'sql', 'api']):
            score += 1
        scored.append((-score, index, data))
    scored.sort()
    # 2. Keep positively scored projects, or fall back to the first three.
    selected = [project for neg_score, _, project in scored if neg_score < 0]
    if not selected:
        selected = [project for _, _, project in scored[:3]]
    # 3. Trim bullets and cap the final selection at three projects.
    return [_truncate_project(project, requirements) for project in selected[:3]]


def _truncate_project(project: dict[str, Any], requirements: JobRequirements) -> dict[str, Any]:
    """Limit a normalized project to at most two relevant bullets.

    Projects with two or fewer bullets are returned unchanged apart from a
    shallow copy of the bullet list. Longer lists are filtered to bullets
    mentioning any requirement term, falling back to the first two bullets
    when no bullet matches, and always capped at two.
    """
    bullets = list(project['bullets'])
    if len(bullets) > 2:
        selected_bullets = [
            bullet for bullet in bullets
            if any(term.lower() in bullet.lower() for term in requirements.required_skills + requirements.preferred_skills + requirements.responsibilities)
        ]
        if not selected_bullets:
            selected_bullets = bullets[:2]
        bullets = selected_bullets[:2]
    return {**project, 'bullets': bullets}


def _build_concerns(job: Any, text: str, responsibilities: list[str], seniority: str, seniority_notes: list[str]) -> list[str]:
    """Assemble advisory concern strings from seniority, completeness, and risk.

    Adds seniority concern for senior/staff/principal/manager/director labels,
    missing-responsibility and missing-company notes, risk flags (top four) or
    a quality note when the risk score is at least 25 without flags, plus the
    first seniority note. Note that the company check uses ``getattr`` only,
    so a plain dict job is reported as missing a company name. Risk scoring
    receives a ``SimpleNamespace`` copy for dict jobs with ``source_url`` set
    to ``None``. Output is deduplicated.
    """
    concerns: list[str] = []
    if seniority in {'senior', 'staff', 'principal', 'manager', 'director'}:
        concerns.append(f'Seniority concern: {seniority}')
    if not responsibilities:
        concerns.append('Responsibilities are not explicit.')
    company = job.get('company') if isinstance(job, dict) else getattr(job, 'company', '')
    if not company:
        concerns.append('Company name is missing.')
    risk_score, flags = score_risk(job if not isinstance(job, dict) else SimpleNamespace(**{"source_url": None, **job}), None)
    if flags:
        concerns.append('Risk signals: ' + ', '.join(flags[:4]))
    if risk_score >= 25 and not flags:
        concerns.append('Posting has quality concerns.')
    concerns.extend(seniority_notes[:1])
    return _dedupe(concerns)


def _find_section_items(lines: list[str], section: str) -> list[str]:
    """Collect normalized items from lines under the requested section marker.

    Section state changes only when a heading-like line is recognized; lines
    before the first marker or under another marker are ignored. Bullet lines
    are stripped of their marker. Other lines are kept only when they have no
    colon or are short (<= 12 whitespace-separated tokens), filtering out long
    colon-bearing prose. Results are deduplicated.
    """
    # 1. Walk lines while tracking the most recent recognized section marker.
    collected: list[str] = []
    current = ''
    for line in lines:
        marker = _section_marker(line)
        if marker:
            current = marker
            continue
        if current != section:
            continue
        # 2. Keep bullet items, plus short or colonless lines within section.
        if line.startswith(('-', '*', '•')):
            collected.append(line.lstrip('-*• ').strip())
        elif ':' not in line or len(line.split()) <= 12:
            collected.append(line.strip())
    return _dedupe(collected)


def _extract_responsibilities(lines: list[str], text: str) -> list[str]:
    """Extract responsibility lines from an explicit section or verb scan.

    Explicit ``responsibilities`` sections take precedence and are returned
    as-is. Otherwise sentences containing common action verbs are normalized
    and limited to the first six unique candidates. Returns an empty list
    when neither source yields anything.
    """
    section_lines = _find_section_items(lines, 'responsibilities')
    if section_lines:
        return section_lines
    # 1. Fall back to sentence-level action-verb detection across full text.
    candidates: list[str] = []
    for sentence in _sentences(text):
        lower = sentence.lower()
        if any(keyword in lower for keyword in ['build', 'design', 'maintain', 'support', 'partner', 'debug', 'document', 'analyze', 'own', 'implement']):
            candidates.append(normalize_text(sentence))
    return _dedupe(candidates[:6])


def _skill_hits(text: str, *, preferred: bool) -> list[str]:
    """Return skill labels whose aliases appear as substrings in ``text``.

    Uses ``JOB_SKILL_ALIASES`` from ``jobpipe.facts`` and simple lowercase
    substring matching (no word-boundary checks). Currently ``preferred`` does
    not alter the excluded labels: support-desk/customer-tool labels are
    skipped in both modes by the identical guard below.
    """
    from jobpipe.assessment.facts import JOB_SKILL_ALIASES

    hits: list[str] = []
    for label, aliases in JOB_SKILL_ALIASES:
        if preferred and label in {'help desk', 'customer support', 'servicenow', 'zendesk', 'salesforce'}:
            continue
        if not preferred and label in {'help desk', 'customer support', 'servicenow', 'zendesk', 'salesforce'}:
            continue
        if any(alias in text.lower() for alias in aliases):
            hits.append(label)
    return hits


def _section_marker(line: str) -> str:
    """Classify a heading-like line as ``required``, ``preferred``, or ``responsibilities``.

    Lines ending with a period and containing multiple words are rejected as
    prose. Cue matching is substring-based and requires the normalized line to
    be shorter than 80 characters. ``preferred`` is checked before
    ``required`` so "Preferred Qualifications" is not matched by the generic
    "qualifications" cue. Returns ``''`` when no cue matches.
    """
    lower = line.lower().strip(':#')
    if lower.endswith('.') and len(lower.split()) > 1:
        return ''
    cues = {
        # Check preferred first: "Preferred Qualifications" contains the
        # generic word "qualifications" and must not be classified as required.
        'preferred': ['preferred', 'nice to have', 'bonus', 'desired qualifications'],
        'required': ['requirements', 'required', 'must have', "what you'll need", 'minimum qualifications', 'qualifications'],
        'responsibilities': ['responsibilities', "what you'll do", 'day to day', 'about the role'],
    }
    for marker, phrases in cues.items():
        if any(phrase in lower for phrase in phrases) and len(lower) < 80:
            return marker
    return ''


def _sentences(text: str) -> list[str]:
    """Split text into stripped sentences on whitespace after terminal punctuation."""
    import re

    parts = re.split(r'(?<=[.!?])\s+', text)
    return [part.strip() for part in parts if part.strip()]


def _profile_blob(profile: Any) -> str:
    """Flatten profile fields into a single lowercased searchable string."""
    chunks: list[str] = []
    summary = getattr(profile, 'summary', '') or ''
    chunks.append(summary)
    skills = getattr(profile, 'skills', [])
    if isinstance(skills, dict):
        for values in skills.values():
            chunks.extend(values)
    else:
        chunks.extend(skills)
    for project in getattr(profile, 'projects', []):
        data = _project_dict(project)
        chunks.extend([data['title'], data['description'], *data['bullets'], *data['technologies']])
    for item in getattr(profile, 'education', []):
        if isinstance(item, str):
            chunks.append(item)
        else:
            chunks.extend([getattr(item, 'school', ''), getattr(item, 'degree', ''), getattr(item, 'dates', '')])
    return ' '.join(chunk for chunk in chunks if chunk).lower()


def _matches(blob: str, term: str) -> bool:
    """Case-insensitive substring check against a lowercased profile blob."""
    return term.lower() in blob


def _project_dict(project: Any) -> dict[str, Any]:
    """Normalize a dict or object project into title/description/bullets/technologies.

    Uses ``name`` as a title fallback when ``title`` is absent and defaults to
    literal ``'Project'`` when neither exists. Missing text becomes empty
    strings and missing lists become empty lists.
    """
    if isinstance(project, dict):
        return {
            'title': project.get('title') or project.get('name') or 'Project',
            'description': project.get('description') or '',
            'bullets': list(project.get('bullets') or []),
            'technologies': list(project.get('technologies') or []),
        }
    return {
        'title': getattr(project, 'title', None) or getattr(project, 'name', None) or 'Project',
        'description': getattr(project, 'description', '') or '',
        'bullets': list(getattr(project, 'bullets', []) or []),
        'technologies': list(getattr(project, 'technologies', []) or []),
    }


def _emphasis_terms(requirements: JobRequirements) -> list[str]:
    """Select top required/preferred skills and responsibilities for summary emphasis."""
    return _dedupe(requirements.required_skills[:3] + requirements.preferred_skills[:2] + requirements.responsibilities[:2])


def _join_phrases(values: list[str]) -> str:
    """Join items into readable English prose with an Oxford-style final conjunction."""
    if not values:
        return ''
    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        return f'{values[0]} and {values[1]}'
    return f"{', '.join(values[:-1])}, and {values[-1]}"


def _dedupe(items: list[str]) -> list[str]:
    """Normalize, drop empties, and deduplicate strings case-insensitively.

    First-seen spelling and order are preserved; each output item is passed
    through ``normalize_text`` after stripping surrounding whitespace.
    """
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        value = normalize_text(str(item).strip())
        key = value.lower()
        if not value or key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _merge_lists(items: list[str]) -> list[str]:
    """Drop falsy entries while preserving list order."""
    return [item for item in items if item]


def _job_text(job: Any) -> str:
    """Build a newline-joined posting text from key job fields.

    Reads ``title``, ``company``, ``location``, ``description``, and
    ``raw_text`` from attributes first, falling back to dict keys only when the
    attribute is ``None``. Missing values become empty strings.
    """
    values = []
    for attr in ('title', 'company', 'location', 'description', 'raw_text'):
        value = getattr(job, attr, None)
        if value is None and isinstance(job, dict):
            value = job.get(attr)
        values.append(str(value or ''))
    return '\n'.join(values)
