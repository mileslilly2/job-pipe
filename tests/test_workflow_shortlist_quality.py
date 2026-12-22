"""Source-diverse suitability regression tests with synthetic ATS postings."""
from __future__ import annotations

import yaml

from jobpipe import db
import jobpipe.application.execution as execution
import jobpipe.discovery.verification as verification
import jobpipe.workflows.runs as workflow
from jobpipe.models import DiscoveredJob
from test_applicant_profile import applicant_workspace, canonical_applicant
from test_workflow_runs import workflow_workspace


def test_authorized_inbox_candidates_resolve_without_private_text_in_workflow(workflow_workspace):
    import json
    from contextlib import closing
    from jobpipe import discovery_index

    sentinel = "PRIVATE INBOX SENTINEL"
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO inbox_account(id,account_ref,status) VALUES(1,'synthetic','connected')")
        direct, _ = discovery_index.add_observation(conn, {"title": "Junior Software Engineer", "company": "Synthetic Co",
            "location": "Remote - United States", "description": "Python " + sentinel,
            "source_url": "https://boards.greenhouse.io/synthetic/jobs/501?token=secret"},
            source_type="gmail", source_id="gmail:private.example", document_id="private-message-1", private=True)
        unresolved, _ = discovery_index.add_observation(conn, {"title": "Junior Software Engineer",
            "location": "Remote - United States", "description": "Python " + sentinel,
            "source_url": "https://www.linkedin.com/jobs/view/123?token=secret"},
            source_type="gmail", source_id="gmail:private.example", document_id="private-message-2", private=True)
        mixed, _ = discovery_index.add_observation(conn, {"title": "Junior Software Engineer",
            "location": "Remote - United States", "description": "Python required."},
            source_type="manual", source_id="public-synthetic", document_id="public-mixed")
        discovery_index.add_observation(conn, {"source_url": "https://boards.greenhouse.io/unknown/jobs/502?token=secret"},
            source_type="gmail", source_id="gmail:private.example", document_id="private-message-3", private=True, target_discovery_id=mixed)
    ordinary = workflow.search_opportunities(request_id="no-inbox", refresh_sources=False,
        criteria={"technologies": ["Python"], "remote": True})["run_id"]
    assert direct not in workflow._run(ordinary)[1].get("candidate_ids", [])
    run = workflow.search_opportunities(request_id="with-inbox", refresh_sources=False, include_inbox=True,
        criteria={"technologies": ["Python"], "remote": True})["run_id"]
    result = workflow.get_search_results(run)
    assert result["phase"] == "awaiting_selection"
    assert any(item["discovery_id"] == direct and item["verification_status"] == "verified_active"
               for item in result["evaluated"])
    assert not any(item["discovery_id"] == unresolved for item in result["evaluated"])
    assert not any(item["discovery_id"] == mixed for item in result["evaluated"])
    assert result["progress"]["private_inbox_unresolved"] == 2
    assert sentinel not in json.dumps(result)
    assert "private.example" not in json.dumps(result)
    assert "token=secret" not in json.dumps(result)
    assert "unknown/jobs/502" not in json.dumps(result)
    with closing(db.connect(mode="ro")) as conn:
        logs = [str(tuple(row)) for row in conn.execute("SELECT * FROM workflow_events WHERE run_id=?", (run,))]
    assert sentinel not in str(logs) and "token=secret" not in str(logs)


