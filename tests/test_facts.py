"""Regression coverage for deterministic fact extraction and conflict handling."""

import pytest

from jobpipe.catalog import load_search_profile
from jobpipe.classification import classify_seniority as classify_title_seniority
from jobpipe.experience import extract_experience_requirements
from jobpipe.facts import (build_fact_report, classify_role_family, classify_seniority,
                           extract_experience_min_years, extract_job_facts)
from jobpipe.models import ParsedJob, SearchProfile
from jobpipe.score import score_job_fit_v1


def test_experience_extraction_parses_common_phrases() -> None:
    cases = {
        "3+ years of experience": 3,
        "at least 2 years": 2,
        "5 years of experience": 5,
        "2-4 years in a similar role": 2,
    }

    for text, expected in cases.items():
        assert extract_experience_min_years(text) == expected


def test_seniority_classifier_uses_title_and_experience_signals() -> None:
    job = ParsedJob(
        title="Senior Staff Engineer",
        company="Acme",
        location="Remote",
        description="Responsible for leading architecture with 8+ years of experience.",
        raw_text="Senior Staff Engineer with 8+ years of experience.",
    )

    seniority, notes = classify_seniority(job)
    assert seniority == "staff"
    assert notes


def test_fact_report_flags_experience_mismatch_against_profile() -> None:
    profile = load_search_profile()
    job = ParsedJob(
        title="Senior Data Engineer",
        company="Acme",
        location="Remote",
        description="Python SQL ETL, 8+ years of experience, and team leadership.",
        raw_text="Senior Data Engineer role requiring 8+ years of experience.",
    )

    report = build_fact_report(job, profile)
    assert report.job.experience_min_years == 8
    assert report.profile is not None
    assert report.profile.experience_max_years == 4
    assert report.matched
    assert report.missing_mismatched
    assert report.concerns
    assert any("experience mismatch" in note for note in report.concerns)
    assert any("seniority concern" in note for note in report.concerns)
    assert report.score_adjustment < 0


def test_stripe_backend_role_does_not_get_junior_alignment_from_ambiguous_range() -> None:
    job = {
        "title": "Backend Engineer, Link",
        "company": "Stripe",
        "location": "Remote - United States",
        "remote": True,
        "description": (
            "Requirements: 2–10+ years of industry software engineering experience. "
            "You will mentor engineers and build backend services."
        ),
    }
    facts = extract_job_facts(job)
    profile = SearchProfile(name="junior preference", preferred_role_levels=["junior"])

    assert facts.experience_min_years == 2  # retained for eligibility assessment
    assert facts.seniority == "unknown"
    score, notes = score_job_fit_v1(job, profile=profile)
    assert 0 <= score <= 100
    assert not any("junior" in note.casefold() and ("boost" in note.casefold() or "alignment" in note.casefold())
                   for note in notes)


@pytest.mark.parametrize(("title", "description", "expected"), [
    ("Junior Backend Engineer", "2–10+ years of experience", "junior"),
    ("Backend Engineer", "Required qualifications: 3–5 years of experience", "mid"),
    ("Backend Engineer", "Required qualifications: 2–10+ years of experience", "unknown"),
])
def test_seniority_uses_explicit_level_or_unambiguous_experience(title, description, expected) -> None:
    assert classify_seniority({"title": title, "description": description})[0] == expected


def test_missing_seniority_stays_unknown_and_associate_comparison_is_not_entry() -> None:
    job = {
        "title": "Professional Services Technical Architect - West",
        "description": "You will work more independently than an associate consultant. Python and APIs are useful.",
    }
    assert classify_seniority(job)[0] == "unknown"
    assert classify_title_seniority(job["title"])[0] == "unknown"
    assert classify_title_seniority("Associate Software Engineer")[0] == "entry_level"


def test_architect_role_requires_direct_development_evidence() -> None:
    technical_only = {
        "title": "Technical Architect",
        "description": "Professional Services supports customers using Python, APIs, Terraform, and Git.",
    }
    hands_on = {
        "title": "Technical Architect",
        "description": "This role requires writing production code and testing software as a core responsibility.",
    }
    family, evidence, _ = classify_role_family(technical_only)
    assert family == "unknown"
    assert any("architect" in item.casefold() for item in evidence)
    family, evidence, _ = classify_role_family(hands_on)
    assert family == "software_engineer"
    assert any("explicit software-development duty" in item for item in evidence)
    assert classify_seniority(hands_on)[0] == "unknown"


def test_figma_experience_preference_and_required_minimum_are_distinguished() -> None:
    description = (
        "Required: 4+ years of professional Software Engineering experience shipping user-facing features or products.\n"
        "While it’s not required, it’s an added plus if you also have:\n"
        "2+ years of experience in a technical lead role, especially across multiple teams."
    )
    requirements = extract_experience_requirements(description)
    required = next(item for item in requirements if item.minimum == 4)
    optional_lead = next(item for item in requirements if item.minimum == 2)
    assert not required.preferred and not required.ambiguous
    assert optional_lead.preferred
    assert classify_seniority({"title": "Software Engineer - C++", "description": description})[0] == "mid"


def test_explicit_junior_title_conflicting_with_mandatory_experience_is_unknown() -> None:
    level, evidence = classify_seniority({
        "title": "Junior Software Engineer",
        "description": "Required qualifications: 8+ years of software engineering experience.",
    })
    assert level == "unknown"
    assert any("conflicting mandatory experience evidence" in item for item in evidence)
