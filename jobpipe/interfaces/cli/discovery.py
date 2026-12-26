"""Local CLI adapters for discovery and inbox services."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional
import typer
import jobpipe.core.persistence as db
import jobpipe.discovery.index as discovery_index
import jobpipe.inbox.service as inbox
import jobpipe.use_cases.services as services
import jobpipe.discovery.verification as verification

discovery_app = typer.Typer(help="Search and maintain the local discovery index.")
discoveries_app = typer.Typer(help="Verify indexed postings against their authoritative ATS.")
inbox_app = typer.Typer(help="Manage the optional read-only employment inbox.")

@discoveries_app.command("verify")
def verify(discovery_id: int = typer.Argument(..., min=1), as_json: bool = typer.Option(False, "--json")) -> None:
    """Verify one indexed discovery against its authoritative public source."""
    _output(_run(verification.verify_discovery, discovery_id), as_json)

@discoveries_app.command("verify-batch")
def verify_batch(limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0), as_json: bool = typer.Option(False, "--json")) -> None:
    """Verify one bounded page of discoveries without changing their identity."""
    import jobpipe.core.persistence as db
    from jobpipe.discovery.verification import status
    with db.connect(mode="ro") as conn:
        rows = conn.execute("SELECT id FROM discovered_jobs WHERE id>? ORDER BY id LIMIT ?", (offset, limit)).fetchall()
    items = []
    for row in rows:
        current = status(int(row[0]))
        if current["status"] != "verified_active" or current.get("stale"):
            items.append(verification.verify_discovery(int(row[0])))
    _output({"items": items, "total": len(items)}, as_json)


def _output(value, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(value, ensure_ascii=False, indent=2))
    elif isinstance(value, dict) and "items" in value:
        for item in value["items"]:
            if "discovery_id" in item:
                typer.echo(f"{item['discovery_id']}: {item.get('title') or 'Untitled'} — {item.get('company') or 'Unknown company'} ({item.get('discovery_status')})")
                if item.get("fit_score") is not None:
                    typer.echo(f"  Fit {item['fit_score']} · application {item.get('application_status') or 'untracked'}"
                               f" · method {item.get('application_method', 'unknown')}")
                if item.get("sources"):
                    typer.echo("  Sources: " + ", ".join(item["sources"]))
                if item.get("review_url") and not discovery_index.best_application_url(item):
                    typer.echo("  Review URL: " + item["review_url"])
                elif item.get("apply_url") or item.get("source_url"):
                    typer.echo("  URL: " + (discovery_index.best_application_url(item) or "unavailable"))
                if item.get("missing_fields"):
                    typer.echo("  Missing: " + ", ".join(item["missing_fields"]))
            else:
                typer.echo(json.dumps(item, ensure_ascii=False))
        typer.echo(f"{value['total']} result(s)")
    else:
        typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


def _run(operation, *args, **kwargs):
    try:
        services.validate_database()
        return operation(*args, **kwargs)
    except services.ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc


@discovery_app.command("search")
def search(query: str = typer.Argument(None), company: str = None, role_family: str = None,
           source: str = None, location: str = None, employment_type: str = None,
           discovery_status: str = None, filter_outcome: str = None,
           sort_by: str = typer.Option("relevance"), include_eligibility: bool = False,
           remote: Optional[bool] = typer.Option(None, "--remote/--not-remote"),
           date_from: str = None, date_to: str = None,
           title: str = None, skill: str = None, posted_since: str = None,
           application_status: str = None, min_fit: int = typer.Option(None, min=0, max=100),
           shortlist: bool = False, remote_country: str = None,
           limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0),
           as_json: bool = typer.Option(False, "--json")) -> None:
    """Search the full discovery corpus, or rank job leads for manual review."""
    value = _run(discovery_index.search, query=query, company=company, role_family=role_family, source=source,
                 location=location, employment_type=employment_type, discovery_status=discovery_status,
                 filter_outcome=filter_outcome, limit=limit, offset=offset, include_private=True,
                 sort_by=sort_by, include_eligibility=include_eligibility, remote=remote, date_from=date_from, date_to=date_to,
                 title=title, skill=skill, posted_since=posted_since, application_status=application_status,
                 min_fit=min_fit, shortlist=shortlist, remote_country=remote_country)
    _output(value, as_json)


@discovery_app.command("show")
def show(discovery_id: int = typer.Argument(..., min=1), limit: int = typer.Option(20, min=1, max=100),
         offset: int = typer.Option(0, min=0), as_json: bool = typer.Option(False, "--json")) -> None:
    value = _run(discovery_index.get_discovery, discovery_id, include_private=True)
    value["evidence"] = _run(discovery_index.get_evidence, discovery_id, include_private=True, limit=limit, offset=offset)
    _output(value, as_json)


@discovery_app.command("status")
def discovery_status(run_id: int = typer.Option(None, min=1), as_json: bool = typer.Option(False, "--json")) -> None:
    """Report source-run measurements and the visible opportunity corpus."""
    _output(_run(services.get_discovery_status, run_id, include_private=True, include_eligibility=True), as_json)


@discovery_app.command("sources")
def sources(as_json: bool = typer.Option(False, "--json")) -> None:
    _run(services.validate_database)
    rows = db.fetch_all("SELECT source_type,source_id,count(*) AS observations,count(DISTINCT discovery_id) AS discoveries FROM job_observations GROUP BY source_type,source_id ORDER BY source_type,source_id")
    _output({"items": [dict(r) for r in rows], "total": len(rows)}, as_json)


@discovery_app.command("reindex")
def reindex() -> None:
    _output(_run(discovery_index.reindex), False)


@discovery_app.command("check")
def check() -> None:
    _output(_run(discovery_index.check), False)


@discovery_app.command("promote")
def promote(discovery_id: int = typer.Argument(..., min=1), as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(discovery_index.promote, discovery_id), as_json)


@discovery_app.command("report-link")
def report_link(discovery_id: int = typer.Argument(..., min=1),
                status: str = typer.Option(..., "--status", help="open, dead, or unknown"),
                note: str = typer.Option("", "--note"), url: str = typer.Option(None, "--url"),
                as_json: bool = typer.Option(False, "--json")) -> None:
    """Record local user evidence without changing application or ATS status."""
    from jobpipe.workflows.shortlist import report_link as record
    _output(_run(record, discovery_id, status, note, url=url), as_json)


@discovery_app.command("verify")
def verify(discovery_id: int = typer.Argument(..., min=1), dry_run: bool = typer.Option(False, "--dry-run"),
           as_json: bool = typer.Option(False, "--json")) -> None:
    """Resolve and verify one direct supported ATS reference."""
    _run(services.validate_database)
    _output(_run(verification.verify_discovery, discovery_id, dry_run=dry_run), as_json)


@discovery_app.command("verify-batch")
def verify_batch(limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0),
                 deadline_seconds: int = typer.Option(60, min=1, max=120, help="Total batch deadline in seconds."),
                 dry_run: bool = typer.Option(False, "--dry-run"), as_json: bool = typer.Option(False, "--json")) -> None:
    """Verify a stable, bounded page of discoveries."""
    _run(services.validate_database)
    _output(_run(verification.batch, limit, offset, dry_run=dry_run, deadline_seconds=deadline_seconds), as_json)


@discovery_app.command("verification-status")
def verification_status(discovery_id: int = typer.Argument(..., min=1),
                        as_json: bool = typer.Option(False, "--json")) -> None:
    _run(services.validate_database)
    _output(_run(verification.status, discovery_id), as_json)


@discovery_app.command("verification-evidence")
def verification_evidence(discovery_id: int = typer.Argument(..., min=1),
                          as_json: bool = typer.Option(False, "--json")) -> None:
    _run(services.validate_database)
    _output(_run(verification.evidence, discovery_id), as_json)


@discovery_app.command("verified")
def verified(limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0, max=10000),
             eligibility_status: str = typer.Option("all", "--eligibility-status"),
             as_json: bool = typer.Option(False, "--json")) -> None:
    """Show a bounded evidence-backed opportunity review list."""
    _run(services.validate_database)
    _output(_run(verification.shortlist, limit, offset, eligibility_status), as_json)


@inbox_app.command("connect")
def connect(client_secrets: Path = typer.Option(..., "--client-secrets", help="Google desktop OAuth client JSON.")) -> None:
    _output(_run(inbox.connect, client_secrets), False)


@inbox_app.command("disconnect")
def disconnect() -> None:
    _output(_run(inbox.disconnect), False)


@inbox_app.command("status")
def status(as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(inbox.status), as_json)


@inbox_app.command("configure")
def configure(query: str = typer.Option(inbox.DEFAULT_QUERY, "--query"), label: list[str] = typer.Option(None, "--label")) -> None:
    _output(_run(inbox.configure, query, label or []), False)


@inbox_app.command("sync")
def sync(days: int = typer.Option(30, min=1, max=90), dry_run: bool = False,
         max_messages: int = typer.Option(200, min=1, max=1000),
         query: str = typer.Option(None, "--query"), label: list[str] = typer.Option(None, "--label"),
         as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(inbox.sync, days=days, dry_run=dry_run, max_messages=max_messages, query=query, labels=label or None), as_json)


@inbox_app.command("events")
def events(event_type: str = None, review_status: str = None, job_id: int = None,
           limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0),
           as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(inbox.events, event_type=event_type, review_status=review_status, job_id=job_id, limit=limit, offset=offset), as_json)


@inbox_app.command("extraction-audit")
def extraction_audit(sample: int = typer.Option(10, min=0, max=100), as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(inbox.extraction_audit, sample=sample), as_json)


@inbox_app.command("reprocess")
def reprocess(dry_run: bool = False, limit: int = typer.Option(50, min=1, max=1000),
              offset: int = typer.Option(0, min=0), as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(inbox.reprocess, dry_run=dry_run, limit=limit, offset=offset), as_json)


@inbox_app.command("messages")
def messages(limit: int = typer.Option(20, min=1, max=100), offset: int = typer.Option(0, min=0),
             as_json: bool = typer.Option(False, "--json")) -> None:
    _output(_run(inbox.messages, limit=limit, offset=offset), as_json)


@inbox_app.command("purge")
def purge(message_id: str = typer.Option(None, "--message-id"), all_messages: bool = typer.Option(False, "--all")) -> None:
    if bool(message_id) == all_messages:
        typer.echo("Choose exactly one of --message-id or --all.", err=True)
        raise typer.Exit(2)
    _output(_run(inbox.purge, message_id), False)


@inbox_app.command("reset")
def reset(forget_suppression: bool = typer.Option(False, "--forget-suppression"),
          forget_account: bool = typer.Option(False, "--forget-account")) -> None:
    if not forget_suppression:
        typer.echo("Pass --forget-suppression to permit previously purged messages to be imported again.", err=True)
        raise typer.Exit(2)
    _output(_run(inbox.reset, forget_account=forget_account), False)
