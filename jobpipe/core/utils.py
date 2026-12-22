"""Shared filesystem, serialization, and text-normalization helpers for JobPipe.

This module provides small, dependency-light utilities used throughout JobPipe.
It does not access the JobPipe database or read/write application data itself:
the path helpers only compute locations, and callers remain responsible for
creating or using those paths.

Public helpers:
    now_iso, root_dir, package_dir, data_dir, output_dir, db_path,
    load_yaml, dump_json, load_json, ensure_dir, slugify, normalize_text

Errors from filesystem access, YAML/JSON parsing, and JSON serialization are
generally propagated to the caller rather than suppressed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml


def now_iso() -> str:
    """Return the current UTC time as an ISO 8601 string.

    Microseconds are removed so timestamps have second-level precision. The
    result includes the UTC offset (``+00:00``). This function takes no input
    and does not raise for normal clock values.
    """
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def root_dir() -> Path:
    """Return the process's current working directory as a ``Path``.

    The value is resolved at call time, so it reflects any later working
    directory changes. The path is not created or validated.
    """
    return Path.cwd()


def package_dir() -> Path:
    """Return the absolute directory containing this module.

    This module lives under ``jobpipe/core``; returning its parent package
    keeps the workspace bootstrap pointed at the existing packaged resources.
    The path is not created or validated.
    """
    return Path(__file__).resolve().parents[1]


def data_dir() -> Path:
    """Return the conventional ``data`` directory under :func:`root_dir`.

    This only computes the path; it does not create the directory or check
    whether it exists.
    """
    return root_dir() / "data"


def output_dir() -> Path:
    """Return the conventional ``output`` directory under :func:`root_dir`.

    This only computes the path; it does not create the directory or check
    whether it exists.
    """
    return root_dir() / "output"


def db_path() -> Path:
    """Return the conventional SQLite database path ``jobpipe.db``.

    The path is rooted at :func:`root_dir` but is not opened, created, or
    validated here.
    """
    return root_dir() / "jobpipe.db"


def load_yaml(path: Path) -> Any:
    """Read and safely parse a UTF-8 YAML file.

    Args:
        path: Filesystem path to the YAML document.

    Returns:
        The value produced by ``yaml.safe_load``: commonly a dict or list, but
        potentially a scalar or ``None`` for an empty document.

    Raises:
        FileNotFoundError, OSError, UnicodeDecodeError: If the file cannot be
            read or decoded.
        yaml.YAMLError: If the contents are not valid YAML.
    """
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def dump_json(value: Any) -> str:
    """Serialize a value to a single-line JSON string.

    Non-ASCII characters are escaped because ``ensure_ascii=True`` is used;
    default separators and key ordering are left unchanged.

    Raises:
        TypeError: If ``value`` contains an object that is not JSON
            serializable.
    """
    return json.dumps(value, ensure_ascii=True)


def load_json(value: str | None) -> Any:
    """Parse a JSON string, treating a missing or empty value as an empty list.

    Args:
        value: JSON text, or ``None``/``""`` when no stored value is present.

    Returns:
        The decoded JSON value. For a falsy input this is ``[]`` (not
        ``None``); otherwise it may be any JSON-compatible type.

    Raises:
        json.JSONDecodeError: If non-empty input is not valid JSON.
    """
    if not value:
        return []
    return json.loads(value)


def ensure_dir(path: Path) -> None:
    """Create a directory and any missing parents if it does not already exist.

    Existing directories are accepted without error.

    Raises:
        OSError (including ``PermissionError``): If the directory cannot be
            created.
    """
    path.mkdir(parents=True, exist_ok=True)


def slugify(value: str) -> str:
    """Convert text to a lowercase, hyphen-separated slug.

    Alphanumeric characters are lowercased and kept; every other character is
    replaced with ``-``. Runs of hyphens are collapsed and leading/trailing
    hyphens are removed. Because ``str.isalnum`` is Unicode-aware, non-ASCII
    letters and digits are preserved. Returns ``"job"`` if no characters
    remain.
    """
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in value)
    return "-".join(part for part in cleaned.split("-") if part) or "job"


def normalize_text(value: str) -> str:
    """Collapse all whitespace in ``value`` to single spaces and trim ends.

    Whitespace-only input returns an empty string.
    """
    return " ".join(value.split())
