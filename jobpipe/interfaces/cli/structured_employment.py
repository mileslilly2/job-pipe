"""CLI boundary for structured employment export staging and indexing."""
from pathlib import Path
import json
import typer

from jobpipe.discovery import structured_employment as structured
from jobpipe.core.errors import ServiceError
from jobpipe.use_cases.services import validate_database

app = typer.Typer(help="Validate and stage structured employment exports.")


def _run(operation, *args):
    """Print machine-readable results and render expected service failures."""
    try:
        typer.echo(json.dumps(operation(*args), ensure_ascii=False, indent=2))
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command("validate")
def validate(bundle: Path, as_json: bool = typer.Option(False, "--json")) -> None:
    """Validate one structured export without changing workspace state."""
    _run(structured.validate_bundle, bundle)


@app.command("import")
def import_bundle(bundle: Path, as_json: bool = typer.Option(False, "--json")) -> None:
    """Stage a verified structured export slice transactionally."""
    validate_database()
    _run(structured.import_bundle, bundle)


@app.command("integrate")
def integrate(as_json: bool = typer.Option(False, "--json")) -> None:
    """Resolve staged references and index sufficiently identified observations."""
    validate_database()
    _run(structured.integrate)


@app.command("inspect")
def inspect(as_json: bool = typer.Option(False, "--json")) -> None:
    """Show structured records, evidence, import receipts and cursors."""
    validate_database()
    _run(structured.inspect)


@app.command("assess")
def assess(discovery_id: int, as_json: bool = typer.Option(False, "--json")) -> None:
    """Assess a discovery provisionally using the selected applicant profile."""
    validate_database()
    _run(structured.assess, discovery_id)


@app.command("stats")
def stats(as_json: bool = typer.Option(False, "--json")) -> None:
    """Summarize staged employment and missing destinations by source host."""
    validate_database()
    _run(structured.statistics)


@app.command("review")
def review(crawl_id: str, record_id: str, status: str, note: str,
           as_json: bool = typer.Option(False, "--json")) -> None:
    """Record a sourced manual content review; this never verifies availability."""
    validate_database()
    _run(structured.record_review, crawl_id, record_id, status, note)
