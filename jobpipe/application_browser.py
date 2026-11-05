"""Browser boundary contracts and pure Greenhouse URL validation."""
from __future__ import annotations

from typing import Any, Protocol
from urllib.parse import urlsplit
import re


GREENHOUSE_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io"}


class HumanIntervention(Exception):
    def __init__(self, kind: str, message: str):
        self.kind, self.message = kind, message


def validate_greenhouse_url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https" or host not in GREENHOUSE_HOSTS or parts.username or parts.password or parts.port not in {None, 443} or not parts.path:
        raise ValueError("Application destination is outside the supported Greenhouse-hosted form variant")
    if not re.fullmatch(r"/[A-Za-z0-9_-]+/jobs/[0-9]+(?:/application)?/?", parts.path):
        raise ValueError("Application destination path is not a supported Greenhouse job form")
    return parts._replace(query="", fragment="").geturl()


class BrowserAdapter(Protocol):
    def inspect(self, session_id: str, url: str) -> dict[str, Any]: ...
    def fill(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]]) -> dict[str, Any]: ...
    def submit(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str | None) -> dict[str, Any]: ...
    def inspect_confirmation(self, session_id: str, url: str) -> dict[str, Any]: ...
    def review_window(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str) -> None: ...
    def close(self, session_id: str) -> None: ...
