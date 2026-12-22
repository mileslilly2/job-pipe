"""Read-only parser for the historical Markdown applicant profile.

The parser is kept under applicant knowledge because it translates an old
profile document into unverified applicant facts. Application preparation may
consume these types, but applicant loading does not depend on packet generation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from jobpipe.applicant.models import ApplicantFacts
from jobpipe.core.utils import data_dir, load_yaml, normalize_text


@dataclass(frozen=True)
class ProfileProject:
    """A project title and its source bullets from the legacy profile."""

    title: str
    bullets: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BaseProfile:
    """Parsed résumé material before application-specific curation."""

    summary: str
    skills: list[str]
    projects: list[ProfileProject]
    education: list[str]
    employment: list[dict[str, Any]] = field(default_factory=list)
    verified: bool = False


def parse_base_profile(text: str) -> BaseProfile:
    """Parse the existing Markdown profile headings without inferring facts.

    Only summary prose, listed skills, project headings and bullets, and
    education bullets are retained. The caller remains responsible for marking
    imported material unverified.
    """
    summary_lines: list[str] = []
    skills: list[str] = []
    projects: list[ProfileProject] = []
    education: list[str] = []
    section = ""
    current_project: ProfileProject | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("## "):
            if current_project is not None:
                projects.append(current_project)
                current_project = None
            section = line[3:].strip().lower()
            continue
        if line.startswith("### ") and section == "projects":
            if current_project is not None:
                projects.append(current_project)
            current_project = ProfileProject(title=line[4:].strip())
            continue
        if section == "summary":
            summary_lines.append(line)
        elif section in {"core skills", "skills"} and line.startswith("- "):
            skills.append(line[2:].strip())
        elif section == "projects":
            if current_project is None:
                current_project = ProfileProject(title="Project highlights")
            if line.startswith("- "):
                current_project.bullets.append(line[2:].strip())
        elif section == "education" and line.startswith("- "):
            education.append(line[2:].strip())
    if current_project is not None:
        projects.append(current_project)
    return BaseProfile(summary=normalize_text(" ".join(summary_lines)), skills=skills,
                       projects=projects, education=education)


_parse_base_profile = parse_base_profile


def load_legacy_applicant(name: str | None = None) -> tuple[ApplicantFacts, dict[str, Any]]:
    """Load a named workspace profile using the existing path-safety rules."""
    selected = name or "candidate"
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", selected):
        raise ValueError("Applicant profile must be a registered local profile name, not a path.")
    path = data_dir() / "profiles" / f"{selected}.yaml"
    if not path.exists() and name is None:
        return ApplicantFacts(), {}
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError(f"Applicant profile {selected!r} is missing or unsafe.")
    raw = load_yaml(path)
    if not isinstance(raw, dict):
        raise ValueError("Candidate profile must be a YAML mapping.")
    return ApplicantFacts.model_validate(raw.get("eligibility", {})), raw
