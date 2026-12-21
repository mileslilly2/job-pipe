"""Build a point-in-time analytics view of the job-search pipeline.

The report combines stored jobs and applications with the active search profile,
learned scoring weights, follow-up state, and application-package file existence.
Jobs are decorated once with normalized role families, displayed fit scores,
workflow state, and package availability before the job-based aggregates are
calculated. Application counts and due follow-ups are queried separately. This
module performs no explicit writes or outbound actions.

Public interface
----------------
``HIGH_FIT_THRESHOLD`` (70) is the default fit-score cutoff in score points, and
``TOP_LIMIT`` (10) is the default maximum number of apply candidates.
``AnalyticsReport`` is the structured result, and ``build_analytics_report`` is
its public constructor. All other callables are internal helpers.

Units, assumptions, and invariants
----------------------------------
* Scores are numeric fit-score points. Average scores are rounded to one decimal
  place; saved and applied rates are fractions from 0 to 1 (not percentages),
  rounded to three decimal places. Other summary values are counts.
* ``generated_at`` is a UTC ISO-8601 timestamp with whole-second precision.
  Application day and week boundaries instead use the local timezone; weeks
  start on Monday. Counts include applied rows rather than distinct job IDs,
  and the week count has no explicit upper date bound.
* Active jobs exclude rejected, skipped, archived, and ignored display statuses.
  Apply candidates additionally exclude applied jobs and ``skip``
  recommendations. High fit means active with a score greater than or equal to
  the threshold.
* ``top_limit`` applies only to ``top_apply_today`` and is assumed to be a
  nonnegative integer; it is passed directly to list slicing. Role-family and
  source leaderboards and skip reasons are capped at 10; role-family rates are
  not capped. Role-family high-fit counts always use ``HIGH_FIT_THRESHOLD``,
  even when the report is built with a different threshold.
* A package is considered present when any of the job, fit, tailored-resume,
  cover-note, or apply Markdown files exists.

Material error behavior
-----------------------
Missing or invalid application timestamps are excluded from daily and weekly
counts. Naive timestamps are interpreted as UTC, and a trailing ``Z`` is accepted
as UTC. Only ``ValueError`` from ISO timestamp parsing is suppressed here. This
module does not catch errors raised by profile, weight, JSON, scoring, database,
or package-path dependencies, so those errors abort report construction rather
than producing a partial report.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .catalog import load_search_profile
from .classification import normalize_role_family
from .application_package import application_package_paths
from .db import due_followups, fetch_all, list_jobs
from .learn import load_learned_weights
from .score import score_job_fit_breakdown

HIGH_FIT_THRESHOLD = 70
TOP_LIMIT = 10


@dataclass(frozen=True)
class AnalyticsReport:
    """Frozen report payload with summary values and dictionary-based rows.

    Attributes:
        generated_at: UTC report-generation time in ISO-8601 format.
        summary: Integer counts. ``applications_today`` and
            ``applications_this_week`` count parsable applied rows in their
            respective local-date periods. ``saved_not_packaged`` requires a
            ``saved`` review status and no package; ``packaged_not_applied``
            requires a package and a display status other than ``applied``.
            ``followups_due`` is the number of rows returned by a query with a
            1000-row limit. ``high_fit_jobs`` applies the inclusive threshold
            and active-status filter, ``active_jobs`` counts active statuses,
            and ``goal_satisfying_jobs`` requires a positive goal-specific
            score modifier.
        current_goal: The active profile's ``active_goal`` value, which may be
            ``None``.
        top_apply_today: Ranked actionable jobs with keys ``id``, ``company``,
            ``title``, ``role_type``, ``seniority_level``, ``score``,
            ``recommendation``, ``status``, ``has_package``, ``apply_url``, and
            ``source``.
        top_role_families_by_score: Up to 10 dictionaries with ``role_family``,
            ``count``, ``average_score``, and ``high_fit_count``.
        top_sources_by_high_fit_jobs: Up to 10 dictionaries with ``source``,
            ``count``, and ``average_score`` for high-fit active jobs.
        skip_reasons: Up to 10 ``reason``/``count`` dictionaries, ordered by
            descending frequency.
        role_family_rates: Per-family ``role_family``, ``total``,
            ``saved_count``, ``applied_count``, ``saved_rate``, and
            ``applied_rate`` dictionaries, ordered by descending total and then
            family name.
    """

    generated_at: str
    summary: dict[str, int]
    current_goal: str | None = None
    top_apply_today: list[dict[str, Any]] = field(default_factory=list)
    top_role_families_by_score: list[dict[str, Any]] = field(default_factory=list)
    top_sources_by_high_fit_jobs: list[dict[str, Any]] = field(default_factory=list)
    skip_reasons: list[dict[str, Any]] = field(default_factory=list)
    role_family_rates: list[dict[str, Any]] = field(default_factory=list)


def build_analytics_report(*, high_fit_threshold: int = HIGH_FIT_THRESHOLD, top_limit: int = TOP_LIMIT) -> AnalyticsReport:
    """Load current pipeline state and return an :class:`AnalyticsReport`.

    Args:
        high_fit_threshold: Inclusive active-job fit-score cutoff in points for
            the summary and source leaderboard. Role-family high-fit counts use
            the module default instead.
        top_limit: Maximum number of records in ``top_apply_today``. Slicing
            semantics are used as supplied; no validation or coercion is done.

    Returns:
        A report whose job aggregates share one decorated job snapshot.

    Raises:
        Exception: Dependency and data-access errors are not caught. Missing or
            malformed ISO application timestamps are the exception: those rows
            do not contribute to either application-period count.
    """

    profile = load_search_profile()
    # 1. Decorate once so all job aggregates use consistent scores and states.
    jobs = _decorate_jobs(list_jobs(), profile=profile)

    # 2. Use local calendar dates so daily and Monday-based weekly counts align.
    today = datetime.now().astimezone().date()
    week_start = today - timedelta(days=today.weekday())

    # 3. Parse first, then convert to local time before assigning a count period.
    applications = fetch_all("SELECT job_id, status, applied_at FROM applications WHERE status = 'applied'")
    applications_today = 0
    applications_this_week = 0
    for row in applications:
        applied_at = _parse_timestamp(row['applied_at'])
        if applied_at is None:
            continue
        applied_date = applied_at.astimezone().date()
        if applied_date == today:
            applications_today += 1
        if applied_date >= week_start:
            applications_this_week += 1

    summary = {
        'applications_today': applications_today,
        'applications_this_week': applications_this_week,
        'saved_not_packaged': sum(1 for job in jobs if str(job.get('review_status') or '').strip().lower() == 'saved' and not job['has_package']),
        'packaged_not_applied': sum(1 for job in jobs if job['has_package'] and _display_status(job) != 'applied'),
        'followups_due': len(due_followups(limit=1000)),
        'high_fit_jobs': sum(1 for job in jobs if _is_high_fit_active(job, high_fit_threshold)),
        'active_jobs': sum(1 for job in jobs if _is_active_job(job)),
        "goal_satisfying_jobs": sum(1 for job in jobs if int(job.get("goal_modifier") or 0) > 0),
    }

    return AnalyticsReport(
        generated_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        current_goal=profile.active_goal,
        summary=summary,
        top_apply_today=_top_apply_candidates(jobs, top_limit=top_limit),
        top_role_families_by_score=_top_role_families_by_score(jobs),
        top_sources_by_high_fit_jobs=_top_sources_by_high_fit_jobs(jobs, high_fit_threshold=high_fit_threshold),
        skip_reasons=_skip_reasons(jobs),
        role_family_rates=_role_family_rates(jobs),
    )


def _decorate_jobs(rows, *, profile=None) -> list[dict[str, Any]]:
    """Copy job rows and add the derived fields consumed by report aggregates.

    Learned weights and the profile are resolved once for comparable scoring.
    Each output dictionary adds decoded secondary role families, displayed
    ``score`` and ``score_notes``, ``goal_modifier``, ``display_status``,
    ``has_package``, and ``bucket``. A nonblank primary role type is normalized
    and also exposed as ``primary_role_family``; a blank one is left unchanged.
    Input rows are not mutated, and package presence is based on file existence
    rather than application status.
    """

    learned_weights = load_learned_weights()
    profile = profile or load_search_profile()
    jobs: list[dict[str, Any]] = []
    for row in rows:
        job = dict(row)
        role_type = str(job.get("role_type") or "").strip()
        if role_type:
            job["role_type"] = normalize_role_family(role_type)
            job["primary_role_family"] = job["role_type"]
        from .utils import load_json
        job["secondary_role_families"] = load_json(job.get("secondary_role_families_json") or "[]")
        breakdown = score_job_fit_breakdown(job, learned_weights=learned_weights, profile=profile)
        job['score'] = breakdown.displayed_score
        job['score_notes'] = list(breakdown.notes)
        job["goal_modifier"] = breakdown.goal_specific_total
        job['display_status'] = _display_status(job)
        paths = application_package_paths(job)
        job['has_package'] = any(path.exists() for path in [paths.job_md, paths.fit_md, paths.resume_tailored_md, paths.cover_note_md, paths.apply_md])
        job['bucket'] = _job_bucket(job)
        jobs.append(job)
    return jobs


def _top_apply_candidates(jobs: list[dict[str, Any]], *, top_limit: int) -> list[dict[str, Any]]:
    """Return at most ``top_limit`` actionable jobs in application priority order.

    Ordering is descending fit score, packaged before other statuses, ascending
    risk score, descending quality score, lexicographically ascending discovery
    timestamp string, then ascending job ID. Output keys are ``id``, ``company``,
    ``title``, ``role_type``, ``seniority_level``, ``score``,
    ``recommendation``, ``status``, ``has_package``, ``apply_url``, and
    ``source``. The apply URL prefers
    ``apply_url`` over ``source_url``.
    """

    candidates = [job for job in jobs if _is_actionable(job)]
    ranked = sorted(
        candidates,
        key=lambda job: (
            -int(job.get('score') or 0),
            0 if _display_status(job) == 'packaged' else 1,
            int(job.get('risk_score') or 0),
            -int(job.get('quality_score') or 0),
            str(job.get('discovered_at') or ''),
            int(job.get('id') or 0),
        ),
    )
    return [
        {
            'id': job['id'],
            'company': job.get('company') or '',
            'title': job.get('title') or '',
            'role_type': job.get('role_type') or '',
            'seniority_level': job.get('seniority_level') or '',
            'score': job.get('score') or 0,
            'recommendation': job.get('recommendation') or '',
            'status': _display_status(job),
            'has_package': bool(job.get('has_package')),
            'apply_url': job.get('apply_url') or job.get('source_url') or '',
            'source': _source_label(job),
        }
        for job in ranked[:top_limit]
    ]


def _top_role_families_by_score(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rank known role families by mean fit score and return the first 10.

    Blank and ``unknown`` families are excluded. Each job contributes equally to
    the arithmetic mean. Ties are resolved by high-fit count, total count, and
    family name. High-fit counts include active jobs only and use
    ``HIGH_FIT_THRESHOLD`` rather than a report-specific threshold.
    """

    grouped: dict[str, list[int]] = defaultdict(list)
    for job in jobs:
        family = str(job.get('role_type') or '').strip()
        if not family or family == 'unknown':
            continue
        grouped[family].append(int(job.get('score') or 0))
    ranked = sorted(
        (
            {
                'role_family': family,
                'count': len(scores),
                'average_score': round(sum(scores) / len(scores), 1),
                'high_fit_count': sum(1 for job in jobs if str(job.get('role_type') or '').strip() == family and _is_high_fit_active(job, HIGH_FIT_THRESHOLD)),
            }
            for family, scores in grouped.items()
        ),
        key=lambda item: (-item['average_score'], -item['high_fit_count'], -item['count'], item['role_family']),
    )
    return ranked[:10]