def test_inbox_workflow_requires_permission_on_search_results_and_resume(workflow_workspace):
    import asyncio
    from contextlib import closing
    from mcp import Client
    from jobpipe.mcp_server import create_server
    from jobpipe import discovery_index

    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO inbox_account(id,account_ref,status) VALUES(1,'synthetic','connected')")
        private_id, _ = discovery_index.add_observation(conn, {"title": "PRIVATE LEAD", "source_url": "https://www.linkedin.com/jobs/view/456"},
            source_type="gmail", source_id="gmail:synthetic", document_id="private-3", private=True)
    run = workflow.search_opportunities(request_id="private-permission", refresh_sources=False,
        include_inbox=True)["run_id"]
    with closing(db.connect(mode="rw")) as conn, conn:
        mixed_id, _ = discovery_index.add_observation(conn, {"title": "Public lead"},
            source_type="manual", source_id="public", document_id="public-1")
        discovery_index.add_observation(conn, {"source_url": "https://boards.greenhouse.io/synthetic/jobs/777?token=secret"},
            source_type="gmail", source_id="gmail:synthetic", document_id="private-4", private=True, target_discovery_id=mixed_id)

    async def check():
        server = create_server(enable_local_writes=True, enable_applicant_profile_read=True,
                               enable_discovery_verification=True)
        async with Client(server) as client:
            for name, args in [("search_opportunities", {"request_id": "denied", "refresh_sources": False, "include_inbox": True}),
                               ("get_search_results", {"run_id": run}),
                               ("get_workflow_status", {"run_id": run}),
                               ("resume_workflow", {"run_id": run}),
                               ("verify_discovered_job", {"discovery_id": private_id}),
                               ("get_verification_status", {"discovery_id": private_id}),
                               ("get_verification_evidence", {"discovery_id": private_id})]:
                result = (await client.call_tool(name, args)).structured_content
                assert result["ok"] is False and result["error"]["code"] == "permission_denied"
            result = (await client.call_tool("verify_discovered_job", {"discovery_id": mixed_id, "dry_run": True})).structured_content
            assert result["ok"] is True and result["data"]["status"] == "unresolved"
            assert "777" not in str(result) and "secret" not in str(result)
        server = create_server(enable_local_writes=True, enable_applicant_profile_read=True,
                               enable_discovery_verification=True, enable_inbox_read=True)
        async with Client(server) as client:
            result = (await client.call_tool("get_search_results", {"run_id": run})).structured_content
            assert result["ok"] is True
    asyncio.run(check())


def test_public_workflow_does_not_expose_historical_private_verification(workflow_workspace):
    import json
    from contextlib import closing
    from jobpipe import discovery_index
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = discovery_index.add_observation(conn, {"title": "Junior Software Engineer",
            "location": "Remote - United States", "description": "Python required."},
            source_type="manual", source_id="public-synthetic", document_id="public-mixed")
        discovery_index.add_observation(conn, {"source_url": "https://boards.greenhouse.io/unknown/jobs/98765?token=secret"},
            source_type="gmail", source_id="gmail:private.example", document_id="private-message", private=True, target_discovery_id=did)
    assert verification.verify_discovery(did)["status"] == "candidate_match"
    run = workflow.search_opportunities(request_id="public-after-private", refresh_sources=False,
        limits={"authoritative_lookups": 0}, criteria={"technologies": ["Python"], "remote": True})["run_id"]
    result = workflow.get_search_results(run)
    assert not any(item["discovery_id"] == did for item in result["evaluated"])
    assert "98765" not in json.dumps(result) and "private.example" not in json.dumps(result)


