"""Human-accessible workflow inspection and recovery, using the public service."""
from pathlib import Path
from typing import Any, Callable
import json
import typer
import jobpipe.workflows.runs as workflows
from jobpipe.workflows.models import SearchInput

app = typer.Typer(help="Persistent agent-independent search, selection, preparation and review.")


def output(operation: Callable[..., dict[str, Any]], as_json: bool, **kwargs: Any) -> None:
    """Render a workflow result consistently and map expected errors to exit status."""
    try:
        value = operation(**kwargs)
    except (ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    # Both forms retain the complete structured evidence; JSON is stable for clients.
    typer.echo(json.dumps(value, ensure_ascii=False, indent=None if as_json else 2))


@app.command("search")
def search(request: Path = typer.Option(..., "--request", exists=True, dir_okay=False), as_json: bool = typer.Option(False, "--json")) -> None:
    """Validate a JSON request file and start its bounded workflow."""
    arguments = SearchInput.model_validate_json(request.read_text(encoding="utf-8"))
    output(workflows.search_opportunities, as_json, **arguments.model_dump())


@app.command("results")
def results(run_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    """Display the persisted shortlist for one run."""
    output(workflows.get_search_results, as_json, run_id=run_id)


@app.command("status")
def status(run_id: str = typer.Argument(None), as_json: bool = typer.Option(False, "--json")) -> None:
    """Display one workflow's state or recent run summaries."""
    output(workflows.get_workflow_status, as_json, run_id=run_id)


@app.command("select")
def select(run_id: str, selected: list[int] = typer.Option([], "--selected"), skipped: list[int] = typer.Option([], "--skipped"), as_json: bool = typer.Option(False, "--json")) -> None:
    """Record explicit local human selections for preparation only."""
    output(workflows.select_opportunities, as_json, run_id=run_id, selected_ids=selected, skipped_ids=skipped,
           selection_source="trusted_local_cli", preparation_scope="prepare_only")


@app.command("prepare")
def prepare(run_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    """Prepare selected application materials without authorizing submission."""
    output(workflows.prepare_selected_applications, as_json, run_id=run_id)


@app.command("review")
def review(run_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    """Show prepared materials and blockers for local review."""
    output(workflows.get_review_queue, as_json, run_id=run_id)


@app.command("resume")
def resume(run_id: str, as_json: bool = typer.Option(False, "--json")) -> None:
    """Resume bounded interrupted search or preparation work."""
    output(workflows.resume_workflow, as_json, run_id=run_id)


@app.command("submit")
def submit(run_id: str, session: list[str] = typer.Option(..., "--session"), as_json: bool = typer.Option(False, "--json")) -> None:
    """Submit only the specified sessions with current separate approvals."""
    output(workflows.submit_authorized_applications, as_json, run_id=run_id, session_ids=session)
