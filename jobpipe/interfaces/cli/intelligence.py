"""CLI boundary for the independent document-intelligence recipient."""
from pathlib import Path
import json

import typer

from jobpipe.core.errors import ServiceError
from jobpipe.discovery import independent_verification, intelligence, opportunities
from jobpipe.use_cases.services import validate_database

app = typer.Typer(help="Validate, import, and inspect Neon Crawler intelligence sidecars.")


def _run(operation, *args, **kwargs) -> None:
    """Print one machine-readable result and translate domain errors to CLI errors."""
    try:
        typer.echo(json.dumps(operation(*args, **kwargs), ensure_ascii=False, indent=2))
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command("validate")
def validate(bundle: Path) -> None:
    """Validate one sidecar without modifying the selected workspace."""
    _run(intelligence.validate_bundle, bundle)


@app.command("import")
def import_bundle(bundle: Path) -> None:
    """Import one sidecar after acquisition and structured dependencies exist."""
    validate_database()
    _run(intelligence.import_bundle, bundle)


@app.command("inspect")
def inspect(crawl_id: str | None = typer.Option(None, "--crawl-id"),
            record_id: str | None = typer.Option(None, "--record-id"),
            limit: int = typer.Option(100, min=1, max=500),
            offset: int = typer.Option(0, min=0)) -> None:
    """Read immutable observation history and the current projection."""
    validate_database()
    _run(intelligence.inspect, crawl_id, record_id, limit, offset)


@app.command("opportunities")
def opportunities_review(limit: int = typer.Option(100, min=1, max=500),
                         offset: int = typer.Option(0, min=0),
                         sort_by: str = typer.Option("rank", "--sort-by", "--sort"),
                         relevance: str | None = typer.Option(None),
                         eligibility: str | None = typer.Option(None),
                         availability: str | None = typer.Option(None),
                         source: str | None = typer.Option(None),
                         readiness: str | None = typer.Option(None),
                         classification: str | None = typer.Option(None),
                         min_fit: int | None = typer.Option(None, min=0, max=100),
                         max_fit: int | None = typer.Option(None, min=0, max=100),
                         exclude_irrelevant: bool = typer.Option(False, "--exclude-irrelevant/--include-irrelevant"),
                         as_json: bool = typer.Option(True, "--json/--no-json")) -> None:
    """List current independent employment evidence and unresolved blockers."""
    validate_database()
    value = opportunities.review_queue(limit=limit, offset=offset, sort_by=sort_by, relevance=relevance,
                                       eligibility=eligibility, availability=availability, source=source,
                                       readiness=readiness, classification=classification,
                                       min_fit=min_fit, max_fit=max_fit,
                                       include_irrelevant=not exclude_irrelevant)
    if as_json:
        typer.echo(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        from jobpipe.interfaces.cli.opportunities import render_queue
        render_queue(value)


@app.command("verify")
def verify(crawl_id: str, record_id: str) -> None:
    """Perform one bounded read-only availability request for a posting URL."""
    validate_database()
    _run(independent_verification.verify_record, crawl_id, record_id)


@app.command("verify-batch")
def verify_batch(limit: int = typer.Option(10, min=1, max=100), offset: int = typer.Option(0, min=0),
                 request_id: str | None = typer.Option(None, "--request-id"),
                 dry_run: bool = typer.Option(False, "--dry-run"),
                 authorize_network: bool = typer.Option(False, "--authorize-network", "--authorize-public-checks", "--authorize"),
                 max_requests: int = typer.Option(10, "--max-requests", "--requests", min=1, max=100),
                 concurrency: int = typer.Option(2, min=1, max=8),
                 runtime_seconds: int = typer.Option(60, "--runtime-seconds", "--runtime", "--max-runtime-seconds", min=1, max=300),
                 max_transfer_bytes: int = typer.Option(5 * 1024 * 1024, "--max-transfer-bytes", "--transfer-bytes", "--max-bytes", min=1024, max=50 * 1024 * 1024),
                 max_response_bytes: int = typer.Option(1024 * 1024, "--max-response-bytes", min=1024, max=4 * 1024 * 1024),
                 timeout_seconds: int = typer.Option(8, "--timeout-seconds", min=1, max=30),
                 target: list[str] = typer.Option([], "--target"),
                 include_related: bool = typer.Option(True, "--include-related/--no-include-related"),
                 refresh_fresh: bool = typer.Option(False, "--refresh-fresh")) -> None:
    """Run bounded read-only verification for promising opportunities."""
    validate_database()
    targets = []
    for value in target:
        if ":" not in value:
            typer.echo("invalid_arguments: Target must use CRAWL_ID:RECORD_ID format.", err=True)
            raise typer.Exit(1)
        crawl, record = value.split(":", 1)
        targets.append({"crawl_id": crawl.strip(), "record_id": record.strip()})
    _run(independent_verification.verify_batch, limit=limit, offset=offset, request_id=request_id,
         dry_run=dry_run, authorize_public_checks=authorize_network, max_requests=max_requests,
         concurrency=concurrency, runtime_seconds=runtime_seconds, max_transfer_bytes=max_transfer_bytes,
         max_response_bytes=max_response_bytes, timeout_seconds=timeout_seconds,
         targets=targets or None, include_related=include_related, refresh_fresh=refresh_fresh)


@app.command("verification-history")
def verification_history(crawl_id: str, record_id: str,
                         limit: int = typer.Option(20, min=1, max=100)) -> None:
    """Inspect persisted independent verification outcomes without page bodies."""
    validate_database()
    _run(independent_verification.history, crawl_id, record_id, limit)


@app.command("destination-review")
def destination_review(crawl_id: str, record_id: str, observation_id: str,
                       candidate_index: int, status: str, evidence: str) -> None:
    """Append a local human review of one observed application destination."""
    validate_database()
    _run(intelligence.review_destination, crawl_id, record_id, observation_id,
         candidate_index, status, evidence)


@app.command("prepare")
def prepare(crawl_id: str, record_id: str,
            package: bool = typer.Option(False, "--package", help="Also generate/reuse the deterministic local bundle.")) -> None:
    """Explicitly promote a reviewed discovery into the existing saved-job workflow."""
    validate_database()
    if package:
        _run(opportunities.prepare_opportunity, crawl_id, record_id, build_package=True)
    else:
        _run(opportunities.prepare_independent, crawl_id, record_id)


@app.command("prepare-batch")
def prepare_batch(target: list[str] = typer.Option([], "--target"),
                  request_id: str | None = typer.Option(None, "--request-id"),
                  dry_run: bool = typer.Option(False, "--dry-run"),
                  no_package: bool = typer.Option(False, "--no-package")) -> None:
    """Prepare a bounded batch of explicitly approved opportunities."""
    validate_database()
    targets = []
    for value in target:
        if ":" not in value:
            typer.echo("invalid_arguments: Target must use CRAWL_ID:RECORD_ID format.", err=True)
            raise typer.Exit(1)
        crawl, record = value.split(":", 1)
        targets.append({"crawl_id": crawl.strip(), "record_id": record.strip()})
    _run(opportunities.prepare_batch, targets=targets, request_id=request_id,
         dry_run=dry_run, build_package=not no_package)