def test_source_fair_suitability_gates_and_evidence(workflow_workspace, monkeypatch):
    root = workflow_workspace
    sources = [
        {"provider": "greenhouse", "company": "Large Co", "board_token": "large"},
        {"provider": "greenhouse", "company": "Python Co", "board_token": "python"},
        {"provider": "greenhouse", "company": "Typescript Co", "board_token": "typescript"},
        {"provider": "greenhouse", "company": "Salesforce Co", "board_token": "salesforce"},
        {"provider": "greenhouse", "company": "Review Co", "board_token": "review"},
        {"provider": "greenhouse", "company": "Uncertain Co", "board_token": "uncertain"},
    ]
    (root / "data/job_sources.yaml").write_text(yaml.safe_dump(sources))

    jobs: dict[str, list[DiscoveredJob]] = {source["board_token"]: [] for source in sources}

    def posting(board: str, external_id: int, title: str, location: str, description: str, *, salary: str = "") -> DiscoveredJob:
        return DiscoveredJob(provider="greenhouse", external_id=str(external_id), company=f"{board.title()} Co",
        title=title, location=location, remote="remote" in location.casefold(), remote_type="remote" if "remote" in location.casefold() else "",
            description=description, salary_text=salary,
            source_url=f"https://boards.greenhouse.io/{board}/jobs/{external_id}",
            apply_url=f"https://boards.greenhouse.io/{board}/jobs/{external_id}")

    jobs["large"] = [posting("large", 1000 + i, "Technical Recruiter", "Remote, United States",
        "Recruit engineers; Python, TypeScript, Git, and APIs are useful.") for i in range(30)]
    python_job = posting("python", 101, "Junior Software Engineer (Python)", "Remote, United States",
        "Required Qualifications: Python development; 1 year of software experience.", salary="$80,000-$100,000")
    jobs["python"] = [python_job, python_job]
    jobs["typescript"] = [
        posting("typescript", 201, "Junior Software Engineer, TypeScript", "Remote, United States",
            "Required Qualifications: TypeScript and application development; 1 year experience."),
        # This is the same posting observed through a second configured source.
        python_job,
        posting("typescript", 202, "Software Engineer", "Remote, Canada", "Python and backend development."),
        posting("typescript", 203, "Software Engineer", "Remote, Canada; Remote, Poland; Remote, United Kingdom",
            "Python and backend development."),
    ]
    jobs["salesforce"] = [
        posting("salesforce", 301, "Junior Salesforce Developer", "Remote, United States",
            "Required Qualifications: Salesforce application development; 1 year experience."),
        posting("salesforce", 302, "Intermediate Fullstack Engineer", "Remote, United States",
            "TypeScript software development; 4 years experience."),
        posting("salesforce", 303, "Senior Software Engineer", "Remote, United States",
            "Python software development; 8 years experience."),
    ]
    jobs["review"] = [
        posting("review", 401, "Software Engineer", "Remote, United States",
            "Required Qualifications: Python development; 2-10+ years of experience."),
        posting("review", 402, "Support Engineer, U.S. Government Support (SHIFT)", "Remote, United States",
            "Technical support using Python and Git. This role works midnight to 7 a.m. EST."),
        posting("review", 403, "R&D Recruiter", "Remote, United States",
            "Recruit engineers with Python, Git, and TypeScript experience."),
        posting("review", 404, "Junior Software Engineer", "Remote, United States",
            "Required Qualifications: Python development. U.S. citizenship and active security clearance required."),
        posting("review", 405, "Junior Software Engineer (Night Shift)", "Remote, United States",
            "Required Qualifications: Python development; 1 year experience. This role works overnight."),
    ]
    jobs["uncertain"] = [posting("uncertain", 501, "Junior Software Engineer", "Remote",
        "Required Qualifications: Python development; 1 year experience.")]
    all_jobs = {int(job.external_id): job for group in jobs.values() for job in group}
    monkeypatch.setattr("jobpipe.discovery.providers.discover_jobs", lambda source: jobs[source.board_token])

    def transport(url):
        external_id = int(url.split("/jobs/")[-1].split("?")[0])
        if external_id == 501:
            raise TimeoutError("synthetic inconclusive verification")
        job = all_jobs[external_id]
        return {"id": external_id, "title": job.title, "companyName": job.company,
            "location": {"name": job.location}, "absolute_url": job.apply_url,
            "content": f"<h2>Required Qualifications</h2><p>{job.description}</p>"}

    monkeypatch.setattr(verification, "_request_json", transport)
    run = workflow.search_opportunities(request_id="coverage-quality", criteria={
        "role_families": ["software_engineering"], "technologies": ["Python", "TypeScript", "Salesforce"],
        "seniority": ["junior"], "remote": True, "location": "United States",
    }, count=10, limits={"discoveries": 12, "authoritative_lookups": 10})["run_id"]
    result = workflow.get_search_results(run)
    diagnostics = result["diagnostics"]
    titles = [item["title"] for item in result["items"]]
    review_titles = [item["title"] for item in result["review_items"]]

    assert len(diagnostics["sources_visited"]) == len(sources)
    assert diagnostics["source_progress"]["greenhouse:large"]["fetched"] == 30
    assert diagnostics["verification_requests_per_source"].get("greenhouse:large", 0) == 0
    assert all(diagnostics["verification_requests_per_source"].get(f"greenhouse:{board}", 0) > 0
               for board in ("python", "typescript", "salesforce", "review", "uncertain"))
    assert diagnostics["preverification_rejections"]["role_family"] >= 31
    assert diagnostics["preverification_rejections"]["location"] >= 2
    assert diagnostics["preverification_rejections"]["seniority"] >= 2
    assert diagnostics["shortfall"] > 0
    assert len(result["items"]) < 10
    assert any("Python" in title for title in titles), result
    assert any("TypeScript" in title for title in titles)
    assert any("Salesforce" in title for title in titles)
    assert any("Night Shift" in title for title in titles)
    assert "R&D Recruiter" not in titles and "Technical Recruiter" not in titles
    assert all(item["fit"]["method"] == "canonical_jobpipe_scorer" for item in result["items"])

    assert "Software Engineer" in review_titles
    ambiguous = next(item for item in result["review_items"] if item["title"] == "Software Engineer")
    assert ambiguous["seniority_compatibility"] == "unknown"
    assert ambiguous["fit"]["method"] == "canonical_jobpipe_scorer"
    assert ambiguous["technology_compatibility"] == "compatible"
    assert ambiguous["seniority_evidence"]
    clearance = next(item for item in result["evaluated"]
                     if item["employer"] == "Review Co"
                     and any("clearance" in requirement.casefold() for requirement in item["important_requirements"]))
    assert clearance["eligibility_status"] == "needs_review"
    assert clearance["fit"]["method"] == "canonical_jobpipe_scorer"
    assert any("clearance" in concern.casefold() or "citizenship" in concern.casefold()
               for concern in clearance["uncertainties"])
    assert any(item["verification_status"] == "verification_error" for item in result["review_items"])
    unknown_location = next(item for item in result["review_items"] if item["verification_status"] == "verification_error")
    assert unknown_location["location_compatibility"] == "unknown"
    assert unknown_location["eligibility_status"] is None

    shift = next(item for item in result["excluded"] if item.get("title", "").startswith("Support Engineer"))
    assert "schedule" in shift["friction_factors"]
    assert any("midnight" in excerpt.casefold() for excerpt in shift["friction_factors"]["schedule"])
    intermediate = next(item for item in result["excluded"] if item.get("title") == "Intermediate Fullstack Engineer")
    assert intermediate["role_family_compatibility"] == "compatible"
    assert intermediate["seniority_compatibility"] == "incompatible"
    assert diagnostics["unused_resource_budget"]["authoritative_lookups"] >= 0
    assert diagnostics["unused_resource_budget"]["discoveries"] >= 0
    night_role = next(item for item in result["items"] if "Night Shift" in item["title"])
    assert "schedule" in night_role["friction_factors"]
    assert not list(root.glob("applications/*"))
    assert db.fetch_one("SELECT 1 FROM application_execution_sessions") is None

    # Overlapping discoveries result in one canonical discovery and one result.
    python_titles = [item for item in result["evaluated"] if item["title"].startswith("Junior Software Engineer (Python)")]
    assert len(python_titles) == 1
    assert len({item["discovery_id"] for item in result["evaluated"]}) == len(result["evaluated"])


