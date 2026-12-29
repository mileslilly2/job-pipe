"""Typer commands for local discovery, review, packaging, and application tracking."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

import typer
import yaml
from jinja2 import Environment, FileSystemLoader
from rich.console import Console
from rich.table import Table

from jobpipe.interfaces.local_browser import copy_file, open_path, open_url
from jobpipe.preparation.package import application_package_paths, build_application_package
import jobpipe.use_cases.services as services
from jobpipe.configuration.catalog import load_search_profile, load_search_profiles, load_source_pack, load_source_packs, normalize_job_source, save_search_profiles, source_identity, source_identity_label
from jobpipe.assessment.facts import build_fact_report
from jobpipe.assessment.role_pack_classifier import classify_job, detect_seniority
from jobpipe.assessment.classification import classify_job as classify_canonical_job
from jobpipe.core.persistence import get_analysis, get_application, get_job, get_classification, get_job_by_provider_external_id, insert_feedback, list_feedback_with_analysis, list_jobs as db_list_jobs, set_review_status, shortlist_jobs, upsert_analysis, upsert_packet_paths
from jobpipe.assessment.search import list_review_jobs
from jobpipe.discovery.index import insert_job, update_job, upsert_classification
from jobpipe.use_cases.initialize import init_database
from jobpipe.application.export import export_tracker_csv
from jobpipe.discovery.audit import sample_rejected_jobs, summarize_audit, write_audit_artifacts
from jobpipe.assessment.classification_audit import load_review_sample, load_gold, audit_records, write_audit
from jobpipe.discovery.ingest import collect_discovery_diagnostics, filter_discovered_jobs, ingest_text_file, ingest_url, load_job_sources, resolve_job_sources
from jobpipe.assessment.learning import load_learned_weights, sync_weights
from jobpipe.assessment.knowledge import available_goals, require_goal
from jobpipe.core.models import CandidateProfile, FeedbackEvent, JobAnalysis, JobSource, ParsedJob, RolePack
from jobpipe.preparation.packet import build_packet_context
from jobpipe.discovery.parse import parse_job_text
from jobpipe.discovery.providers import discover_jobs as discover_provider_jobs
from jobpipe.assessment.recommendation import make_recommendation
from jobpipe.analytics.report import build_analytics_report, _display_status
from jobpipe.assessment.score import score_fit, score_job_fit_v1, score_job_fit_breakdown, score_quality, score_risk
from jobpipe.preparation.tailor import tailor_job
from jobpipe.application.tracker import ALLOWED_STATUSES, due_followups, update_status
from jobpipe.analytics.source_metrics import build_source_metrics, catalog_sources, completed_runs, finish_ingest_run, record_source_run, run_stats, start_ingest_run
from jobpipe.interfaces.cli.source_display import print_concentration, print_corpus, print_history, print_packs, print_run, print_trial
from jobpipe.core.utils import data_dir, ensure_dir, load_json, load_yaml, output_dir, package_dir, root_dir, slugify

app = typer.Typer(help="Application cockpit for repetitive job applications.")
from jobpipe.interfaces.cli.applicant import app as applicant_app
app.add_typer(applicant_app, name="applicant")
from jobpipe.interfaces.cli.discovery import discovery_app, discoveries_app, inbox_app
app.add_typer(discovery_app, name="discovery")
app.add_typer(discoveries_app, name="discoveries")
app.add_typer(inbox_app, name="inbox")
execution_app = typer.Typer(help="Supervised, human-reviewed application execution.")
app.add_typer(execution_app, name="application-execution")
from jobpipe.interfaces.cli.workflow import app as workflow_app
app.add_typer(workflow_app, name="workflow")
# External documents have their own recipient commands; they do not flow into discovery.
from jobpipe.interfaces.cli.external_acquisition import app as external_acquisition_app
app.add_typer(external_acquisition_app, name="external-acquisition")
from jobpipe.interfaces.cli.intelligence import app as intelligence_app
app.add_typer(intelligence_app, name="intelligence")
from jobpipe.interfaces.cli.opportunities import app as opportunities_app
app.add_typer(opportunities_app, name="opportunities")
app.add_typer(opportunities_app, name="opportunity")

@app.command("classification-audit")
def classification_audit(sample: Path = typer.Option(Path("diagnostics/false_negative_review.md"), "--sample"), gold: Path = typer.Option(Path("tests/fixtures/classification_gold.yaml"), "--gold"), output: Path = typer.Option(Path("diagnostics/classification_audit.json"), "--output")) -> None:
    records = load_review_sample(sample)
    report = audit_records(records, load_gold(gold))
    write_audit(report, output)
    console.print(f"Classification audit: {report['sample_size']} sampled; role {report['correct_roles']}/{report['labeled_roles']} ({report['role_accuracy']:.1%}); seniority {report['correct_seniority']}/{report['labeled_seniority']} ({report['seniority_accuracy']:.1%})")
    console.print(f"Artifact: {output}")
profiles_app = typer.Typer(help="Manage search profiles.")
sources_app = typer.Typer(help="Manage configured job sources.")
goal_app = typer.Typer(help="View or change the active search goal.")
console = Console()
ALLOWED_FEEDBACK_ACTIONS = {"saved", "skipped", "packaged", "applied"}


def _env() -> Environment:
    return Environment(loader=FileSystemLoader(str(root_dir() / "templates")), autoescape=False, trim_blocks=True, lstrip_blocks=True)


def _load_candidate() -> CandidateProfile:
    from jobpipe.applicant.profile import candidate_projection, state
    if state()["active"]:
        return candidate_projection()
    return CandidateProfile.model_validate(load_yaml(data_dir() / "profiles" / "candidate.yaml"))


def _load_active_profile():
    return load_search_profile()


def _load_role_packs() -> dict[str, RolePack]:
    packs: dict[str, RolePack] = {}
    for path in sorted((root_dir() / "role_packs").glob("*.yaml")):
        packs[path.stem] = RolePack.model_validate(load_yaml(path))
    return packs


def _package_assets() -> list[tuple[Path, Path]]:
    pkg = package_dir()
    return [
        (pkg / "profile.md", root_dir() / "profile.md"),
        (pkg / "data" / "profiles" / "candidate.yaml", root_dir() / "data" / "profiles" / "candidate.yaml"),
        (pkg / "data" / "job_sources.yaml", root_dir() / "data" / "job_sources.yaml"),
        (pkg / "data" / "search_profiles.yaml", root_dir() / "data" / "search_profiles.yaml"),
        (pkg / "data" / "source_packs.yaml", root_dir() / "data" / "source_packs.yaml"),
        (pkg / "data" / "knowledge.yaml", root_dir() / "data" / "knowledge.yaml"),
        (pkg / "role_packs" / "helpdesk.yaml", root_dir() / "role_packs" / "helpdesk.yaml"),
        (pkg / "role_packs" / "technical_support.yaml", root_dir() / "role_packs" / "technical_support.yaml"),
        (pkg / "role_packs" / "junior_dev.yaml", root_dir() / "role_packs" / "junior_dev.yaml"),
        (pkg / "role_packs" / "customer_support.yaml", root_dir() / "role_packs" / "customer_support.yaml"),
        (pkg / "templates" / "resume.md.j2", root_dir() / "templates" / "resume.md.j2"),
        (pkg / "templates" / "short_answers.md.j2", root_dir() / "templates" / "short_answers.md.j2"),
        (pkg / "templates" / "cover_note.md.j2", root_dir() / "templates" / "cover_note.md.j2"),
        (pkg / "templates" / "packet.md.j2", root_dir() / "templates" / "packet.md.j2"),
    ]


def _ensure_workspace() -> None:
    for path in [
        root_dir() / "data" / "profiles",
        root_dir() / "role_packs",
        root_dir() / "templates",
        root_dir() / "applications",
        output_dir() / "packets",
        output_dir() / "resumes",
        output_dir() / "answers",
    ]:
        ensure_dir(path)
    init_database()
    for src, dst in _package_assets():
        if dst.exists():
            continue
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def _row_to_job(row) -> ParsedJob:
    return ParsedJob.model_validate(dict(row))


def _job_sources_path() -> Path:
    return data_dir() / "job_sources.yaml"


def _load_job_sources_records(path: Path) -> list[JobSource]:
    if not path.exists():
        return []
    raw = load_yaml(path)
    if not raw:
        return []
    if not isinstance(raw, list):
        raise ValueError("job source config must be a YAML list")
    return [normalize_job_source(JobSource.model_validate(item)) for item in raw]


def _write_job_sources_records(path: Path, sources: list[JobSource]) -> None:
    ensure_dir(path.parent)
    payload = [source.model_dump(exclude_none=True) for source in sources]
    path.write_text(yaml.safe_dump(payload, sort_keys=False, default_flow_style=False), encoding="utf-8")


def _normalize_saved_job_source(source: JobSource) -> JobSource:
    return normalize_job_source(source)


def _source_matches_identifier(source: JobSource, identifier: str) -> bool:
    value = identifier.strip().lower()
    if not value:
        return False
    candidates = [
        source.company_slug,
        source.company,
        source.board_token or "",
        source.account or "",
        f"{source.provider}:{source.company_slug}",
        f"{source.provider}:{source.company}",
        source_identity_label(source),
    ]
    return any(candidate.strip().lower() == value for candidate in candidates if candidate)


def _find_source_index(sources: list[JobSource], identifier: str) -> int:
    for index, source in enumerate(sources):
        if _source_matches_identifier(source, identifier):
            return index
    raise typer.BadParameter(f"Source {identifier!r} not found in data/job_sources.yaml.")


def _active_source_state(source: JobSource) -> str:
    return "active" if source.enabled else "disabled"


def _source_identity_key(source: JobSource) -> str:
    return source_identity_label(source)


def _source_catalog() -> tuple[list[JobSource], dict[str, list[JobSource]]]:
    sources = catalog_sources(_job_sources_path(), package_dir() / "data" / "job_sources.yaml")
    return sources, load_source_packs().packs


def _source_metrics_report():
    sources, packs = _source_catalog()
    catalog = sources + [source for members in packs.values() for source in members]
    return build_source_metrics(catalog), sources, packs


def _render_template(template_name: str, context: dict) -> str:
    return _env().get_template(template_name).render(**context)


def _write_packet(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise typer.BadParameter("Packet destination must not be a symlink.")
    try:
        with path.open("x", encoding=encoding) as output:
            output.write(text)
    except FileExistsError as exc:
        raise typer.BadParameter("Existing packet preserved. Inspect and explicitly move it aside before generating a replacement.") from exc


def _score_notes(job_row, profile=None) -> tuple[int, list[str]]:
    return services.job_score(job_row, profile=profile or _load_active_profile())


def _print_job_details(job_row, profile=None) -> None:
    job = dict(job_row)
    app_row = get_application(job["id"])
    score, notes = _score_notes(job_row, profile)
    fact_report = build_fact_report(job, profile)

    table = Table(title=f"Job {job['id']}", show_header=False)
    table.add_column("Field")
    table.add_column("Value")
    rows = [
        ("Provider", job.get("provider", "")),
        ("External ID", job.get("external_id", "")),
        ("Company", job.get("company", "")),
        ("Title", job.get("title", "")),
        ("Location", job.get("location", "")),
        ("Remote", "yes" if job.get("remote") else "no"),
        ("Apply URL", job.get("apply_url", "") or job.get("source_url", "")),
        ("Posted At", job.get("posted_at", "") or ""),
        ("Discovered At", job.get("discovered_at", "") or ""),
        ("Review Status", job.get("status", "")),
        ("Fit Score", str(score)),
    ]
    if app_row is not None:
        rows.append(("Application Status", app_row["status"]))
    for field, value in rows:
        table.add_row(field, value)
    console.print(table)

    facts = Table(title="Job facts", show_header=False)
    facts.add_column("Field")
    facts.add_column("Value")
    job_facts = fact_report.job
    facts.add_row("Role family", job_facts.role_family)
    facts.add_row("Seniority", job_facts.seniority)
    facts.add_row("Experience min years", "None" if job_facts.experience_min_years is None else str(job_facts.experience_min_years))
    facts.add_row("Remote", "yes" if job_facts.remote else "no")
    facts.add_row("Skills required", ", ".join(job_facts.skills_required) or "None detected")
    facts.add_row("Skills preferred", ", ".join(job_facts.skills_preferred) or "None detected")
    console.print(facts)

    if fact_report.profile is not None:
        profile_facts = Table(title="Profile facts", show_header=False)
        profile_facts.add_column("Field")
        profile_facts.add_column("Value")
        profile_data = fact_report.profile
        profile_facts.add_row("Preferred role families", ", ".join(profile_data.preferred_role_families) or "None")
        profile_facts.add_row("Acceptable role families", ", ".join(profile_data.acceptable_role_families) or "None")
        profile_facts.add_row("Avoid role families", ", ".join(profile_data.avoid_role_families) or "None")
        profile_facts.add_row("Preferred locations", ", ".join(profile_data.preferred_locations) or "None")
        profile_facts.add_row("Allowed locations", ", ".join(profile_data.allowed_locations) or "None")
        profile_facts.add_row("Excluded locations", ", ".join(profile_data.excluded_locations) or "None")
        profile_facts.add_row("Preferred skills", ", ".join(profile_data.skills_preferred) or "None")
        profile_facts.add_row("Avoided skills", ", ".join(profile_data.skills_avoided) or "None")
        profile_facts.add_row("Preferred work styles", ", ".join(profile_data.preferred_work_styles) or "None")
        profile_facts.add_row("Preferred role levels", ", ".join(profile_data.preferred_role_levels) or "None")
        profile_facts.add_row("Excluded levels", ", ".join(profile_data.excluded_levels) or "None")
        profile_facts.add_row("Experience max years", "None" if profile_data.experience_max_years is None else str(profile_data.experience_max_years))
        console.print(profile_facts)

    _print_fact_section("Matched", fact_report.matched)
    _print_fact_section("Missing / Mismatched", fact_report.missing_mismatched)
    _print_fact_section("Concerns", fact_report.concerns)
    if job.get("description"):
        console.print("Description:")
        console.print(job["description"])
    if notes:
        console.print("Fit breakdown:")
        for note in notes:
            console.print(f"- {note}")


def _print_queue_job(row, profile=None) -> None:
    score, _notes = _score_notes(row, profile)
    console.rule(f"{row['company']} - {row['title']}")
    console.print(f"Location: {row['location'] or 'Unknown'}")
    console.print(f"Fit score: {score}")
    console.print(f"Apply URL: {row['apply_url'] or ''}")


def _print_fact_section(title: str, items: list[str]) -> None:
    console.print(f"{title}:")
    if items:
        for item in items:
            console.print(f"- {item}")
    else:
        console.print("- None")


def _print_false_negative_audit(records, summary, paths) -> None:
    console.print(f"False-negative audit sample: {summary['sample_size']}")
    console.print(f"  clearly_correct_rejection: {summary['clearly_correct_rejections']}")
    console.print(f"  plausible_false_negative: {summary['plausible_false_negatives']} ({summary["provisional_false_negative_rate"]:.1%})")
    console.print(f"  needs_human_review: {summary['needs_human_review']} (review-needed {summary["review_needed_rate"]:.1%})")
    for title, key in (("False negatives by reason", "false_negatives_by_reason"), ("False negatives by source", "false_negatives_by_source"), ("False negatives by role family", "false_negatives_by_role_family"), ("False negatives by seniority", "false_negatives_by_seniority")):
        console.print(title + ":")
        for name, count in sorted(summary[key].items(), key=lambda item: (-item[1], item[0])):
            console.print(f"- {name}: {count}")
    console.print(f"Artifacts: {paths[0]}, {paths[1]}")


def _print_discovery_diagnostics(diagnostics, *, active_counts: Counter[str] | None = None) -> None:
    reasons = Table(title="Discovery Rejections by Reason")
    reasons.add_column("Reason")
    reasons.add_column("Count")
    for reason, count in diagnostics.reason_counts.most_common():
        reasons.add_row(reason, str(count))
    console.print(reasons)

    sources = Table(title="Discovery Source Health", padding=(0, 0))
    for column in ("Source", "Fetch", "Fetched", "Passed", "Rejected", "Active DB"):
        sources.add_column(column, no_wrap=True)
    for report in diagnostics.source_reports:
        source = report.source
        active = (active_counts or Counter()).get(report.label, 0)
        sources.add_row(report.label, report.status, str(report.fetched_count), str(report.passed_count), str(report.rejected_count), str(active))
        if report.error:
            console.print(f"{report.label}: {report.error}", markup=False)
    console.print(sources)

    source_reasons = Table(title="Rejections by Source and Reason")
    for column in ("Source", "Reason", "Count"):
        source_reasons.add_column(column)
    for report in diagnostics.source_reports:
        for reason, count in report.reason_counts.most_common():
            source_reasons.add_row(report.label, reason, str(count))
    console.print(source_reasons)

    families = Counter()
    for report in diagnostics.source_reports:
        families.update(report.rejected_role_family_counts)
    family_table = Table(title="Rejected Jobs by Detected Role Family")
    family_table.add_column("Role Family")
    family_table.add_column("Rejected")
    for family, count in families.most_common():
        family_table.add_row(family, str(count))
    console.print(family_table)


def _active_source_counts() -> Counter[str]:
    report, _sources, _packs = _source_metrics_report()
    return report.active_sources


def _print_corpus_concentration() -> None:
    report, _sources, _packs = _source_metrics_report()
    print_concentration(console, report)


def _print_analytics_report(report) -> None:
    summary = Table(title="Analytics Summary")
    summary.add_column("Metric")
    summary.add_column("Count")
    summary.add_row("Applications today", str(report.summary["applications_today"]))
    summary.add_row("Applications this week", str(report.summary["applications_this_week"]))
    summary.add_row("Saved not packaged", str(report.summary["saved_not_packaged"]))
    summary.add_row("Packaged not applied", str(report.summary["packaged_not_applied"]))
    summary.add_row("Follow-ups due", str(report.summary["followups_due"]))
    summary.add_row("High-fit jobs", str(report.summary["high_fit_jobs"]))
    summary.add_row("Active jobs", str(report.summary["active_jobs"]))
    summary.add_row("Current goal", report.current_goal or "None")
    summary.add_row("Jobs satisfying goal", str(report.summary["goal_satisfying_jobs"]))
    console.print(summary)

    top_jobs = Table(title="Top 10 Jobs to Apply Today")
    for column in ["Score", "Company", "Title", "Role", "Seniority", "Status", "Package", "Source"]:
        top_jobs.add_column(column)
    for job in report.top_apply_today:
        top_jobs.add_row(
            str(job["score"]),
            job["company"],
            job["title"],
            job["role_type"],
            job["seniority_level"],
            job["status"],
            "yes" if job["has_package"] else "no",
            job["source"],
        )
    console.print(top_jobs)

    families = Table(title="Top Role Families by Score")
    for column in ["Role Family", "Jobs", "Avg Score", "High-Fit"]:
        families.add_column(column)
    for item in report.top_role_families_by_score:
        families.add_row(item["role_family"], str(item["count"]), str(item["average_score"]), str(item["high_fit_count"]))
    console.print(families)

    sources = Table(title="Top Sources by High-Fit Jobs")
    for column in ["Source", "Count", "Avg Score"]:
        sources.add_column(column)
    for item in report.top_sources_by_high_fit_jobs:
        sources.add_row(item["source"], str(item["count"]), str(item["average_score"]))
    console.print(sources)

    skips = Table(title="Skip Reasons")
    skips.add_column("Reason")
    skips.add_column("Count")
    for item in report.skip_reasons:
        skips.add_row(item["reason"], str(item["count"]))
    console.print(skips)

    rates = Table(title="Apply / Save Rate by Role Family")
    for column in ["Role Family", "Total", "Saved", "Applied", "Saved Rate", "Applied Rate"]:
        rates.add_column(column)
    for item in report.role_family_rates:
        rates.add_row(
            item["role_family"],
            str(item["total"]),
            str(item["saved_count"]),
            str(item["applied_count"]),
            f"{item['saved_rate']:.1%}",
            f"{item['applied_rate']:.1%}",
        )
    console.print(rates)


def _job_apply_url(job: dict) -> str:
    return str(job.get("apply_url") or job.get("source_url") or "")


def _ensure_application_package(job_id: int, job: dict) -> tuple[Path, Path, Path]:
    paths = application_package_paths(job)
    if not all(path.exists() for path in [paths.job_md, paths.fit_md, paths.resume_tailored_md, paths.cover_note_md, paths.apply_md]):
        paths = build_application_package(job_id)
    return paths.resume_tailored_md, paths.cover_note_md, paths.apply_md


def _package_directory(job: dict) -> Path:
    return application_package_paths(job).directory


def _package_file(job: dict, filename: str) -> Path:
    return _package_directory(job) / filename


def _apply_flow_session(job_id: int, reason: str | None = None, note: str | None = None) -> None:
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    if str(row["status"] or "") not in {"saved", "packaged"}:
        raise typer.BadParameter("Run save before apply-flow.")
    job = dict(row)
    apply_url = _job_apply_url(job)
    if not apply_url:
        raise typer.BadParameter("No apply URL stored for this job.")

    resume_md, cover_md, apply_md = _ensure_application_package(job_id, job)

    console.print(f"Resume tailored: {resume_md}")
    console.print(f"Cover note: {cover_md}")
    console.print(f"Apply checklist: {apply_md}")
    opened = open_url(apply_url)
    console.print("Opened browser." if opened else "Browser open request failed.")

    answer = input("Mark this job as applied? [y/N] ").strip().lower()
    if answer == "y":
        update_status(job_id, "applied")
        set_review_status(job_id, "applied")
        insert_feedback(job_id, "applied", reason, note)
        sync_weights()
        console.print(f"Marked job {job_id} as applied.")
    else:
        console.print("Left job unchanged.")


def _batch_review_job(job_row) -> None:
    job = dict(job_row)
    while True:
        _print_queue_job(job_row, _load_active_profile())
        choice = input("[s] save only  [p] save + package  [a] save + package + apply-flow  [k] skip  [d] details  [o] open URL  [q] quit: ").strip().lower()
        job_id = int(job["id"])

        if choice in ("s", "p", "a", "k"):
            reason = input("Reason code (optional): ").strip() or None
            note = input("Note (optional): ").strip() or None

            if choice == "s":
                services.save_job(job_id, reason, note, sync_learning=True)
                console.print(f"Saved job {job_id}.")
                return
            if choice == "p":
                services.save_job(job_id, reason, note, sync_learning=True)
                try:
                    services.prepare_application(job_id, reason, note, sync_learning=True)
                    paths = application_package_paths(services.require_job(job_id))
                except ValueError as exc:
                    raise typer.BadParameter(str(exc)) from exc
                console.print(f"Saved job {job_id}.")
                console.print(f"Generated application package: {paths.directory}")
                return
            if choice == "a":
                services.save_job(job_id, reason, note, sync_learning=True)
                try:
                    services.prepare_application(job_id, reason, note, sync_learning=True)
                    paths = application_package_paths(services.require_job(job_id))
                except ValueError as exc:
                    raise typer.BadParameter(str(exc)) from exc
                console.print(f"Saved job {job_id}.")
                console.print(f"Generated application package: {paths.directory}")
                _apply_flow_session(job_id, reason, note)
                return
            if choice == "k":
                set_review_status(job_id, "skipped")
                insert_feedback(job_id, "skipped", reason, note)
                sync_weights()
                console.print(f"Skipped job {job_id}.")
                return

        if choice == "d":
            _print_job_details(get_job(job_id), _load_active_profile())
            continue
        if choice == "o":
            opened = open_url(str(job.get("apply_url") or job.get("source_url") or ""))
            console.print("Opened browser." if opened else "Browser open request failed.")
            continue
        if choice == "q":
            raise StopIteration
        console.print("Unrecognized action. Use s, p, a, k, d, o, or q.")


@app.command("init")
def init_command() -> None:
    _ensure_workspace()
    console.print("Initialized jobpipe workspace.")


@app.command("add-text")
def add_text(file: Path = typer.Option(..., exists=True, dir_okay=False, readable=True)) -> None:
    _ensure_workspace()
    parsed = ingest_text_file(file)
    job_id = insert_job(parsed.model_dump())
    console.print(f"Added job {job_id}: {parsed.title or 'Untitled job'}")


@app.command("add-url")
def add_url(url: str) -> None:
    _ensure_workspace()
    parsed, warning = ingest_url(url)
    if parsed.description:
        parsed = parse_job_text(parsed.raw_text or parsed.description, source_url=url)
    job_id = insert_job(parsed.model_dump())
    console.print(f"Added job {job_id} from URL.")
    if warning:
        console.print(warning)


@app.command("ingest")
def ingest(diagnostics: bool = typer.Option(False, "--diagnostics", help="Print deterministic source and filter diagnostics."), false_negative_audit: bool = typer.Option(False, "--false-negative-audit", help="Sample rejected jobs for deterministic false-negative review.")) -> None:
    """Refresh configured ATS boards and report canonical and discovery outcomes."""
    _ensure_workspace()
    active_profile = _load_active_profile()
    source_config = resolve_job_sources(data_dir() / "job_sources.yaml")
    sources = source_config.sources
    if not sources:
        console.print("No enabled job sources configured. Add entries to data/job_sources.yaml or run `jobpipe init` to restore the starter list.")
        return
    if source_config.origin == "built_in":
        console.print("Using built-in starter job sources because data/job_sources.yaml is missing or empty.")
    else:
        console.print("Using configured job sources from data/job_sources.yaml.")
    console.print(f"Using active search profile {active_profile.name}.")
    from jobpipe.discovery.service import ingest_sync
    run_id, report = ingest_sync(sources, active_profile)
    source_stats = run_stats(build_source_metrics(sources), run_id)
    inserted = sum(item["inserted"] for item in source_stats.values())
    updated = sum(item["updated"] for item in source_stats.values())
    for source_report in report.source_reports:
        if source_report.status == "failed":
            console.print(f"[red]Failed to ingest {source_report.label}[/red] {source_report.error}")
    indexed = sum(item.get("indexed") or 0 for item in source_stats.values())
    console.print(f"Fetched {report.fetched_count} job(s). Filtered out {report.rejected_count} job(s). Inserted {inserted} new job(s). Updated {updated} existing job(s). Indexed {indexed} observation(s).")
    if diagnostics or false_negative_audit:
        _print_discovery_diagnostics(report, active_counts=_active_source_counts())
        measured = services.get_discovery_status(run_id, include_eligibility=True)["index_run"]
        if measured:
            console.print(f"Index run {run_id}: {measured['normalized']} normalized, {measured['malformed']} malformed, "
                          f"{measured['unique_opportunities']} unique, {measured['duplicate_postings']} duplicates, "
                          f"{measured['new_opportunities']} newly indexed.")
    if false_negative_audit:
        records = sample_rejected_jobs(report, active_goal=active_profile.active_goal)
        summary = summarize_audit(records)
        paths = write_audit_artifacts(records)
        _print_false_negative_audit(records, summary, paths)


@app.command("list")
def list_command() -> None:
    rows = db_list_jobs()
    table = Table(title="Jobs")
    for column in ["ID", "Title", "Company", "Role", "Seniority", "Fit", "Risk", "Quality", "Rec", "Reason", "Status", "Due"]:
        table.add_column(column)
    active_profile = _load_active_profile()
    for row in rows:
        score, _notes = _score_notes(row, active_profile)
        table.add_row(
            str(row["id"]),
            row["title"] or "",
            row["company"] or "",
            row["role_type"] or "",
            row["seniority_level"] or "",
            str(score),
            str(row["risk_score"] or ""),
            str(row["quality_score"] or ""),
            row["recommendation"] or "",
            row["skip_reason"] or "",
            row["status"] or "saved",
            row["followup_at"] or "",
        )
    console.print(table)


@app.command("classify")
def classify(job_id: int | None = typer.Option(None, "--job-id"), force: bool = False) -> None:
    _ensure_workspace()
    rows = [get_job(job_id)] if job_id is not None else db_list_jobs()
    classified = unchanged = unknown = 0
    counts = Counter(); seniorities = Counter()
    for row in rows:
        if row is None or (job_id is None and str(row["status"] or "") in {"skipped", "rejected", "archived", "ignored"}):
            continue
        existing = get_classification(int(row["id"]))
        if existing is not None and existing["provenance"] == "manual" and not force:
            unchanged += 1; counts[existing["primary_role_family"]] += 1; seniorities[existing["seniority"]] += 1; continue
        result = classify_canonical_job(_row_to_job(row))
        if existing is not None and existing["primary_role_family"] == result.primary_role_family and existing["seniority"] == result.seniority:
            unchanged += 1
        else:
            upsert_classification(int(row["id"]), result); classified += 1
        unknown += result.primary_role_family == "other"
        counts[result.primary_role_family] += 1; seniorities[result.seniority] += 1
    console.print(f"Classification: {classified} classified, {unchanged} unchanged, {unknown} unknown or other")
    console.print("Role families: " + ", ".join(f"{name}={count}" for name, count in counts.most_common()))
    console.print("Seniority: " + ", ".join(f"{name}={count}" for name, count in seniorities.most_common()))


@app.command("analyze")
def analyze(job_id: int) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    job = _row_to_job(row)
    persisted = get_classification(job_id)
    if persisted is None or persisted["provenance"] != "manual":
        canonical = classify_canonical_job(job)
        upsert_classification(job_id, canonical)
        persisted = get_classification(job_id)
    candidate = _load_candidate()
    packs = _load_role_packs()
    role_type, matched_keywords, missing_keywords = classify_job(job, packs)
    pack = packs.get(role_type)
    risk_score, red_flags = score_risk(job, pack)
    seniority, eligibility_flags = detect_seniority(job, risk_score=risk_score, risk_flags=red_flags)
    if persisted is not None:
        seniority = persisted["seniority"] or seniority
        role_type = persisted["primary_role_family"] or role_type
    active_profile = _load_active_profile()
    display_fit_score, display_fit_notes = services.job_score(dict(row), profile=active_profile)
    fit_score, fit_notes = score_fit(job, role_type, seniority, pack, candidate, matched_keywords, profile=active_profile)
    quality_score, quality_notes = score_quality(job, role_type, seniority)
    recommendation, skip_reason = make_recommendation(fit_score, risk_score, quality_score, role_type, seniority, red_flags)
    analysis = JobAnalysis(
        role_type=role_type,
        seniority_level=seniority,
        fit_score=display_fit_score,
        risk_score=risk_score,
        quality_score=quality_score,
        recommendation=recommendation,
        skip_reason=skip_reason,
        matched_keywords=matched_keywords,
        missing_keywords=missing_keywords,
        red_flags=red_flags,
        eligibility_flags=eligibility_flags,
        notes="; ".join(display_fit_notes + fit_notes + quality_notes),
    )
    upsert_analysis(job_id, analysis.model_dump())
    console.print(f"Analyzed job {job_id}: role {role_type}, seniority {seniority}, fit {display_fit_score}, risk {risk_score}, quality {quality_score}")


@app.command("shortlist")
def shortlist(min_fit: int = 70, max_risk: int = 40, limit: int = 20,
              view: str = typer.Option("next", "--view", help="next, review, followups, or all"),
              offset: int = 0, as_json: bool = typer.Option(False, "--json")) -> None:
    """Render a ranked discovery view; this command only reads workspace state."""
    import jobpipe.workflows.shortlist as ranked
    from jobpipe.interfaces.cli.discovery import _run
    result = _run(ranked.search, view=view, min_fit=min_fit, max_risk=max_risk, limit=limit,
                  offset=offset, include_private=True)
    if as_json:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        ranked.render(result)


@app.command("score-breakdown")
def score_breakdown(job_id: int, goal: str | None = typer.Option(None, "--goal")) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if row is None:
        raise typer.BadParameter(f"Job {job_id} not found.")
    profile = _load_active_profile()
    if goal:
        require_goal(goal)
        profile = profile.model_copy(update={"active_goal": goal})
    job = dict(row)
    classification = get_classification(job_id)
    if classification is not None:
        job["primary_role_family"] = classification["primary_role_family"]
        job["secondary_role_families"] = load_json(classification["secondary_role_families_json"])
        job["canonical_seniority"] = classification["seniority"]
    breakdown = score_job_fit_breakdown(services.scoring_job(job), learned_weights=load_learned_weights(), profile=profile)
    console.print(f"Goal: {profile.active_goal or 'none'} | Primary: {breakdown.primary_role_family or 'unclassified'} | Secondary: {', '.join(breakdown.secondary_role_families) or 'none'}")
    table = Table(title=f"Score breakdown for job {job_id}")
    table.add_column("Category"); table.add_column("Contribution"); table.add_column("Points", justify="right")
    for item in breakdown.contributions:
        table.add_row(item.category, item.label, f"{item.amount:+d}")
    console.print(table)
    console.print(f"Pre-cap score: {breakdown.pre_cap_score}; location cap: {breakdown.location_cap}; displayed score: {breakdown.displayed_score}")
    if breakdown.fact_evidence:
        console.print("Fact evidence: " + "; ".join(breakdown.fact_evidence))

@app.command("show")
def show(job_id: int) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    _print_job_details(row, _load_active_profile())


@app.command("packet")
def packet(job_id: int) -> None:
    _ensure_workspace()
    job_row = get_job(job_id)
    analysis_row = get_analysis(job_id)
    if not job_row or not analysis_row:
        raise typer.BadParameter("Run analyze before packet.")
    job = _row_to_job(job_row)
    analysis = JobAnalysis(
        role_type=analysis_row["role_type"],
        seniority_level=analysis_row["seniority_level"],
        fit_score=analysis_row["fit_score"],
        risk_score=analysis_row["risk_score"],
        quality_score=analysis_row["quality_score"],
        recommendation=analysis_row["recommendation"] or "maybe",
        skip_reason=analysis_row["skip_reason"],
        matched_keywords=load_json(analysis_row["matched_keywords_json"]),
        missing_keywords=load_json(analysis_row["missing_keywords_json"]),
        red_flags=load_json(analysis_row["red_flags_json"]),
        eligibility_flags=load_json(analysis_row["eligibility_flags_json"]),
        notes=analysis_row["notes"] or "",
    )
    candidate = _load_candidate()
    pack = _load_role_packs().get(analysis.role_type)
    tailored = tailor_job(job, analysis.role_type, pack, candidate)
    packet_context = build_packet_context(analysis)
    slug = f"{job_id}-{slugify(job.title or analysis.role_type)}"
    packet_path = output_dir() / "packets" / f"{slug}-packet.md"
    _write_packet(packet_path,
        _render_template(
            "packet.md.j2",
            {"job": job, "analysis": analysis, "tailor": tailored, "packet": packet_context},
        ),
        encoding="utf-8",
    )
    upsert_packet_paths(job_id, packet_path=str(packet_path))
    console.print(f"Generated packet for job {job_id}: {packet_path}")


@app.command("package")
def package(job_id: int, reason: str | None = typer.Option(None), note: str | None = typer.Option(None)) -> None:
    _ensure_workspace()
    try:
        services.prepare_application(job_id, reason, note, sync_learning=True)
        paths = application_package_paths(services.require_job(job_id))
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(f"Generated application package: {paths.directory}")


@app.command("apply-flow")
def apply_flow(job_id: int, reason: str | None = typer.Option(None), note: str | None = typer.Option(None)) -> None:
    _ensure_workspace()
    _apply_flow_session(job_id, reason, note)


def _execution_call(operation, *args, **kwargs):
    import jobpipe.application.execution as application_execution
    _ensure_workspace()
    try:
        value = operation(*args, **kwargs)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    return value


def _execution_output(value, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        console.print_json(json.dumps(value, ensure_ascii=False))


def _execution_pause_if_needed(value):
    if value.get("state") != "needs_human_intervention":
        return value
    typer.echo(json.dumps(value.get("intervention") or [], ensure_ascii=False, indent=2))
    typer.echo("Complete the requested step in the visible browser, then return here.")
    try:
        input("Press Enter to resume inspection: ")
    except (EOFError, KeyboardInterrupt):
        return value
    import jobpipe.application.execution as application_execution
    return _execution_call(application_execution.resume, value["id"])


@execution_app.command("start")
def execution_start(job_id: int = typer.Argument(..., min=1), as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    _execution_output(_execution_call(application_execution.create_session, job_id), as_json)


@execution_app.command("inspect")
def execution_inspect(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    value = _execution_call(application_execution.inspect_form, session_id)
    if not as_json:
        value = _execution_pause_if_needed(value)
    _execution_output(value, as_json)


@execution_app.command("fill")
def execution_fill(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    value = _execution_call(application_execution.fill_form, session_id)
    if not as_json:
        value = _execution_pause_if_needed(value)
    _execution_output(value, as_json)


@execution_app.command("status")
def execution_status(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    _execution_output(_execution_call(application_execution.get_status, session_id), as_json)


@execution_app.command("review")
def execution_review(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    _execution_output(_execution_call(application_execution.review, session_id, show_browser=not as_json), as_json)


@execution_app.command("answer")
def execution_answer(session_id: str, field: list[str] = typer.Option(..., "--field", help="Inspected field ID; repeat for multiple answers. Values are entered interactively."),
                     as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    status = _execution_call(application_execution.get_status, session_id)
    fields = {item.get("id"): item for item in (status.get("form") or {}).get("fields", [])}
    answers = {}
    for key in field:
        if not key or key in answers:
            raise typer.BadParameter("Field IDs must be nonempty and unique")
        item = fields.get(key)
        if not item:
            raise typer.BadParameter(f"Field {key!r} is not present in the inspected form")
        if item.get("type") == "checkbox":
            choice = input(f"{item.get('label', key)} [yes/no]: ").strip().casefold()
            if choice not in {"yes", "no"}:
                raise typer.BadParameter("Enter yes or no for a checkbox choice")
            answers[key] = choice == "yes"
        elif item.get("type") in {"radio", "select-one", "combobox"}:
            typer.echo(f"Choices: {[option.get('label') or option.get('value') for option in item.get('options', [])]}")
            answers[key] = input(f"Enter explicit choice for {key}: ")
        else:
            answers[key] = input(f"Enter applicant answer for {key}: ")
    _execution_output(_execution_call(application_execution.answer_questions, session_id, answers), as_json)


@execution_app.command("approve")
def execution_approve(session_id: str) -> None:
    import jobpipe.application.execution as application_execution
    review = _execution_call(application_execution.review, session_id, show_browser=True)
    typer.echo(json.dumps(review["snapshot"], ensure_ascii=False, indent=2))
    fingerprint = review["fingerprint"]
    company = str(review["snapshot"].get("company") or "").strip()
    phrase = f"SUBMIT {company} {fingerprint[:12]}"
    typer.echo("This approval authorizes one submission of this exact application for five minutes.")
    typer.echo(f"Type exactly: {phrase}")
    try:
        response = input("> ")
    except (EOFError, KeyboardInterrupt):
        raise typer.Exit(1)
    grant = _execution_call(application_execution.issue_submission_grant, session_id, fingerprint, response)
    _execution_output(grant, True)


@execution_app.command("submit")
def execution_submit(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    _execution_output(_execution_call(application_execution.submit, session_id), as_json)


@execution_app.command("confirmation")
def execution_confirmation(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    _execution_output(_execution_call(application_execution.inspect_confirmation, session_id), as_json)


@execution_app.command("resume")
def execution_resume(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    value = _execution_call(application_execution.resume, session_id)
    if not as_json:
        value = _execution_pause_if_needed(value)
    _execution_output(value, as_json)


@execution_app.command("cancel")
def execution_cancel(session_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    import jobpipe.application.execution as application_execution
    _execution_output(_execution_call(application_execution.cancel, session_id), as_json)


@app.command("review")
def review() -> None:
    _ensure_workspace()
    rows = list_review_jobs()
    if not rows:
        console.print("No jobs in the review queue.")
        return

    index = 0
    while index < len(rows):
        row = rows[index]
        _print_queue_job(row)
        choice = input("[y] save  [s] skip  [d] details  [o] open URL  [q] quit: ").strip().lower()
        if choice in ("y", "s"):
            reason = input("Reason code (optional): ").strip() or None
            note = input("Note (optional): ").strip() or None

            if choice == "y":
                job_id = int(row["id"])
                services.save_job(job_id, reason, note, sync_learning=True)
                console.print(f"Saved job {job_id}.")
                index += 1
                continue
            if choice == "s":
                job_id = int(row["id"])
                set_review_status(job_id, "skipped")
                insert_feedback(job_id, "skipped", reason, note)
                sync_weights()
                console.print(f"Skipped job {job_id}.")
                index += 1
                continue
        if choice == "d":
            _print_job_details(get_job(int(row["id"])), _load_active_profile())
            continue
        if choice == "o":
            opened = open_url(str(row["apply_url"] or ""))
            console.print("Opened browser." if opened else "Browser open request failed.")
            continue
        if choice == "q":
            break
        console.print("Unrecognized action. Use y, s, d, o, or q.")


@app.command("batch-review")
def batch_review() -> None:
    _ensure_workspace()
    rows = list_review_jobs()
    if not rows:
        console.print("No jobs in the review queue.")
        return

    index = 0
    while index < len(rows):
        row = rows[index]
        try:
            _batch_review_job(row)
        except StopIteration:
            break
        index += 1


@app.command("save")
def save(job_id: int, reason: str | None = typer.Option(None), note: str | None = typer.Option(None)) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    services.save_job(job_id, reason, note, sync_learning=True)
    console.print(f"Saved job {job_id}.")


@app.command("skip")
def skip(job_id: int, reason: str | None = typer.Option(None), note: str | None = typer.Option(None)) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    set_review_status(job_id, "skipped")
    insert_feedback(job_id, "skipped", reason, note)
    sync_weights()
    console.print(f"Skipped job {job_id}.")


@app.command("tailor")
def tailor(job_id: int) -> None:
    _ensure_workspace()
    job_row = get_job(job_id)
    analysis_row = get_analysis(job_id)
    if not job_row or not analysis_row:
        raise typer.BadParameter("Run analyze before tailor.")
    job = _row_to_job(job_row)
    analysis = JobAnalysis(
        role_type=analysis_row["role_type"],
        seniority_level=analysis_row["seniority_level"],
        fit_score=analysis_row["fit_score"],
        risk_score=analysis_row["risk_score"],
        quality_score=analysis_row["quality_score"],
        recommendation=analysis_row["recommendation"] or "maybe",
        skip_reason=analysis_row["skip_reason"],
        matched_keywords=load_json(analysis_row["matched_keywords_json"]),
        missing_keywords=load_json(analysis_row["missing_keywords_json"]),
        red_flags=load_json(analysis_row["red_flags_json"]),
        eligibility_flags=load_json(analysis_row["eligibility_flags_json"]),
        notes=analysis_row["notes"] or "",
    )
    candidate = _load_candidate()
    pack = _load_role_packs().get(analysis.role_type)
    tailored = tailor_job(job, analysis.role_type, pack, candidate)
    packet_context = build_packet_context(analysis)
    slug = f"{job_id}-{slugify(job.title or analysis.role_type)}"
    packet_path = output_dir() / "packets" / f"{slug}-packet.md"
    _write_packet(packet_path,
        _render_template(
            "packet.md.j2",
            {"job": job, "analysis": analysis, "tailor": tailored, "packet": packet_context},
        ),
        encoding="utf-8",
    )
    upsert_packet_paths(job_id, packet_path=str(packet_path))
    console.print(f"Generated packet for job {job_id}: {packet_path}")


@app.command("status")
def status(job_id: int, status_value: str, notes: str = "", reason: str | None = typer.Option(None)) -> None:
    if status_value not in ALLOWED_STATUSES:
        raise typer.BadParameter(f"Status must be one of: {', '.join(ALLOWED_STATUSES)}")
    update_status(job_id, status_value, notes)
    if status_value in ("saved", "skipped", "applied"):
        insert_feedback(job_id, status_value, reason, notes)
        sync_weights()
    console.print(f"Updated job {job_id} to {status_value}.")


@app.command("edit")
def edit(
    job_id: int,
    title: str | None = typer.Option(None),
    company: str | None = typer.Option(None),
    location: str | None = typer.Option(None),
    source_url: str | None = typer.Option(None),
    remote_type: str | None = typer.Option(None),
    employment_type: str | None = typer.Option(None),
    salary_text: str | None = typer.Option(None),
    description: str | None = typer.Option(None),
    raw_text: str | None = typer.Option(None),
) -> None:
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    updates: dict[str, str] = {}
    for key, value in {
        "title": title,
        "company": company,
        "location": location,
        "source_url": source_url,
        "remote_type": remote_type,
        "employment_type": employment_type,
        "salary_text": salary_text,
        "description": description,
        "raw_text": raw_text,
    }.items():
        if value is not None:
            updates[key] = value
    if not updates:
        raise typer.BadParameter("Provide at least one field to update.")
    update_job(job_id, updates)
    console.print(f"Updated job {job_id}. Re-run analyze if the posting changed.")


@app.command("due")
def due(limit: int = typer.Option(20, min=1, help="Maximum number of due follow-ups to show.")) -> None:
    rows = due_followups(limit)
    table = Table(title="Due Follow-ups")
    for column in ["ID", "Title", "Company", "Follow-up", "Status", "Rec", "Reason", "Notes"]:
        table.add_column(column)
    for row in rows:
        table.add_row(
            str(row["id"]),
            row["title"] or "",
            row["company"] or "",
            row["followup_at"] or "",
            row["status"] or "",
            row["recommendation"] or "",
            row["skip_reason"] or "",
            row["notes"] or "",
        )
    console.print(table)


@app.command("goals")
def goals() -> None:
    _ensure_workspace()
    table = Table(title="Available Goals")
    table.add_column("Goal")
    table.add_column("Description")
    for goal in available_goals():
        table.add_row(goal.name, goal.description)
    console.print(table)


@goal_app.command("get")
def goal_get() -> None:
    _ensure_workspace()
    profile = load_search_profile()
    if not profile.active_goal:
        console.print("No active goal configured.")
        return
    goal = require_goal(profile.active_goal)
    console.print(f"Current goal: {goal.name} — {goal.description}")


@goal_app.command("set")
def goal_set(goal_name: str) -> None:
    _ensure_workspace()
    try:
        goal = require_goal(goal_name)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    loaded = load_search_profiles()
    profile = load_search_profile()
    loaded.profiles[profile.name] = profile.model_copy(update={"active_goal": goal.name})
    save_search_profiles(loaded)
    console.print(f"Active goal set to {goal.name}: {goal.description}")


@app.command("analytics")
def analytics() -> None:
    _ensure_workspace()
    report = build_analytics_report()
    _print_analytics_report(report)


@app.command("open")
def open_command(job_id: int) -> None:
    row = get_job(job_id)
    if not row or not row["source_url"]:
        raise typer.BadParameter("No source URL stored for this job.")
    opened = open_url(row["source_url"])
    console.print("Opened browser." if opened else "Browser open request failed.")


@app.command("browser-open")
def browser_open(job_id: int, copy: list[str] = typer.Option([], "--copy", help="Copy resume or cover note text to the clipboard.")) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    job = dict(row)
    apply_url = _job_apply_url(job)
    if not apply_url:
        raise typer.BadParameter("No apply URL stored for this job.")

    directory = _package_directory(job)
    ensure_dir(directory)
    opened_folder = open_path(directory)
    opened_url = open_url(apply_url)

    copied: list[str] = []
    for item in copy:
        key = item.strip().lower()
        if key in {"resume", "resume-text", "resume-tailored"}:
            path = _package_file(job, "resume-tailored.md")
            if not path.exists():
                raise typer.BadParameter("Run package before copying the resume text.")
            if not copy_file(path):
                raise typer.BadParameter("Clipboard copy failed.")
            copied.append("resume-tailored.md")
            continue
        if key in {"cover", "cover-note", "cover-note.md"}:
            path = _package_file(job, "cover-note.md")
            if not path.exists():
                raise typer.BadParameter("Run package before copying the cover note.")
            if not copy_file(path):
                raise typer.BadParameter("Clipboard copy failed.")
            copied.append("cover-note.md")
            continue
        raise typer.BadParameter(f"Unsupported copy target: {item}")

    console.print("Opened package folder." if opened_folder else "Package folder open request failed.")
    console.print("Opened apply URL." if opened_url else "Browser open request failed.")
    if copied:
        console.print(f"Copied to clipboard: {', '.join(copied)}")


@app.command("browser-assist")
def browser_assist(job_id: int) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")
    job = dict(row)
    apply_url = _job_apply_url(job)
    if not apply_url:
        raise typer.BadParameter("No apply URL stored for this job.")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise typer.BadParameter("Playwright is not installed.") from exc

    console.print(f"Opening assistive browser for job {job_id}.")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto(apply_url, wait_until="domcontentloaded")
        page.evaluate(
            """
            () => {
              const targets = document.querySelectorAll('input, textarea, select');
              targets.forEach((el) => {
                el.style.outline = '3px solid #1f6feb';
                el.style.outlineOffset = '2px';
              });
            }
            """
        )
        console.print("Highlighted likely form fields. No submission was attempted.")
        input("Press Enter to close the browser helper...")
        browser.close()


@app.command("web")
def web(no_open: bool = typer.Option(False, "--no-open", help="Start the dashboard without opening a browser.")) -> None:
    _ensure_workspace()
    from jobpipe.interfaces.web import run_web_server

    run_web_server(open_browser=not no_open)


@app.command("export")
def export_command() -> None:
    _ensure_workspace()
    path = export_tracker_csv()
    console.print(f"Exported tracker CSV to {path}")


@profiles_app.command("list")
def profiles_list() -> None:
    _ensure_workspace()
    loaded = load_search_profiles()
    if not loaded.profiles:
        console.print("No search profiles configured.")
        return

    table = Table(title="Search Profiles")
    for column in ["Name", "Goal", "Preferred", "Acceptable", "Avoid", "Work Styles", "Preferred Levels", "Excluded Levels"]:
        table.add_column(column)
    for profile in loaded.profiles.values():
        table.add_row(
            profile.name,
            profile.active_goal or "",
            ", ".join(profile.preferred),
            ", ".join(profile.acceptable),
            ", ".join(profile.avoid),
            ", ".join(profile.preferred_work_styles),
            ", ".join(profile.preferred_role_levels),
            ", ".join(profile.excluded_levels),
        )
    console.print(table)


@profiles_app.command("show")
def profiles_show(profile_name: str) -> None:
    _ensure_workspace()
    try:
        profile = load_search_profile(profile_name)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    table = Table(title=f"Search Profile: {profile.name}", show_header=False)
    table.add_column("Field")
    table.add_column("Value")
    rows = [
        ("Name", profile.name),
        ("Active Goal", profile.active_goal or "None"),
        ("Preferred Role Families", ", ".join(profile.preferred)),
        ("Acceptable Role Families", ", ".join(profile.acceptable)),
        ("Avoid Role Families", ", ".join(profile.avoid)),
        ("Positive Keywords", ", ".join(profile.positive_keywords)),
        ("Negative Keywords", ", ".join(profile.negative_keywords)),
        ("Preferred Work Styles", ", ".join(profile.preferred_work_styles)),
        ("Preferred Role Levels", ", ".join(profile.preferred_role_levels)),
        ("Excluded Levels", ", ".join(profile.excluded_levels)),
    ]
    for field, value in rows:
        table.add_row(field, value)
    console.print(table)


@sources_app.command("list")
def sources_list() -> None:
    _ensure_workspace()
    sources = _load_job_sources_records(_job_sources_path())
    if not sources:
        console.print("No job sources configured.")
        return

    for source in sources:
        console.print(f"{_active_source_state(source):8} {source.provider or ''} {source.company or ''} ({source.company_slug or ''})")

    table = Table(title="Job Sources")
    for column in ["Active", "Provider", "Company", "Slug", "Board Token", "Account", "Target Roles", "Include", "Exclude"]:
        table.add_column(column)
    for source in sources:
        table.add_row(
            "yes" if source.enabled else "no",
            source.provider or "",
            source.company or "",
            source.company_slug or "",
            source.board_token or "",
            source.account or "",
            ", ".join(source.target_role_families) if source.target_role_families else "",
            ", ".join(source.include_keywords) if source.include_keywords else "",
            ", ".join(source.exclude_keywords) if source.exclude_keywords else "",
        )
    console.print(table)


@sources_app.command("add")
def sources_add(
    provider: str = typer.Option(..., "--provider", help="Source provider, such as greenhouse or lever."),
    company: str = typer.Option(..., "--company", help="Company name for display in the CLI."),
    company_slug: str = typer.Option("", "--company-slug", help="Stable jobpipe identifier for the company."),
    board_token: str = typer.Option("", "--board-token", help="Greenhouse board slug."),
    account: str = typer.Option("", "--account", help="Lever account slug."),
    target_role_family: list[str] | None = typer.Option(None, "--target-role-family", help="Repeatable target role family."),
    include_keyword: list[str] | None = typer.Option(None, "--include-keyword", help="Repeatable keyword to require."),
    exclude_keyword: list[str] | None = typer.Option(None, "--exclude-keyword", help="Repeatable keyword to exclude."),
    disabled: bool = typer.Option(False, "--disabled", help="Create the source as inactive."),
) -> None:
    _ensure_workspace()
    sources = _load_job_sources_records(_job_sources_path())
    normalized_provider = provider.strip().lower()
    if normalized_provider not in {"greenhouse", "lever"}:
        raise typer.BadParameter(f"Unsupported provider: {provider}")
    pending = _normalize_saved_job_source(
        JobSource(
            provider=normalized_provider,
            company=company.strip(),
            company_slug=company_slug.strip(),
            board_token=board_token.strip() or None,
            account=account.strip() or None,
            target_role_families=[value.strip() for value in (target_role_family or []) if value and value.strip()],
            include_keywords=[value.strip() for value in (include_keyword or []) if value and value.strip()],
            exclude_keywords=[value.strip() for value in (exclude_keyword or []) if value and value.strip()],
            enabled=not disabled,
        )
    )
    if any(_source_identity_key(existing) == _source_identity_key(pending) for existing in sources):
        raise typer.BadParameter(f"Source {pending.company_slug!r} already exists.")
    sources.append(pending)
    _write_job_sources_records(_job_sources_path(), sources)
    console.print(f"Added source {pending.company_slug} ({pending.provider}) and marked it as {'active' if pending.enabled else 'disabled'}.")


@sources_app.command("enable")
def sources_enable(source_id: str) -> None:
    _ensure_workspace()
    path = _job_sources_path()
    sources = _load_job_sources_records(path)
    index = _find_source_index(sources, source_id)
    sources[index] = sources[index].model_copy(update={"enabled": True})
    _write_job_sources_records(path, sources)
    console.print(f"Enabled source {sources[index].company_slug}.")


@sources_app.command("disable")
def sources_disable(source_id: str) -> None:
    _ensure_workspace()
    path = _job_sources_path()
    sources = _load_job_sources_records(path)
    index = _find_source_index(sources, source_id)
    sources[index] = sources[index].model_copy(update={"enabled": False})
    _write_job_sources_records(path, sources)
    console.print(f"Disabled source {sources[index].company_slug}.")


@sources_app.command("packs")
def sources_packs() -> None:
    _ensure_workspace()
    loaded = load_source_packs()
    if not loaded.packs:
        console.print("No source packs configured.")
        return

    table = Table(title="Source Packs")
    for column in ["Category", "Sources", "Companies"]:
        table.add_column(column)
    for category, sources in loaded.packs.items():
        table.add_row(
            category,
            str(len(sources)),
            ", ".join(source.company for source in sources),
        )
    console.print(table)


@sources_app.command("import-pack")
def sources_import_pack(category: str) -> None:
    _ensure_workspace()
    path = _job_sources_path()
    sources = _load_job_sources_records(path)
    try:
        pack = load_source_pack(category)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    imported = 0
    skipped = 0
    for source in pack:
        normalized = _normalize_saved_job_source(source)
        if any(_source_identity_key(existing) == _source_identity_key(normalized) for existing in sources):
            skipped += 1
            continue
        sources.append(normalized)
        imported += 1
    _write_job_sources_records(path, sources)
    console.print(f"Imported source pack {category}: {imported} added, {skipped} skipped.")


@sources_app.command("audit")
def sources_audit() -> None:
    """Fetch configured sources without changing jobs and explain funnel/corpus coverage."""
    _ensure_workspace()
    sources = _load_job_sources_records(_job_sources_path())
    if not sources:
        console.print("No job sources configured.")
        return
    report = collect_discovery_diagnostics(sources, _load_active_profile(), include_disabled=True)
    _print_discovery_diagnostics(report, active_counts=_active_source_counts())
    _print_corpus_concentration()


@sources_app.command("yield")
def sources_yield(history: bool = typer.Option(False, "--history", help="Show completed per-run source measurements.")) -> None:
    """Compare discovery yield with current corpus state without fetching jobs."""
    report, sources, packs = _source_metrics_report()
    runs = completed_runs(report)
    stats = run_stats(report, runs[0]["id"]) if runs else {}
    if not runs:
        console.print("No completed ingest measurements. Run `jobpipe ingest` to start measuring sources.")
    elif history:
        print_history(console, report)
    else:
        print_run(console, report, runs[0], sources)
    print_corpus(console, report, sources, stats)
    print_concentration(console, report)
    print_packs(console, packs, stats)


@sources_app.command("trial")
def sources_trial(source_id: str = typer.Argument(..., help="Configured company/name/token or provider:token; catalog sources are also accepted.")) -> None:
    """Fetch and filter one source with production rules and zero local writes."""
    from jobpipe.discovery.service import run_trial
    try:
        report, profile, origin = run_trial(source_id)
    except services.ServiceError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if origin != "workspace":
        console.print(f"Catalog definition: {origin} (pack rules; configuration unchanged)")
    print_trial(console, report, profile=profile.name, goal=profile.active_goal)
    if report.status == "failed":
        raise typer.Exit(code=1)


@sources_app.command("test")
def sources_test(source_id: str | None = typer.Argument(None, help="Optional company slug, company name, or provider token.")) -> None:
    _ensure_workspace()
    path = _job_sources_path()
    sources = _load_job_sources_records(path)
    if not sources:
        console.print("No job sources configured.")
        return

    if source_id is None:
        selected = [source for source in sources if source.enabled]
        if not selected:
            console.print("No enabled job sources configured.")
            return
    else:
        selected = [sources[_find_source_index(sources, source_id)]]

    failures = 0
    for source in selected:
        label = source_identity_label(source)
        console.print(f"Testing {label} ({_active_source_state(source)})")
        try:
            discovered = discover_provider_jobs(source)
        except Exception as exc:  # pragma: no cover - defensive CLI guard
            failures += 1
            console.print(f"[red]Failed[/red] {label}: {exc}")
            continue
        console.print(f"  fetched {len(discovered)} job(s)")

    if failures:
        raise typer.Exit(code=1)


app.add_typer(profiles_app, name="profiles")
app.add_typer(sources_app, name="sources")
app.add_typer(goal_app, name="goal")


@app.command("feedback")
def feedback_command(
    job_id: int,
    action: str = typer.Argument(..., help="Action: saved, skipped, packaged, applied"),
    reason: str | None = typer.Option(None, "--reason"),
    note: str | None = typer.Option(None, "--note"),
) -> None:
    _ensure_workspace()
    row = get_job(job_id)
    if not row:
        raise typer.BadParameter(f"Job {job_id} not found.")

    normalized_action = action.strip().lower()
    if normalized_action not in ALLOWED_FEEDBACK_ACTIONS:
        raise typer.BadParameter(
            f"Unsupported feedback action: {action!r}. Choose one of: {', '.join(sorted(ALLOWED_FEEDBACK_ACTIONS))}."
        )

    insert_feedback(job_id, normalized_action, reason, note)
    sync_weights()
    console.print(f"Recorded feedback for job {job_id}.")


@app.command("feedback-report")
def feedback_report() -> None:
    _ensure_workspace()
    feedback_rows = list_feedback_with_analysis()
    if not feedback_rows:
        console.print("No feedback recorded yet.")
        return

    from collections import Counter
    actions = Counter(row["action"] for row in feedback_rows)
    roles = Counter(row["role_type"] for row in feedback_rows if row["role_type"])
    reasons = Counter(row["reason_codes"] for row in feedback_rows if row["reason_codes"])

    table = Table(title="Feedback Statistics")
    table.add_column("Category")
    table.add_column("Details")
    
    table.add_row("Total Events", str(len(feedback_rows)))
    table.add_row("Actions", "\n".join(f"{k}: {v}" for k, v in actions.items()))
    table.add_row("Role Types", "\n".join(f"{k}: {v}" for k, v in roles.items()))
    table.add_row("Reason Codes", "\n".join(f"{k}: {v}" for k, v in reasons.items()))
    
    console.print(table)

    weights = load_learned_weights()
    
    role_table = Table(title="Learned Role Weights")
    role_table.add_column("Role Family")
    role_table.add_column("Adjustment")
    for role, adj in weights.get("role_families", {}).items():
        role_table.add_row(role, f"{adj:+d}")
    console.print(role_table)

    kw_table = Table(title="Learned Keyword Weights")
    kw_table.add_column("Keyword")
    kw_table.add_column("Adjustment")
    for kw, adj in weights.get("keywords", {}).items():
        kw_table.add_row(kw, f"{adj:+d}")
    console.print(kw_table)


@app.command("sync-weights")
def sync_weights_command() -> None:
    _ensure_workspace()
    sync_weights()
    console.print("Synchronized learned weights from feedback history.")


from jobpipe.interfaces.cli.structured_employment import app as structured_employment_app
app.add_typer(structured_employment_app, name="structured-employment")

if __name__ == "__main__":
    app()
