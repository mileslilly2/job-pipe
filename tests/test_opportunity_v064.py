"""Focused v0.6.4 opportunity yield, assessment, verification, and preparation regressions."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path

import pytest
import yaml

from jobpipe import db
from jobpipe.applicant.models import ApplicantFacts
from jobpipe.core.models import SearchProfile
from jobpipe.core.persistence.database import connect, initialize_schema
from jobpipe.core.errors import ServiceError
from jobpipe.discovery import dedup, independent_verification, index, opportunities
from jobpipe.discovery.external_contracts import ExternalAcquisitionError
from jobpipe.discovery.opportunity_actions import request_hash
from jobpipe.interfaces.cli.app import app
from jobpipe.use_cases.initialize import init_database


@pytest.fixture()
def opportunity_workspace(tmp_path, monkeypatch):
    """Disposable workspace with synthetic verified candidate/profile configuration."""
    monkeypatch.chdir(tmp_path)
    for name in ("data", "role_packs", "templates"):
        src = Path(__file__).resolve().parents[1] / "jobpipe" / name
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
        for item in src.rglob("*"):
            if item.is_file():
                target = tmp_path / name / item.relative_to(src)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(item.read_bytes())
    (tmp_path / "profile.md").write_text("# Base Profile\n\n## Summary\nSynthetic Python automation developer with SQL testing projects.\n\n## Core Skills\n- Python\n- SQL\n- Playwright\n\n## Projects\n### Synthetic automation project\n- Built a synthetic automation pipeline.\n\n## Education\n- Synthetic Community College | Coursework | 2020 - 2021\n", encoding="utf-8")
    (tmp_path / "data/search_profiles.yaml").write_text(yaml.safe_dump([
        {"name": "miles", "active_goal": "get_employed_fast",
         "preferred": ["backend_api", "python_automation", "data_engineer"],
         "acceptable": ["qa_automation", "technical_support", "ai_evaluation"],
         "avoid": ["legal_counsel", "physician", "truck_driver"],
         "positive_keywords": ["python", "sql", "api", "automation", "typescript", "data engineering"],
         "negative_keywords": ["sales", "marketing"],
         "preferred_locations": ["Remote US", "United States"], "allowed_locations": ["Canada"],
         "preferred_work_styles": ["remote", "hybrid"], "preferred_role_levels": ["junior", "entry", "mid"],
         "excluded_levels": ["senior", "staff", "principal", "manager", "director"]}
    ]))
    (tmp_path / "data/profiles/candidate.yaml").write_text(yaml.safe_dump({
        "profile": {"name": "Synthetic Applicant", "email": "synthetic@example.invalid",
                    "location": "Synthetic City, ST", "summary": "Synthetic Python automation developer."},
        "skills": {"programming": ["Python", "Typescript", "SQL"], "tools": ["Git", "Playwright"]},
        "projects": [{"name": "Synthetic automation project", "technologies": ["Python", "SQLite"],
                      "description": "Built synthetic automation.", "bullets": ["Built a synthetic automation pipeline."]}],
        "experience": [], "education": [], "constraints": {"dealbreakers": ["unpaid", "commission only"]},
        "eligibility": {
            "residence_country": {"value": "US", "verified": True, "evidence": "Synthetic verified residence."},
            "residence_state": {"value": "WV", "verified": True, "evidence": "Synthetic verified state."},
            "citizenship_countries": {"value": ["US"], "verified": True, "evidence": "Synthetic verified citizenship."},
            "work_authorizations": [{"country": "US", "authorized": True, "sponsorship_required": False,
                                     "verified": True, "evidence": "Synthetic verified work authorization."}],
        },
    }))
    init_database()
    return tmp_path


def _hash(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _candidate(kind: str, url: str | None = None, email: str | None = None,
               label: str = "Apply", verified: bool = False) -> dict:
    return {"type": kind, "url": url, "email": email, "label": label,
            "preferred": kind in {"direct_application_url", "application_form", "external_recruitment_portal", "application_email"},
            "preference_reason": None, "functionality_verified": verified,
            "evidence": {"mechanism": "synthetic", "locator": "fixture"}}


def _observation(record: dict, *, status: str = "accessible_unknown",
                 temporal: dict | None = None, geography: dict | None = None,
                 destinations: list[dict] | None = None, observed_at: str | None = None) -> dict:
    stamp = observed_at or datetime.now(timezone.utc).isoformat()
    geo = {"workplace_location": None, "remote_arrangement": "unknown", "permitted_locations": [],
           "excluded_locations": [], "timezone_restrictions": [], "work_authorization": [],
           "relocation": [], "travel": [], "evidence": []}
    geo.update(geography or {})
    temp = {"publication": [], "updated": [], "deadline": [], "expiration": [], "closure": [],
            "rolling_application": False}
    temp.update(temporal or {})
    return {"id": _hash("observation", record["id"], status, observed_at),
            "record_id": record["id"], "source": record["source"], "observed_at": stamp,
            "availability": {"status": status, "observed_at": stamp, "source_observed_at": stamp,
                             "evidence": [], "application_destination_present": bool(destinations)},
            "application_destinations": destinations or [], "temporal": temp, "geography": geo,
            "quality": {"provenance": {"complete": True}}, "diagnostics": []}


def add_opportunity(crawl_id: str, number: int, *, title: str, employer: str,
                    description: str, location: str = "Remote, United States",
                    url: str | None = None, availability: str = "accessible_unknown",
                    temporal: dict | None = None, geography: dict | None = None,
                    destinations: list[dict] | None = None, validation: str = "valid",
                    assessment: str = "individual", discovery_id: int | None = None,
                    expected_availability: str | None = None) -> dict:
    """Insert one synthetic structured employment record and observation."""
    url = url or f"https://careers.example.test/{crawl_id[:6]}/{number}"
    record_id = _hash("record", crawl_id, number, url)
    record = {
        "id": record_id, "extraction_id": _hash("attempt", record_id), "extracted_at": datetime.now(timezone.utc).isoformat(),
        "source": {"crawl_id": crawl_id, "document_id": _hash("document", record_id),
                   "acquisition_id": _hash("acq", record_id), "source_url": url,
                   "acquired_at": datetime.now(timezone.utc).isoformat(),
                   "content_hash": _hash("content", record_id), "retained": True},
        "extractor": {"id": "employment", "version": "1.0.0", "schema": "employment", "schema_version": 1},
        "config_hash": "0" * 64, "revision": "", "locator": f"json-ld:{number}",
        "validation": validation, "assessment": assessment,
        "diagnostics": [], "evidence": {"description": [{"kind": "observed", "locator": "fixture",
            "mechanism": "json-ld", "normalized": description, "original": description,
            "selected": True, "warning": None}]},
        "values": {"external_id": None, "title": title, "employer": employer,
                   "location": location, "description": description, "remote_work": None,
                   "geographic_restrictions": None, "employment_type": None, "compensation": None,
                   "compensation_currency": None, "experience": None, "education": None,
                   "skills": None, "application_url": None, "posting_date": None,
                   "expiration_date": None, "availability": expected_availability},
    }
    with closing(connect(mode="rw")) as conn, conn:
        if discovery_id is None:
            discovery_id, _ = index.add_observation(
                conn, {"company": employer, "title": title, "location": location,
                       "source_url": url, "description": description,
                       "provider": "external_structured", "sources": [f"neon:{crawl_id}"]},
                source_type="external_structured", source_id=f"neon:{crawl_id}",
                document_id=record_id, use_url_identity=False)
        conn.execute("INSERT INTO structured_records(crawl_id,id,extraction_id,record_json,discovery_id,resolution) VALUES(?,?,?,?,?,?)",
                     (crawl_id, record_id, record["extraction_id"], json.dumps(record, sort_keys=True), discovery_id, "integrated"))
        observation = _observation(record, status=availability, temporal=temporal,
                                   geography=geography, destinations=destinations)
        conn.execute("""INSERT INTO intelligence_observations
            (crawl_id,id,record_id,observed_at,source_document_id,analyzer_id,analyzer_version,record_json)
            VALUES(?,?,?,?,?,?,?,?)""",
            (crawl_id, observation["id"], record_id, observation["observed_at"],
             record["source"]["document_id"], "employment", "1.0.0", json.dumps(observation, sort_keys=True)))
    return {"crawl_id": crawl_id, "record_id": record_id, "discovery_id": discovery_id, "url": url}


def verified_applicant(**overrides) -> ApplicantFacts:
    """Build one verified synthetic applicant for direct eligibility tests."""
    raw = {
        "residence_country": {"value": "US", "verified": True, "evidence": "Synthetic residence."},
        "residence_state": {"value": "WV", "verified": True, "evidence": "Synthetic state."},
        "citizenship_countries": {"value": ["US"], "verified": True, "evidence": "Synthetic citizenship."},
        "work_authorizations": [{"country": "US", "authorized": True, "sponsorship_required": False,
                                 "verified": True, "evidence": "Synthetic work authorization."}],
        "professional_experience_years": {"value": 2.0, "verified": True, "evidence": "Synthetic verified years."},
        "credentials": {"value": [], "verified": True, "evidence": "No professional license recorded."},
    }
    raw.update(overrides)
    return ApplicantFacts.model_validate(raw)


def test_occupational_relevance_excludes_irrelevant_but_recognizes_related_titles(opportunity_workspace):
    profile = SearchProfile.model_validate({
        "name": "synthetic", "preferred": ["backend_api", "data_engineering"],
        "acceptable": ["technical_support", "ai_evaluation"], "avoid": ["legal_counsel"],
        "positive_keywords": ["python", "api", "automation", "typescript"],
    })
    from jobpipe.assessment.opportunity_assessment import classify_occupational_relevance
    cases = [
        ({"title": "Head of Sales", "description": "Build sales pipeline and close deals. Use our API and AI tools."}, "irrelevant"),
        ({"title": "Paralegal", "description": "SerpApi has been created by engineers for engineers."}, "irrelevant"),
        ({"title": "Commercial & Product Counsel", "description": "Legal review."}, "irrelevant"),
        ({"title": "Accountant", "description": "Prepare monthly accounting reconciliations."}, "irrelevant"),
        ({"title": "Machine Operator Jr Packaging - 1st shift - Bread", "description": "Operate packaging machinery."}, "irrelevant"),
        ({"title": "Forward Deployed Engineer - Integrations & Customer Success (f/m/d)",
          "description": "Build Python integrations and agentic AI workflows for customers."}, "relevant"),
        ({"title": "Senior Software Engineer", "description": "Python backend APIs and SQL pipelines."}, "relevant"),
        ({"title": "Member of Technical Staff", "description": "Write Python code, build APIs, and develop automation pipelines."}, "relevant"),
        ({"title": "AI Evaluation Specialist", "description": "Model evaluation, annotation rubrics, and Python analysis."}, "relevant"),
        ({"title": "Remote Python Game Developer - Contract", "description": "Python development for a game client."}, "relevant"),
        ({"title": "Developer Advocate", "description": "Write Python examples and developer documentation for APIs."}, "related"),
    ]
    for job, expected in cases:
        result = classify_occupational_relevance(job, profile)
        assert result["status"] == expected, (job["title"], result)
    # A custom avoid family is respected by the configuration, not a hardcoded name.
    custom = SearchProfile(name="custom", avoid=["software_engineering"])
    assert classify_occupational_relevance({"title": "Software Engineer", "description": "Python APIs"}, custom)["status"] == "irrelevant"

    add_opportunity("a" * 32, 1, title="Legal Counsel", employer="Example Corp",
                    description="Provide corporate legal advice and manage litigation.")
    add_opportunity("a" * 32, 2, title="Backend Python Engineer", employer="Example Corp",
                    description="Build Python backend APIs and SQL data pipelines.")
    result = opportunities.review_queue(limit=50)
    legal = next(item for item in result["items"] if item["title"] == "Legal Counsel")
    relevant = next(item for item in result["items"] if item["title"] == "Backend Python Engineer")
    assert legal["occupational_relevance"] == "irrelevant"
    assert legal["classification"] == "occupationally_irrelevant"
    assert legal["occupational_relevance_detail"]["evidence"]
    assert relevant["occupational_relevance"] == "relevant"
    assert relevant["classification"] != "occupationally_irrelevant"
    assert set(relevant["dimensions"]) == {
        "occupational_relevance", "applicant_eligibility", "competitive_fit",
        "posting_availability", "application_destination_readiness",
        "evidence_completeness", "duplicate_status"}


def test_hard_eligibility_is_separate_from_competitive_fit_and_uses_profile_facts():
    from jobpipe.assessment.opportunity_assessment import assess_hard_eligibility, build_competitive_factors
    profile = SearchProfile.model_validate({"name": "synthetic", "preferred_work_styles": ["remote", "hybrid"],
                                            "excluded_levels": ["senior"], "preferred": ["backend_api"]})
    applicant = verified_applicant()
    senior_job = {"title": "Senior Backend Engineer", "location": "Remote, United States",
                  "description": "Required: 10+ years of experience and Python. Preferred: Kubernetes and AWS."}
    hard = assess_hard_eligibility(senior_job, applicant, profile, raw={"constraints": {}})
    assert hard["status"] != "ineligible"
    assert hard["geography"]["status"] == "eligible"
    competitive = build_competitive_factors(senior_job, profile, applicant, fit_score=45,
                                            fit_notes=["canonical"], skills=["Python", "SQL"])
    assert competitive["score"] == 45
    assert competitive["preference_conflicts"]["excluded_seniority"] is True
    assert competitive["factors"]["preferred_qualifications"]["blocking"] is False
    assert competitive["factors"]["years_experience"]["requirements"][0]["explanation"]
    # Explicit hard restrictions remain unknown when evidence is missing, not invented.
    restricted = {"title": "Backend Engineer", "location": "Remote, United States",
                  "description": "Must be located in the United States. Valid nursing license required. Active security clearance required."}
    result = assess_hard_eligibility(restricted, applicant, profile, raw={"constraints": {}})
    assert result["status"] == "unknown"
    kinds = {check["kind"] for check in result["unknowns"]}
    assert {"professional_license", "security_clearance"} <= kinds
    # Worldwide remote is not conclusive proof of eligibility.
    worldwide = {"title": "Backend Engineer", "location": "Remote, Worldwide", "description": "Python APIs."}
    geo = assess_hard_eligibility(worldwide, applicant, profile, raw={"constraints": {}})["geography"]
    assert geo["status"] == "unknown"
    # Explicit exclusions use verified residence; a different state is not excluded.
    excluded_other = {"title": "Backend Engineer", "location": "Remote, United States",
                      "description": "This role is not eligible for residents of Texas."}
    assert assess_hard_eligibility(excluded_other, applicant, profile, raw={"constraints": {}})["status"] != "ineligible"
    excluded_home = {"title": "Backend Engineer", "location": "Remote, United States",
                     "description": "This role is not eligible for residents of West Virginia."}
    assert assess_hard_eligibility(excluded_home, applicant, profile, raw={"constraints": {}})["status"] == "ineligible"
    # Mandatory on-site conflicts with configured remote/hybrid constraint; hybrid is allowed.
    onsite = {"title": "Backend Engineer", "location": "Austin, TX", "description": "This is an on-site only role. Must be on-site."}
    assert assess_hard_eligibility(onsite, applicant, profile, raw={"constraints": {}})["status"] == "ineligible"
    # Sponsorship requirement conflicts only with verified sponsorship facts.
    sponsorship = {"title": "Backend Engineer", "location": "Remote, United States",
                   "description": "Must be authorized to work in the US without sponsorship."}
    assert assess_hard_eligibility(sponsorship, applicant, profile, raw={"constraints": {}})["status"] == "eligible"
    requiring = verified_applicant(work_authorizations=[{"country": "US", "authorized": True,
        "sponsorship_required": True, "verified": True, "evidence": "Synthetic sponsorship need."}])
    assert assess_hard_eligibility(sponsorship, requiring, profile, raw={"constraints": {}})["status"] == "ineligible"


def test_availability_temporal_conflicts_and_robots_page_evidence(opportunity_workspace):
    # Producer deadlines, future dates, closure, conflict, and missing observation.
    add_opportunity("b" * 32, 1, title="Python Backend Engineer", employer="Example One",
                    description="Python backend APIs.", temporal={"deadline": [{"normalized_date": "2020-01-01"}]})
    add_opportunity("b" * 32, 2, title="Python Data Engineer", employer="Example Two",
                    description="Python data pipelines.", temporal={"deadline": [{"normalized_date": "2099-01-01"}]})
    add_opportunity("b" * 32, 3, title="Software Engineer", employer="Example Three",
                    description="Python services.", geography={"remote_arrangement": "unknown"},
                    temporal={"closure": [{"reason": "position filled"}]})
    add_opportunity("b" * 32, 4, title="Backend Engineer", employer="Example Four",
                    description="Python APIs.", availability="conflicting")
    add_opportunity("b" * 32, 5, title="Data Engineer", employer="Example Five",
                    description="Python pipelines.", destinations=[_candidate("application_form", "https://apply.example.test/form")])
    result = opportunities.review_queue(limit=50)
    by_title = {item["title"]: item for item in result["items"]}
    assert by_title["Python Backend Engineer"]["classification"] == "explicitly_expired"
    assert by_title["Python Backend Engineer"]["availability_status"] == "expired"
    future = by_title["Python Data Engineer"]
    assert future["availability_status"] == "accessible_unverified"
    assert future["classification"] != "verified_actionable_opportunity"
    assert by_title["Software Engineer"]["classification"] == "explicitly_closed"
    assert by_title["Backend Engineer"]["classification"] == "insufficient_evidence"
    assert by_title["Data Engineer"]["application_destination_readiness"] == "observed_unverified"

    # Generic navigation text must not be interpreted as an explicit open status.
    class Response(io.BytesIO):
        def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
            super().__init__(body)
            self.status = status
            self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        def __enter__(self): return self
        def __exit__(self, *_): self.close()
    requested: list[str] = []
    class Connection:
        def __init__(self, host, address, port, timeout):
            self.host = host
        def request(self, method, path, headers):
            requested.append((headers["Host"], path))
        def getresponse(self):
            if len(requested) > 0 and requested[0][1] == "/robots.txt" and len(requested) == 1:
                return Response(b"User-agent: *\nAllow: /\n", headers={"Content-Type": "text/plain"})
            return Response(b"<html><body><nav><a href='/jobs'>Jobs</a><a href='/apply'>Apply now</a>"
                            b"<a href='/more'>Learn more &amp; apply</a></nav><p>Open positions</p></body></html>")
    import socket
    old_getaddrinfo = socket.getaddrinfo
    socket.getaddrinfo = lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    old_conn = independent_verification._PinnedHTTPSConnection
    old_http = independent_verification._PinnedHTTPConnection
    independent_verification._PinnedHTTPSConnection = Connection
    independent_verification._PinnedHTTPConnection = Connection
    try:
        outcome, transferred = independent_verification._request("https://example.test/jobs/1")
        assert outcome["status"] == "accessible_unknown"
        assert outcome["status_text_detected"] if "status_text_detected" in outcome else True
        assert outcome["page_signals"]["status_text_detected"] is False
        # Explicit language is still detected.
        class OpenConnection(Connection):
            def getresponse(self):
                return Response(b"<p>This position is currently open and applications are open.</p>")
        independent_verification._PinnedHTTPSConnection = OpenConnection
        independent_verification._PinnedHTTPConnection = OpenConnection
        open_outcome, _ = independent_verification._request("https://example.test/jobs/2")
        assert open_outcome["status"] == "confirmed_open"
        # Conflicting explicit open and closed language is preserved separately.
        class ConflictConnection(Connection):
            def getresponse(self):
                return Response(b"<p>Applications are open. Position has been filled.</p>")
        independent_verification._PinnedHTTPSConnection = ConflictConnection
        independent_verification._PinnedHTTPConnection = ConflictConnection
        conflict, _ = independent_verification._request("https://example.test/jobs/3")
        assert conflict["status"] == "conflicting_evidence"
        # Future deadline alone remains accessible unknown; past deadline classifies expired.
        class DeadlineConnection(Connection):
            def getresponse(self):
                return Response(b"<p>Apply by 2099-01-01. Apply now.</p>")
        independent_verification._PinnedHTTPSConnection = DeadlineConnection
        independent_verification._PinnedHTTPConnection = DeadlineConnection
        deadline, _ = independent_verification._request("https://example.test/jobs/4")
        assert deadline["status"] == "accessible_unknown"
        assert deadline["page_signals"]["deadlines"] == ["2099-01-01"]
        class PastConnection(Connection):
            def getresponse(self):
                return Response(b"<p>Application deadline: 2000-01-01.</p>")
        independent_verification._PinnedHTTPSConnection = PastConnection
        independent_verification._PinnedHTTPConnection = PastConnection
        past, _ = independent_verification._request("https://example.test/jobs/5")
        assert past["status"] == "expired"
        # Robots disallow prevents the posting request and fails closed as blocked.
        assert independent_verification.robots_permits("User-agent: *\nDisallow: /jobs/\n", "/jobs/1") is False
        assert independent_verification.robots_permits("User-agent: *\nDisallow: /private/\nAllow: /jobs/", "/jobs/1") is True
    finally:
        socket.getaddrinfo = old_getaddrinfo
        independent_verification._PinnedHTTPSConnection = old_conn
        independent_verification._PinnedHTTPConnection = old_http


def test_cross_channel_dedup_evidence_preserves_sources_without_merging(opportunity_workspace):
    # Same opportunity seen through an independent career page and a normalized ATS label.
    first = add_opportunity("c" * 32, 1, title="Senior Backend Engineer", employer="Acme Inc",
                            location="Remote, United States", description="Python APIs and data pipelines.",
                            url="https://boards.greenhouse.io/acme/jobs/123456")
    with closing(connect(mode="rw")) as conn, conn:
        # Different source URL and employer label suffix but same normalized identity/title/location.
        second = add_opportunity("d" * 32, 2, title="Senior Backend Engineer", employer="Acme",
                                 location="Remote, United States", description="Python APIs and data pipelines.",
                                 url="https://careers.acme.example/jobs/senior-backend-engineer")
    queue = opportunities.review_queue(limit=50)
    first_item = next(i for i in queue["items"] if i["record_id"] == first["record_id"])
    second_item = next(i for i in queue["items"] if i["record_id"] == second["record_id"])
    assert first_item["discovery_id"] != second_item["discovery_id"]
    assert first_item["duplicate_status"] == "potential_duplicate"
    assert first_item["classification"] == "potential_duplicate"
    assert first_item["duplicate_candidates"]
    candidate = first_item["duplicate_candidates"][0]
    assert candidate["match"]["match"] is True
    assert any("unconfirmed" in part or "review" in part for part in candidate["match"]["evidence"])
    assert set(first_item["dimensions"]) >= {"duplicate_status"}
    assert first_item["provenance"]["producer_record_ids"]
    assert first_item["source_document_id"] and first_item["producer_record_id"]
    # Normalized matching helper does not merge different external provider IDs.
    left = {"employer": "Example LLC", "title": "Data Engineer", "location": "Austin, TX",
            "source_url": "https://boards.greenhouse.io/example/jobs/11111", "provider": "greenhouse", "external_id": "1"}
    right = {"employer": "Example", "title": "Data Engineer", "location": "Austin, TX",
             "source_url": "https://example.test/jobs/22222", "provider": "greenhouse", "external_id": "2"}
    match = dedup.match_opportunity_profiles(dedup.opportunity_profile(left), dedup.opportunity_profile(right))
    assert match["match"] and match["strength"] in {"strong", "potential"}
    assert "greenhouse:1" in dedup.requisition_identifiers([left["source_url"]], "greenhouse", "1")


def test_queue_filters_sorting_cli_json_and_provenance(opportunity_workspace):
    high = add_opportunity("e" * 32, 1, title="Junior Python Backend Engineer", employer="Good Co",
                           description="Required: Python, SQL, API development; 1 year experience. Remote US.",
                           geography={"workplace_location": "United States", "remote_arrangement": "remote_unspecified_geography"})
    low = add_opportunity("e" * 32, 2, title="Data Entry Clerk", employer="Other Co",
                          description="Enter records into spreadsheets; no technical work.")
    expired = add_opportunity("e" * 32, 3, title="Python Developer", employer="Old Co",
                              description="Python development.", temporal={"deadline": [{"normalized_date": "2020-01-01"}]})
    source_filtered = opportunities.review_queue(limit=50, source="careers.example.test")
    assert source_filtered["total"] == 3
    relevant = opportunities.review_queue(limit=50, relevance="relevant")
    assert {item["record_id"] for item in relevant["items"]} >= {high["record_id"]}
    assert low["record_id"] not in {item["record_id"] for item in relevant["items"]}
    excluded = opportunities.review_queue(limit=50, exclude_irrelevant=True)
    assert low["record_id"] not in {item["record_id"] for item in excluded["items"]}
    fit_sorted = opportunities.review_queue(limit=50, sort_by="fit", relevance="relevant", classification="promising_requires_verification")
    scores = [item["fit_score"] for item in fit_sorted["items"]]
    assert scores == sorted(scores, reverse=True)
    with pytest.raises(ExternalAcquisitionError):
        opportunities.review_queue(limit=50, sort_by="invalid")
    with pytest.raises(ExternalAcquisitionError):
        opportunities.review_queue(limit=50, relevance="invalid")
    with pytest.raises(ExternalAcquisitionError):
        opportunities.review_queue(limit=0)
    # CLI JSON uses the same deterministic projection and ordering.
    from typer.testing import CliRunner
    result = CliRunner().invoke(app, ["opportunities", "list", "--limit", "50", "--json"])
    assert result.exit_code == 0, result.output
    cli_value = json.loads(result.output)
    direct = opportunities.review_queue(limit=50)
    assert [i["record_id"] for i in cli_value["items"]] == [i["record_id"] for i in direct["items"]]
    assert cli_value["counts"] == direct["counts"]
    # Human output includes the required operator columns.
    human = CliRunner().invoke(app, ["opportunities", "list", "--limit", "5"])
    assert human.exit_code == 0, human.output
    for token in ("ID", "FIT", "RELEVANCE", "ELIGIBILITY", "AVAILABILITY", "DESTINATION", "Next:"):
        assert token in human.output


def test_bounded_batch_verification_authorization_limits_replay_and_concurrency(opportunity_workspace, monkeypatch):
    targets = [add_opportunity("f" * 32, i, title="Python Backend Engineer", employer=f"Example {i}",
                               description="Python backend APIs.", url=f"https://jobs.example.test/{i}")
               for i in range(1, 4)]
    # Dry run previews targets without network or state changes.
    preview = independent_verification.verify_batch(dry_run=True, limit=10, max_requests=3)
    assert preview["mode"] == "dry_run" and preview["network_used"] is False
    assert len(preview["results"]) == 3 and all(row["status"] == "dry_run" for row in preview["results"])
    with closing(connect(mode="ro")) as conn:
        assert conn.execute("SELECT count(*) FROM independent_verification_attempts").fetchone()[0] == 0
    # Live calls fail closed without explicit authorization.
    with pytest.raises(ServiceError) as exc:
        independent_verification.verify_batch(limit=10, max_requests=2, targets=[{"crawl_id": t["crawl_id"], "record_id": t["record_id"]} for t in targets[:1]])
    assert exc.value.code == "permission_denied"
    # Mocked safe transport + robots allows bounded verification and replay.
    monkeypatch.setattr(independent_verification, "_robots_allowed",
                        lambda url, **kwargs: (True, {"status": "allowed", "reason": "robots_policy_checked", "bytes_read": 10}))
    calls = []
    def fake_request(url, **kwargs):
        calls.append(url)
        return ({"status": "confirmed_open", "reason": "explicit_current_open_language", "response_status": 200,
                 "final_url": url, "redirects": [], "cache_no_store": True, "status_text_retained": False,
                 "page_signals": {"status_text_detected": True, "deadlines": [], "deadline_passed": False,
                                  "geographic_restrictions": [], "remote_arrangement_labels": [],
                                  "work_authorization_labels": [], "destination_evidence": {}, "identity_evidence": {}}}, 100)
    monkeypatch.setattr(independent_verification, "_request", fake_request)
    request_id = "verify-batch-one"
    live = independent_verification.verify_batch(limit=10, request_id=request_id, authorize_public_checks=True,
                                                  max_requests=2, concurrency=2, runtime_seconds=20,
                                                  max_transfer_bytes=1024 * 1024,
                                                  targets=[{"crawl_id": t["crawl_id"], "record_id": t["record_id"]} for t in targets])
    assert live["mode"] == "live" and live["requests_attempted"] == 2
    assert [row["status"] for row in live["results"]] == ["confirmed_open", "confirmed_open"]
    assert live["idempotent_replay"] is False
    replay = independent_verification.verify_batch(limit=10, request_id=request_id, authorize_public_checks=True,
                                                    max_requests=2, concurrency=2, runtime_seconds=20,
                                                    max_transfer_bytes=1024 * 1024,
                                                    targets=[{"crawl_id": t["crawl_id"], "record_id": t["record_id"]} for t in targets])
    assert replay["idempotent_replay"] is True
    assert len(calls) == 2
    with pytest.raises(ServiceError):
        independent_verification.verify_batch(limit=10, request_id=request_id, authorize_public_checks=True,
                                              max_requests=1, concurrency=1, runtime_seconds=20,
                                              max_transfer_bytes=1024 * 1024,
                                              targets=[{"crawl_id": t["crawl_id"], "record_id": t["record_id"]} for t in targets])
    with closing(connect(mode="ro")) as conn:
        assert conn.execute("SELECT count(*) FROM independent_verification_attempts").fetchone()[0] == 2
        receipt = conn.execute("SELECT result_json FROM opportunity_action_receipts WHERE operation='verify_batch' AND request_id=?", (request_id,)).fetchone()
        assert receipt and json.loads(receipt[0])["requests_attempted"] == 2
    # Transfer limit stops remaining requests without bypassing authorization.
    calls.clear()
    def large_request(url, **kwargs):
        calls.append(url)
        return ({"status": "accessible_unknown", "reason": "page_accessible_without_explicit_status",
                 "response_status": 200, "final_url": url, "redirects": [], "cache_no_store": True,
                 "status_text_retained": False, "page_signals": {"status_text_detected": False}}, 2000)
    monkeypatch.setattr(independent_verification, "_request", large_request)
    limited = independent_verification.verify_batch(limit=10, authorize_public_checks=True, max_requests=2,
                                                     concurrency=1, runtime_seconds=20, max_transfer_bytes=1024,
                                                     targets=[{"crawl_id": t["crawl_id"], "record_id": t["record_id"]} for t in targets[:2]])
    assert len(calls) == 1
    assert {row["status"] for row in limited["results"]} == {"accessible_unknown", "verification_skipped"}
    # A fresh accessible-but-unverified check is visible as a fresh attempt but
    # never establishes current availability or actionable status.
    monkeypatch.setattr(independent_verification, "_request", lambda url, **kwargs: (
        {"status": "accessible_unknown", "reason": "page_accessible_without_explicit_status",
         "response_status": 200, "final_url": url, "redirects": [], "cache_no_store": False,
         "status_text_retained": False, "page_signals": {"status_text_detected": False}}, 120))
    target = targets[0]
    accessible = independent_verification.verify_record(target["crawl_id"], target["record_id"], robots_cache={})
    assert accessible["status"] == "accessible_unknown" and accessible["verified_at"] is None
    queue = opportunities.review_queue(limit=10, crawl_id=target["crawl_id"], record_id=target["record_id"])
    inspected = queue["items"][0]
    assert inspected["availability_status"] == "accessible_unverified"
    assert inspected["availability_verified"] is False
    assert inspected["verification_status"] == "accessible_unknown"
    assert inspected["verification_fresh"] is True
    assert inspected["verification_sources"][0]["status"] == "accessible_unknown"
    assert inspected["classification"] not in {"verified_actionable_opportunity", "requires_destination_review"}
    # Robots disallow persists blocked evidence and sends no posting request.
    monkeypatch.setattr(independent_verification, "_robots_allowed",
                        lambda url, **kwargs: (False, {"status": "disallowed", "reason": "robots_policy_checked", "bytes_read": 20}))
    target = targets[0]
    calls.clear()
    blocked = independent_verification.verify_record(target["crawl_id"], target["record_id"])
    assert blocked["status"] == "verification_blocked" and not calls


def test_preparation_grounding_idempotency_batch_concurrency_and_packages(opportunity_workspace):
    first = add_opportunity("g" * 32, 1, title="Python Backend Engineer", employer="Good Co",
                            description="Required: Python, SQL, API development. Preferred: Kubernetes.",
                            geography={"workplace_location": "United States", "remote_arrangement": "remote_unspecified_geography"})
    second = add_opportunity("g" * 32, 2, title="Data Engineer", employer="Good Co",
                             description="Python SQL data pipelines and API integrations.")
    irrelevant = add_opportunity("g" * 32, 3, title="Head of Sales", employer="Good Co",
                                 description="Close sales deals.")
    with pytest.raises(ServiceError):
        opportunities.prepare_opportunity(irrelevant["crawl_id"], irrelevant["record_id"])
    with pytest.raises(ExternalAcquisitionError):
        opportunities.prepare_batch([])
    preview = opportunities.prepare_batch([{"crawl_id": first["crawl_id"], "record_id": first["record_id"]}], dry_run=True)
    assert preview["results"][0]["status"] == "would_prepare"
    with closing(connect(mode="ro")) as conn:
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    prepared = opportunities.prepare_opportunity(first["crawl_id"], first["record_id"])
    assert prepared["deterministic_packaging"] is True and prepared["submission_performed"] is False
    assert prepared["readiness"]["submission_readiness"] in {"blocked", "ready_for_human_review"}
    directory = Path(prepared["package_directory"])
    files = {name: (directory / name).read_text(encoding="utf-8") for name in
             ("job.md", "fit.md", "resume-tailored.md", "cover-note.md", "apply.md")}
    assert "Synthetic Python automation developer" in files["resume-tailored.md"]
    assert "Built a synthetic automation pipeline" in files["resume-tailored.md"]
    assert "Security Clearance" not in files["resume-tailored.md"]
    assert "exists nowhere" not in files["resume-tailored.md"].lower()
    # Unresolved route is not claimed as an application destination in apply.md.
    assert "Open application destination:" not in files["apply.md"]
    assert "Resolve application destination" in files["apply.md"]
    assert "Security" not in files["resume-tailored.md"]
    assert "Company name is missing." not in prepared["package"].get("validation_concerns", [])
    # Repeated preparation reuses the same job and package.
    again = opportunities.prepare_opportunity(first["crawl_id"], first["record_id"])
    assert again["job_id"] == prepared["job_id"]
    assert again["package"]["reused"] is True
    with closing(connect(mode="ro")) as conn:
        assert conn.execute("SELECT count(*) FROM jobs WHERE external_id=?", (f"neon:{first['crawl_id']}:{first['record_id']}",)).fetchone()[0] == 1
    listing = opportunities.list_packages(limit=20)
    assert listing["total"] >= 1
    row = next(item for item in listing["items"] if item["job_id"] == prepared["job_id"])
    assert row["complete"] is True and len(row["files"]) == 5
    assert row["readiness"]["blocking_facts"]
    # Concurrent identical batch requests return one idempotent result and no duplicate jobs.
    request_id = "prepare-two"
    targets = [{"crawl_id": item["crawl_id"], "record_id": item["record_id"]} for item in (first, second)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: opportunities.prepare_batch(targets, request_id=request_id), range(2)))
    assert len({result["results"][0]["job_id"] for result in results}) == 1
    assert sorted(result.get("idempotent_replay") for result in results) == [False, True]
    with closing(connect(mode="ro")) as conn:
        assert conn.execute("SELECT count(*) FROM jobs WHERE provider='manual' AND external_id LIKE 'neon:%'").fetchone()[0] == 2
    # Default package helper no longer treats a posting URL as an application destination.
    job = db.get_job(prepared["job_id"])
    assert job["apply_url"] in {None, ""}


def test_mcp_opportunity_capabilities_and_schema_enforcement(opportunity_workspace):
    from mcp import Client
    from jobpipe.interfaces.mcp_server import create_server
    item = add_opportunity("ab" * 16, 1, title="Python Backend Engineer", employer="MCP Co",
                           description="Python APIs and automation.",
                           geography={"workplace_location": "United States", "remote_arrangement": "remote_unspecified_geography"})
    import asyncio
    async def run():
        async with Client(create_server()) as client:
            for name, args in [
                ("list_opportunities", {}),
                ("get_independent_opportunity", {"crawl_id": item["crawl_id"], "record_id": item["record_id"]}),
                ("verify_independent_opportunities", {"dry_run": True}),
                ("prepare_independent_opportunities", {"targets": [{"crawl_id": item["crawl_id"], "record_id": item["record_id"]}]}),
                ("list_prepared_opportunities", {}),
            ]:
                result = (await client.call_tool(name, args)).structured_content
                assert result["ok"] is False and result["error"]["code"] == "permission_denied", (name, result)
        async with Client(create_server(enable_applicant_profile_read=True)) as client:
            listed = (await client.call_tool("list_opportunities", {"relevance": "relevant", "sort_by": "fit"})).structured_content
            assert listed["ok"] is True and listed["data"]["total"] >= 1
            detail = (await client.call_tool("get_independent_opportunity", {"crawl_id": item["crawl_id"], "record_id": item["record_id"]})).structured_content
            assert detail["ok"] is True and "dimensions" in detail["data"], detail
            deny = (await client.call_tool("verify_independent_opportunities", {"dry_run": True})).structured_content
            assert deny["ok"] is False and deny["error"]["code"] == "permission_denied"
        async with Client(create_server(enable_applicant_profile_read=True, enable_discovery_verification=True)) as client:
            dry = (await client.call_tool("verify_independent_opportunities", {"dry_run": True, "limit": 2})).structured_content
            assert dry["ok"] is True and dry["data"]["mode"] == "dry_run"
            live = (await client.call_tool("verify_independent_opportunities", {"limit": 1})).structured_content
            assert live["ok"] is False and live["error"]["code"] == "permission_denied"
            denied_prepare = (await client.call_tool("prepare_independent_opportunities", {"targets": [{"crawl_id": item["crawl_id"], "record_id": item["record_id"]}]})).structured_content
            assert denied_prepare["ok"] is False and denied_prepare["error"]["code"] == "permission_denied"
        async with Client(create_server(enable_applicant_profile_read=True, enable_local_writes=True)) as client:
            prepared = (await client.call_tool("prepare_independent_opportunities", {
                "request_id": "mcp-prepare", "targets": [{"crawl_id": item["crawl_id"], "record_id": item["record_id"]}]})).structured_content
            assert prepared["ok"] is True, prepared
            replay = (await client.call_tool("prepare_independent_opportunities", {
                "request_id": "mcp-prepare", "targets": [{"crawl_id": item["crawl_id"], "record_id": item["record_id"]}]})).structured_content
            assert replay["ok"] is True and replay["data"]["idempotent_replay"] is True
            packages = (await client.call_tool("list_prepared_opportunities", {})).structured_content
            assert packages["ok"] is True and packages["data"]["total"] >= 1
    asyncio.run(run())


def test_schema_migration_installs_action_receipts_and_preserves_history(opportunity_workspace):
    job_id = db.insert_job({"provider": "manual", "external_id": "existing-v064", "title": "Existing Role",
                            "company": "Preserve Co", "source_url": "https://example.test/preserve"})
    from jobpipe.application.tracker import update_status
    update_status(job_id, "applied", "Preserve this application")
    before = dict(db.get_application(job_id))
    with closing(connect()) as conn:
        conn.execute("DROP TABLE opportunity_action_receipts")
        conn.commit()
    with closing(connect()) as conn:
        initialize_schema(conn)
        initialize_schema(conn)
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='opportunity_action_receipts'").fetchone()
    assert dict(db.get_application(job_id)) == before
    assert request_hash({"a": 1}) == request_hash({"a": 1})
