"""CLI boundary for the independent document-intelligence recipient."""
from pathlib import Path
import json

import typer

from jobpipe.core.errors import ServiceError
from jobpipe.discovery import independent_verification, intelligence, opportunities
from jobpipe.use_cases.services import validate_database

app = typer.Typer(help="Validate, import, and inspect Neon Crawler intelligence sidecars.")


def _run(operation, *args) -> None:
    """Print one machine-readable result and translate domain errors to CLI errors."""
    try:
        typer.echo(json.dumps(operation(*args), ensure_ascii=False, indent=2))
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
                         offset: int = typer.Option(0, min=0)) -> None:
    """List current independent employment evidence and unresolved blockers."""
    validate_database()
    _run(opportunities.review_queue, limit, offset)


@app.command("verify")
def verify(crawl_id: str, record_id: str) -> None:
    """Perform one bounded read-only availability request for a posting URL."""
    validate_database()
    _run(independent_verification.verify_record, crawl_id, record_id)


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
def prepare(crawl_id: str, record_id: str) -> None:
    """Explicitly promote a reviewed discovery into the existing saved-job workflow."""
    validate_database()
    _run(opportunities.prepare_independent, crawl_id, record_id)
