"""Export tracked application history to the configured local output folder."""

from __future__ import annotations

from pathlib import Path

from jobpipe.core.persistence import export_applications_csv
from jobpipe.core.utils import output_dir


def export_tracker_csv() -> Path:
    """Write the existing tracker export and return its output path.

    Returns:
        Path: The generated CSV path under Job-Pipe's configured output folder.
    """
    return export_applications_csv(output_dir() / "applications.csv")