def _top_sources_by_high_fit_jobs(jobs: list[dict[str, Any]], *, high_fit_threshold: int) -> list[dict[str, Any]]:
    """Return up to 10 source labels ranked by high-fit active-job volume.

    Sources are ``provider / company`` labels. Average fit score and then source
    name break count ties; the average covers only the included high-fit jobs.
    """

    grouped: dict[str, list[int]] = defaultdict(list)
    for job in jobs:
        if not _is_high_fit_active(job, high_fit_threshold):
            continue
        score = int(job.get('score') or 0)
        grouped[_source_label(job)].append(score)
    ranked = sorted(
        (
            {
                'source': source,
                'count': len(scores),
                'average_score': round(sum(scores) / len(scores), 1),
            }
            for source, scores in grouped.items()
        ),
        key=lambda item: (-item['count'], -item['average_score'], item['source']),
    )
    return ranked[:10]


def _skip_reasons(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Count nonblank skip reasons and return the 10 most frequent values."""

    counter = Counter()
    for job in jobs:
        reason = str(job.get('skip_reason') or '').strip()
        if reason:
            counter[reason] += 1
    return [{'reason': reason, 'count': count} for reason, count in counter.most_common(10)]


def _role_family_rates(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return uncapped saved and applied fractions for each known role family.

    The denominator is all jobs in the family, including inactive jobs. Only an
    exact ``saved`` or ``applied`` display status increments the corresponding
    numerator. Blank and ``unknown`` families are excluded; rates are rounded to
    three decimal places and sorted by descending total, then family name.
    """

    grouped: dict[str, dict[str, int]] = defaultdict(lambda: {'total': 0, 'saved': 0, 'applied': 0})
    for job in jobs:
        family = str(job.get('role_type') or '').strip() or 'unknown'
        if family == 'unknown':
            continue
        status = _display_status(job)
        bucket = grouped[family]
        bucket['total'] += 1
        if status == 'saved':
            bucket['saved'] += 1
        if status == 'applied':
            bucket['applied'] += 1
    ranked = sorted(
        (
            {
                'role_family': family,
                'total': values['total'],
                'saved_count': values['saved'],
                'applied_count': values['applied'],
                'saved_rate': round(values['saved'] / values['total'], 3) if values['total'] else 0.0,
                'applied_rate': round(values['applied'] / values['total'], 3) if values['total'] else 0.0,
            }
            for family, values in grouped.items()
        ),
        key=lambda item: (-item['total'], item['role_family']),
    )
    return ranked


def _is_actionable(job: dict[str, Any]) -> bool:
    status = _display_status(job)
    if status in {'applied', 'rejected', 'skipped', 'archived', 'ignored'}:
        return False
    recommendation = str(job.get('recommendation') or '').strip().lower()
    if recommendation == 'skip':
        return False
    return True


def _is_high_fit_active(job: dict[str, Any], threshold: int) -> bool:
    return _is_active_job(job) and int(job.get("score") or 0) >= threshold


def _is_active_job(job: dict[str, Any]) -> bool:
    return _display_status(job) not in {'rejected', 'skipped', 'archived', 'ignored'}


def _display_status(job: dict[str, Any]) -> str:
    """Resolve display status, preferring recognized application statuses.

    Terminal/progress statuses and then assessment statuses take precedence over
    review status. Otherwise the first nonblank normalized value is used, with
    ``new`` as the fallback.
    """

    application_status = str(job.get('status') or '').strip().lower()
    review_status = str(job.get('review_status') or '').strip().lower()
    if application_status in {'applied', 'rejected', 'interview', 'offer', 'archived', 'ignored'}:
        return application_status
    if application_status in {'analyzed', 'ready_to_apply'}:
        return application_status
    return review_status or application_status or 'new'


def _job_bucket(job: dict[str, Any]) -> str:
    display_status = _display_status(job)
    if display_status == 'skipped':
        return 'skipped'
    if display_status == 'rejected':
        return 'rejected'
    if display_status == 'interview':
        return 'interview'
    if display_status == 'offer':
        return 'offer'
    if display_status == 'applied':
        return 'applied'
    if display_status in {'analyzed', 'ready_to_apply'}:
        return 'assessment'
    if display_status == 'saved':
        return 'saved'
    if display_status == 'new':
        return 'new'
    if display_status in {'archived', 'ignored'}:
        return display_status
    return display_status or 'new'


def _source_label(job: dict[str, Any]) -> str:
    """Return ``provider / company`` with manual/unknown-company fallbacks."""

    provider = str(job.get('provider') or 'manual').strip() or 'manual'
    company = str(job.get('company') or 'unknown company').strip() or 'unknown company'
    return f'{provider} / {company}'


def _parse_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO timestamp, returning ``None`` for missing/invalid strings.

    A trailing ``Z`` denotes UTC; a timestamp without timezone information is
    also assigned UTC. Aware timestamps retain their original offset until the
    caller converts them. Non-string inputs and errors other than ``ValueError``
    from ISO parsing are not handled.
    """

    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
