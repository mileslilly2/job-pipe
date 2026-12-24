"""CLI operations for validating and inspecting external acquisition staging."""
from __future__ import annotations

import json
from pathlib import Path

import typer

from jobpipe.discovery import external_acquisition as acquisition
from jobpipe.core.errors import ServiceError
from jobpipe.use_cases.services import validate_database

app = typer.Typer(help="Validate, import, and inspect Neon Crawler acquisition exports.")


def _emit(value: object, as_json: bool) -> None:
    """Write one operation result as stable human or machine-readable output."""
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2) if as_json else str(value))


def _run(operation, *args, **kwargs):
    """Render expected local service errors without a Python traceback."""
    try:
        return operation(*args, **kwargs)
    except ServiceError as exc:
        typer.echo(f"{exc.code}: {exc}", err=True)
        raise typer.Exit(1) from exc


@app.command("validate")
def validate(bundle: Path, as_json: bool = typer.Option(False, "--json")) -> None:
    """Validate a local export bundle without changing the database."""
    _emit(_run(acquisition.validate_bundle, bundle), as_json)


@app.command("import")
def import_bundle(bundle: Path, as_json: bool = typer.Option(False, "--json")) -> None:
    """Import one independently verified export slice into staging."""
    validate_database()
    _emit(_run(acquisition.import_bundle, bundle), as_json)


@app.command("history")
def history(limit: int = typer.Option(100, min=1, max=500), as_json: bool = typer.Option(False, "--json")) -> None:
    """List bounded export import history."""
    validate_database()
    _emit(_run(acquisition.history, limit), as_json)


@app.command("documents")
def documents(crawl_id: str, limit: int = typer.Option(100, min=1, max=500), offset: int = typer.Option(0, min=0),
              as_json: bool = typer.Option(False, "--json")) -> None:
    """List acquired document attempts without returning retained body bytes."""
    validate_database()
    _emit(_run(acquisition.documents, crawl_id, limit, offset), as_json)


@app.command("show")
def show(crawl_id: str, attempt_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    """Inspect one acquisition attempt and retained-content availability."""
    validate_database()
    _emit(_run(acquisition.inspect_document, crawl_id, attempt_id), as_json)


@app.command("provenance")
def provenance(crawl_id: str, limit: int = typer.Option(100, min=1, max=500), offset: int = typer.Option(0, min=0),
               as_json: bool = typer.Option(False, "--json")) -> None:
    """Inspect seed provenance and bounded acquired link edges for a crawl."""
    validate_database()
    _emit(_run(acquisition.provenance, crawl_id, limit, offset), as_json)


@app.command("cursors")
def cursors(crawl_id: str = typer.Option(None, "--crawl-id"), as_json: bool = typer.Option(False, "--json")) -> None:
    """Show independent source, document, and link cursor checkpoints."""
    validate_database()
    _emit(_run(acquisition.cursors, crawl_id), as_json)


@app.command("stats")
def stats(as_json: bool = typer.Option(False, "--json")) -> None:
    """Summarize external acquisition staging without affecting discovery counts."""
    validate_database()
    _emit(_run(acquisition.statistics), as_json)