def test_false_positive_roles_and_experience_conflicts_are_reviewed(workflow_workspace, monkeypatch):
    root = workflow_workspace
    source = {"provider": "greenhouse", "company": "Consistency Co", "board_token": "consistency"}
    (root / "data/job_sources.yaml").write_text(yaml.safe_dump([source]))
    jobs = [
        DiscoveredJob(provider="greenhouse", external_id="601", company="GitLab",
            title="Professional Services Technical Architect - West", location="Remote, United States", remote=True,
            description=("DevOps and Professional Services. You will work more independently than an associate consultant. "
                         "Python, APIs, Terraform, and Git. "
                         "Maintain delivery automation assets and write clean automation/integration code."),
            apply_url="https://boards.greenhouse.io/consistency/jobs/601"),
        DiscoveredJob(provider="greenhouse", external_id="602", company="Figma",
            title="Software Engineer - C++", location="Remote, United States", remote=True,
            description=("Required: 4+ years of professional Software Engineering experience shipping user-facing features or products. "
                         "While it is not required, it is an added plus if you also have: "
                         "2+ years of experience in a technical lead role, especially across multiple teams. "
                         "Build C++/WebAssembly features with TypeScript and Python."),
            apply_url="https://boards.greenhouse.io/consistency/jobs/602"),
        DiscoveredJob(provider="greenhouse", external_id="603", company="Consistency Co",
            title="Junior Software Engineer (Python)", location="Remote, United States", remote=True,
            description="Required: Python software development and 1 year of experience.",
            apply_url="https://boards.greenhouse.io/consistency/jobs/603"),
        DiscoveredJob(provider="greenhouse", external_id="604", company="Consistency Co",
            title="Junior Software Engineer (TypeScript)", location="Remote, United States", remote=True,
            description="Required: TypeScript application development and 1 year of experience.",
            apply_url="https://boards.greenhouse.io/consistency/jobs/604"),
        DiscoveredJob(provider="greenhouse", external_id="605", company="Consistency Co",
            title="Technical Architect", location="Remote, United States", remote=True,
            description="Professional Services customers use Python, APIs, Terraform, and Git.",
            apply_url="https://boards.greenhouse.io/consistency/jobs/605"),
        DiscoveredJob(provider="greenhouse", external_id="606", company="Consistency Co",
            title="Technical Architect", location="Remote, United States", remote=True,
            description="This role requires implementing production software and testing Python code.",
            apply_url="https://boards.greenhouse.io/consistency/jobs/606"),
        DiscoveredJob(provider="greenhouse", external_id="607", company="Consistency Co",
            title="Software Engineer", location="Remote, United States", remote=True,
            description="Required qualifications: 2-10+ years of software engineering experience; Python development."),
        DiscoveredJob(provider="greenhouse", external_id="608", company="Consistency Co",
            title="Senior Software Engineer", location="Remote, United States", remote=True,
            description="Required: Python development and 8 years of experience."),
    ]
    by_id = {int(job.external_id): job for job in jobs}
    monkeypatch.setattr("jobpipe.discovery.providers.discover_jobs", lambda _source: jobs)

    def transport(url):
        jid = int(url.split("/jobs/")[-1].split("?")[0])
        job = by_id[jid]
        return {"id": jid, "title": job.title, "companyName": job.company,
                "location": {"name": job.location}, "absolute_url": job.apply_url,
                "content": f"<h2>Required Qualifications</h2><p>{job.description}</p>"}

    monkeypatch.setattr(verification, "_request_json", transport)
    run = workflow.search_opportunities(request_id="classification-consistency", criteria={
        "role_families": ["software_engineering"], "technologies": ["Python", "TypeScript"],
        "seniority": ["junior", "entry"], "remote": True, "location": "United States",
    }, count=10, limits={"discoveries": 20, "authoritative_lookups": 10})["run_id"]
    result = workflow.get_search_results(run)
    recommended = {item["discovery_id"]: item for item in result["items"]}
    by_title = {item["title"]: item for item in result["evaluated"]}

    assert {item["title"] for item in result["items"]} == {
        "Junior Software Engineer (Python)", "Junior Software Engineer (TypeScript)"}
    architect = by_title["Professional Services Technical Architect - West"]
    assert architect["seniority"] == "unknown"
    assert architect["seniority_compatibility"] == "unknown"
    assert architect["suitability"] in {"needs_review", "unverified"}
    assert architect["consistency_conflicts"]

    figma = by_title["Software Engineer - C++"]
    assert figma["seniority"] == "mid"
    assert figma["seniority_compatibility"] == "potentially_compatible"
    if figma["fit"]:
        assert figma["fit"]["method"] == "canonical_jobpipe_scorer"
        assert any("experience mismatch" in note.casefold() for note in figma["fit"]["notes"])
        assert figma["suitability"] == "needs_review"
    else:
        assert figma["verification_status"] != "verified_active"
        assert figma["suitability"] == "unverified"
    assert result["diagnostics"]["recommended_count"] == 2
    assert result["diagnostics"]["shortfall"] == 8

    non_developer_architect = next(item for item in result["evaluated"]
                                   if item["title"] == "Technical Architect"
                                   and item["role_family_compatibility"] == "unknown")
    assert non_developer_architect["role_family_compatibility"] == "unknown"
    hands_on_architect = next(item for item in result["evaluated"]
                              if item["title"] == "Technical Architect"
                              and item["role_family_compatibility"] == "compatible")
    assert hands_on_architect["role_family_compatibility"] == "compatible"
    assert hands_on_architect["seniority_compatibility"] == "unknown"
    assert hands_on_architect["suitability"] == "needs_review"
    ambiguous = next(item for item in result["evaluated"] if item["title"] == "Software Engineer")
    assert ambiguous["seniority_compatibility"] == "unknown"
    senior = next(item for item in result["excluded"] if item.get("title") == "Senior Software Engineer")
    assert senior["seniority_compatibility"] == "incompatible"
    assert ambiguous["suitability"] in {"needs_review", "unverified"}
    assert not any(item["title"] in {"Professional Services Technical Architect - West", "Software Engineer - C++",
                                      "Technical Architect", "Software Engineer", "Senior Software Engineer"}
                   for item in recommended.values())
    assert all(item["role_family_evidence"] and item["seniority_evidence"] and item["location_evidence"] for item in result["items"])
    assert all(item["technology_evidence"] and "consistency_conflicts" in item for item in result["items"])
    assert not list(root.glob("applications/*"))
    assert db.fetch_one("SELECT 1 FROM application_execution_sessions") is None


