"""Browser boundary contracts and pure Greenhouse URL validation."""
from __future__ import annotations

from typing import Any, Protocol
from urllib.parse import urlsplit
import re


GREENHOUSE_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io"}


class HumanIntervention(Exception):
    """Typed pause requiring a local human action before execution can resume."""

    def __init__(self, kind: str, message: str):
        self.kind, self.message = kind, message


def validate_greenhouse_url(url: str) -> str:
    """Validate and canonicalize the supported HTTPS Greenhouse job URL.

    Query and fragment values are removed before the URL is used as an
    application destination. Other hosts, credentials, and paths are rejected.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or host not in GREENHOUSE_HOSTS or parts.username or parts.password or parts.port not in {None, 443} or not parts.path:
        raise ValueError("Application destination is outside the supported Greenhouse-hosted form variant")
    if not re.fullmatch(r"/[A-Za-z0-9_-]+/jobs/[0-9]+(?:/application)?/?", parts.path):
        raise ValueError("Application destination path is not a supported Greenhouse job form")
    return parts._replace(query="", fragment="").geturl()


class BrowserAdapter(Protocol):
    """Boundary implemented by the visible browser driver used in execution."""

    def inspect(self, session_id: str, url: str) -> dict[str, Any]:
        """Inspect a form and return its supported controls and current values."""
        ...

    def fill(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]]) -> dict[str, Any]:
        """Fill supplied answers and uploads without activating Submit."""
        ...

    def submit(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str | None) -> dict[str, Any]:
        """Attempt only the separately approved form action and report evidence."""
        ...

    def inspect_confirmation(self, session_id: str, url: str) -> dict[str, Any]:
        """Read confirmation evidence without clicking or retrying submission."""
        ...

    def review_window(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str) -> None:
        """Open or refresh the visible form for human inspection."""
        ...

    def close(self, session_id: str) -> None:
        """Close the visible browser context associated with a session."""
        ...
