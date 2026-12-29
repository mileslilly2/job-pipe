"""Operator-facing opportunity queue, verification, and preparation commands."""
from __future__ import annotations

import json
from typing import Any, Callable, Optional

import typer

from jobpipe.core.errors import ServiceError
from jobpipe.discovery import independent_verification, opportunities
import jobpipe.use_cases.services as services
from jobpipe.discovery.external_contracts import ExternalAcquisitionError

app = typer.Typer(help="Daily opportunity queue, evidence inspection, bounded verification, and preparation.")


def _json_default(value: Any) -> str:
    """Serialize deterministic local responses without Rich markup."""
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def _call(operation: Callable[..., dict[str, Any]], as_json: bool, render: Callable[[dict[str, Any]], None] | None = None, **kwargs: Any) -> None:
    """Validate workspace and map expected errors to concise CLI exit status."""
    try:
        services.validate_database()
        value = operation(**kwargs)
    except (ServiceError, ExternalAcquisitionError) as exc:
        code = getattr(exc, "code", "invalid_external_bundle")
        typer.echo(f"{code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    except (ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if as_json:
        typer.echo(_json_default(value))
    elif render is not None:
        render(value)
    else:
        typer.echo(_json_default(value))


def _call_raw(operation: Callable[..., dict[str, Any]], as_json: bool, render: Callable[[dict[str, Any]], None] | None = None, **kwargs: Any) -> None:
    """Call an operation that performs its own database validation."""
    try:
        value = operation(**kwargs)
    except (ServiceError, ExternalAcquisitionError) as exc:
        code = getattr(exc, "code", "invalid_external_bundle")
        typer.echo(f"{code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    except (ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if as_json:
        typer.echo(_json_default(value))
    elif render is not None:
        render(value)
    else:
        typer.echo(_json_default(value))


def render_queue(value: dict[str, Any]) -> None:
    """Render concise terminal-friendly opportunity rows with required fields."""
    counts = ", ".join(f"{key}={number}" for key, number in sorted(value.get("counts", {}).items())) or "none"
    typer.echo(f"Opportunity queue — {value['total']} match(es), showing {len(value['items'])}; {counts}")
    if not value["items"]:
        typer.echo("No opportunities match the selected filters.")
        return
    typer.echo("ID        DISCOVERY  FIT  RELEVANCE   ELIGIBILITY  AVAILABILITY          DESTINATION                  EMPLOYER — TITLE")
    for item in value["items"]:
        fit = item.get("fit_score")
        ident = item.get("record_id", "")[:8]
        discovery = item.get("discovery_id")
        relevance = item.get("occupational_relevance", "unknown")
        eligibility = item.get("hard_eligibility_status", "unknown")
        availability = item.get("availability_status", "unknown")
        destination = item.get("application_destination_readiness", "unknown")
        typer.echo(f"{ident:<9} {str(discovery if discovery is not None else '-'):<10} {str(fit if fit is not None else '-'):>3}  "
                   f"{relevance:<11} {eligibility:<12} {availability:<21} {destination:<28} "
                   f"{item.get('employer') or 'Unknown employer'} — {item.get('title') or 'Unknown title'}")
        typer.echo(f"          Next: {item.get('recommended_next_action')} | crawler record: {item.get('crawl_id')}:{item.get('record_id')}")
        if item.get("reasons"):
            typer.echo("          Why: " + "; ".join(item["reasons"][:3]))


def render_packages(value: dict[str, Any]) -> None:
    """Render existing prepared packages and explicit submission blockers."""
    typer.echo(f"Prepared opportunity packages — {value['total']} linked item(s), showing {len(value['items'])}")
    for item in value["items"]:
        typer.echo(f"job {item['job_id']} | {item.get('employer')} — {item.get('title')} | package: {item.get('complete')} | readiness: {item.get('submission_readiness')} | mode: {item.get('mode') or 'none'}")
        typer.echo(f"  Directory: {item.get('package_directory')} | Files: {', '.join(f['name'] for f in item.get('files', [])) or 'none'}")
        typer.echo(f"  Next: {item.get('readiness', {}).get('next_action')} | blockers: {', '.join(item.get('readiness', {}).get('blocking_facts', [])) or 'none'}")


def _record_args(crawl_id_value: str | None, record_id_value: str | None,
                 crawl_id_arg: str | None, record_id_arg: str | None) -> tuple[str, str]:
    """Resolve positional or option record identifiers consistently."""
    crawl_id = crawl_id_value or crawl_id_arg
    record_id = record_id_value or record_id_arg
    if not crawl_id or not record_id:
        raise ServiceError("invalid_arguments", "Provide CRAWL_ID and RECORD_ID (positional or --crawl-id/--record-id).")
    return crawl_id, record_id


def _parse_targets(values: list[str] | None) -> list[dict[str, str]] | None:
    """Parse repeated CRAWL_ID:RECORD_ID target values."""
    if not values:
        return None
    targets = []
    for value in values:
        if ":" not in value:
            raise ServiceError("invalid_arguments", "Targets must use CRAWL_ID:RECORD_ID format.")
        crawl, record = value.split(":", 1)
        targets.append({"crawl_id": crawl.strip(), "record_id": record.strip()})
    return targets


@app.callback(invoke_without_command=True)
def default_queue(
    ctx: typer.Context,
    limit: int = typer.Option(25, min=1, max=500),
    offset: int = typer.Option(0, min=0),
    sort_by: str = typer.Option("rank", "--sort-by", "--sort"),
    relevance: Optional[str] = typer.Option(None),
    eligibility: Optional[str] = typer.Option(None),
    availability: Optional[str] = typer.Option(None),
    source: Optional[str] = typer.Option(None),
    readiness: Optional[str] = typer.Option(None),
    classification: Optional[str] = typer.Option(None),
    min_fit: Optional[int] = typer.Option(None, min=0, max=100),
    max_fit: Optional[int] = typer.Option(None, min=0, max=100),
    exclude_irrelevant: bool = typer.Option(False, "--exclude-irrelevant/--include-irrelevant"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List the ranked opportunity queue when no subcommand is supplied."""
    if ctx.invoked_subcommand is not None:
        return
    _call(opportunities.review_queue, as_json, render_queue, limit=limit, offset=offset,
          sort_by=sort_by, relevance=relevance, eligibility=eligibility, availability=availability,
          source=source, readiness=readiness, classification=classification, min_fit=min_fit,
          max_fit=max_fit, include_irrelevant=not exclude_irrelevant)


@app.command("list")
def list_opportunities(
    limit: int = typer.Option(25, min=1, max=500),
    offset: int = typer.Option(0, min=0),
    sort_by: str = typer.Option("rank", "--sort-by", "--sort"),
    relevance: Optional[str] = typer.Option(None),
    eligibility: Optional[str] = typer.Option(None),
    availability: Optional[str] = typer.Option(None),
    source: Optional[str] = typer.Option(None),
    readiness: Optional[str] = typer.Option(None),
    classification: Optional[str] = typer.Option(None),
    min_fit: Optional[int] = typer.Option(None, min=0, max=100),
    max_fit: Optional[int] = typer.Option(None, min=0, max=100),
    exclude_irrelevant: bool = typer.Option(False, "--exclude-irrelevant/--include-irrelevant"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List ranked opportunities with independent evidence dimensions."""
    _call(opportunities.review_queue, as_json, render_queue, limit=limit, offset=offset,
          sort_by=sort_by, relevance=relevance, eligibility=eligibility, availability=availability,
          source=source, readiness=readiness, classification=classification, min_fit=min_fit,
          max_fit=max_fit, include_irrelevant=not exclude_irrelevant)


@app.command("inspect")
def inspect_opportunity(
    crawl_id_arg: Optional[str] = typer.Argument(None, metavar="CRAWL_ID"),
    record_id_arg: Optional[str] = typer.Argument(None, metavar="RECORD_ID"),
    crawl_id: Optional[str] = typer.Option(None, "--crawl-id"),
    record_id: Optional[str] = typer.Option(None, "--record-id"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Inspect one opportunity's supporting evidence and verification history."""
    try:
        crawl, record = _record_args(crawl_id, record_id, crawl_id_arg, record_id_arg)
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    _call(opportunities.opportunity_detail, as_json,
          lambda value: typer.echo(_json_default(value)), crawl_id=crawl, record_id=record)


@app.command("verify")
def verify_opportunity(
    crawl_id_arg: Optional[str] = typer.Argument(None, metavar="CRAWL_ID"),
    record_id_arg: Optional[str] = typer.Argument(None, metavar="RECORD_ID"),
    crawl_id: Optional[str] = typer.Option(None, "--crawl-id"),
    record_id: Optional[str] = typer.Option(None, "--record-id"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Perform one bounded read-only verification request for an opportunity."""
    try:
        crawl, record = _record_args(crawl_id, record_id, crawl_id_arg, record_id_arg)
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    _call(independent_verification.verify_record, as_json,
          lambda value: typer.echo(f"verification: {value['status']} ({value.get('reason') or 'no reason'}) bytes={value['bytes_read']}"),
          crawl_id=crawl, record_id=record)


@app.command("verify-batch")
def verify_batch(
    limit: int = typer.Option(10, min=1, max=100),
    offset: int = typer.Option(0, min=0),
    request_id: Optional[str] = typer.Option(None, "--request-id"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    authorize_network: bool = typer.Option(False, "--authorize-network", "--authorize-public-checks", "--authorize", help="Explicitly authorize bounded public GET verification."),
    max_requests: int = typer.Option(10, "--max-requests", "--requests", min=1, max=100),
    concurrency: int = typer.Option(2, min=1, max=8),
    runtime_seconds: int = typer.Option(60, "--runtime-seconds", "--runtime", "--max-runtime-seconds", min=1, max=300),
    max_transfer_bytes: int = typer.Option(5 * 1024 * 1024, "--max-transfer-bytes", "--transfer-bytes", "--max-bytes", min=1024, max=50 * 1024 * 1024),
    max_response_bytes: int = typer.Option(1024 * 1024, "--max-response-bytes", min=1024, max=4 * 1024 * 1024),
    timeout_seconds: int = typer.Option(8, "--timeout-seconds", min=1, max=30),
    target: list[str] = typer.Option([], "--target", help="Explicit CRAWL_ID:RECORD_ID target; repeatable."),
    include_related: bool = typer.Option(True, "--include-related/--no-include-related"),
    refresh_fresh: bool = typer.Option(False, "--refresh-fresh"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Verify a bounded batch of promising opportunities with explicit limits."""
    try:
        targets = _parse_targets(target)
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    _call(independent_verification.verify_batch, as_json,
          lambda value: typer.echo(f"Verification batch ({value['mode']}): selected={value['selected']} attempts={value['requests_attempted']} transfer_bytes={value['transfer_bytes']} results=" +
                                   ", ".join(f"{row.get('crawl_id','')[:6]}…:{row.get('record_id','')[:8]}={row.get('status')}" for row in value['results'])),
          limit=limit, offset=offset, request_id=request_id, dry_run=dry_run,
          authorize_public_checks=authorize_network, max_requests=max_requests, concurrency=concurrency,
          runtime_seconds=runtime_seconds, max_transfer_bytes=max_transfer_bytes,
          max_response_bytes=max_response_bytes, timeout_seconds=timeout_seconds,
          targets=targets, include_related=include_related, refresh_fresh=refresh_fresh)


@app.command("prepare")
def prepare_opportunity(
    crawl_id_arg: Optional[str] = typer.Argument(None, metavar="CRAWL_ID"),
    record_id_arg: Optional[str] = typer.Argument(None, metavar="RECORD_ID"),
    crawl_id: Optional[str] = typer.Option(None, "--crawl-id"),
    record_id: Optional[str] = typer.Option(None, "--record-id"),
    no_package: bool = typer.Option(False, "--no-package", help="Create the canonical saved entry without generating a bundle."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Prepare one reviewed opportunity using existing local bundle generation."""
    try:
        crawl, record = _record_args(crawl_id, record_id, crawl_id_arg, record_id_arg)
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    _call(opportunities.prepare_opportunity, as_json,
          lambda value: typer.echo(f"Prepared job {value['job_id']} | package: {value.get('package_directory') or 'not built'} | readiness: {value.get('submission_readiness')} | next: {value.get('next_action')}"),
          crawl_id=crawl, record_id=record, build_package=not no_package)


@app.command("prepare-batch")
def prepare_batch(
    target: list[str] = typer.Option([], "--target", help="Explicit approved CRAWL_ID:RECORD_ID target; repeatable."),
    request_id: Optional[str] = typer.Option(None, "--request-id"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    no_package: bool = typer.Option(False, "--no-package"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Prepare a bounded batch of explicitly approved opportunities."""
    try:
        targets = _parse_targets(target)
        if not targets:
            raise ServiceError("invalid_arguments", "Provide at least one explicit --target CRAWL_ID:RECORD_ID.")
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc
    _call(opportunities.prepare_batch, as_json,
          lambda value: typer.echo(f"Preparation batch ({value['mode']}): " + ", ".join(f"{row['crawl_id'][:6]}…:{row['record_id'][:8]}={row['status']}" for row in value['results'])),
          targets=targets, request_id=request_id, dry_run=dry_run, build_package=not no_package)


@app.command("packages")
def packages(
    limit: int = typer.Option(20, min=1, max=100),
    offset: int = typer.Option(0, min=0),
    discovery_id: Optional[int] = typer.Option(None, "--discovery-id", min=1),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Review generated application packages and unresolved submission blockers."""
    _call(opportunities.list_packages, as_json, render_packages,
          limit=limit, offset=offset, discovery_id=discovery_id)


@app.command("review-packages")
def review_packages(
    limit: int = typer.Option(20, min=1, max=100),
    offset: int = typer.Option(0, min=0),
    discovery_id: Optional[int] = typer.Option(None, "--discovery-id", min=1),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Alias for reviewing existing application packages."""
    packages(limit=limit, offset=offset, discovery_id=discovery_id, as_json=as_json)