def test_high_canonical_fit_never_overrides_ineligible_status():
    from jobpipe.workflow_runs import _decorate_evaluation

    decision = {
        "preliminary_suitability": "candidate", "hard_blockers": [], "uncertainties": [],
        "role_family": "software_engineering", "role_family_compatibility": "compatible",
        "role_family_evidence": ["title identifies software engineering"],
        "location_compatibility": "compatible", "location_evidence": ["US remote is explicit"],
        "seniority": "junior", "seniority_compatibility": "compatible",
        "seniority_evidence": ["title identifies junior-level role"],
        "technology_compatibility": "compatible", "technology_evidence": ["posting mentions Python"],
        "experience_requirements": [], "target_role_families": ["software_engineering"],
        "preliminary_reasons": ["synthetic match"], "important_requirements": [],
        "friction_evidence": {},
    }
    evaluated = {
        "verification_status": "verified_active", "verification_stale": False,
        "eligibility": {"status": "ineligible", "concerns": ["Applicant does not meet a confirmed requirement."]},
        "fit": {"score": 99, "method": "canonical_jobpipe_scorer", "notes": ["final score: 99"]},
        "requirements": {"experience": []}, "application_url": "https://example.test/apply",
    }
    result = _decorate_evaluation(evaluated, {"company": "Fixture", "sources": ["greenhouse:fixture"]}, decision, {})
    assert result["fit"]["score"] == 99
    assert result["suitability"] == "excluded"


def test_canonical_seniority_mismatch_forces_review_even_with_high_fit():
    from jobpipe.workflow_runs import _decorate_evaluation

    evaluation = {
        "verification_status": "verified_active", "eligibility": {"status": "eligible"},
        "fit": {"method": "canonical_jobpipe_scorer", "score": 96,
                "notes": ["experience mismatch: posting requires 4+ years"]},
    }
    decision = {
        "preliminary_suitability": "candidate", "hard_blockers": [], "uncertainties": [],
        "role_family": "software_engineering", "role_family_compatibility": "compatible",
        "role_family_evidence": ["software engineer title"],
        "location_compatibility": "compatible", "location_evidence": ["US remote"],
        "seniority": "junior", "seniority_compatibility": "compatible",
        "seniority_evidence": ["junior title"], "technology_compatibility": "compatible",
        "technology_evidence": ["Python"], "important_requirements": [],
        "friction_evidence": {}, "experience_requirements": [],
    }
    result = _decorate_evaluation(evaluation, {"role_family": "software_engineering", "sources": []}, decision, {})
    assert result["fit"]["score"] == 96
    assert result["suitability"] == "needs_review"
    assert result["consistency_conflicts"][0]["dimension"] == "seniority"

