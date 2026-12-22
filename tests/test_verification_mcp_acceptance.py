"""Synthetic two-process verification, evaluation and permission acceptance."""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import closing
from pathlib import Path
import sys
import yaml

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from jobpipe import db, discovery_index
import jobpipe.applicant.profile as applicant_profile
from jobpipe.tracker import update_status


def _add_private_lead(url: str, title: str, board_employer: str) -> int:
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = discovery_index.add_observation(conn, {
            "title": title, "company": board_employer, "location": "Unknown from alert",
            "source_url": url, "apply_url": url, "description": "PRIVATE EMAIL SENTINEL",
        }, source_type="gmail", source_id="synthetic", document_id=url, private=True)
    return int(did)


def test_independent_mcp_verification_to_review_workflow(initialized_workspace, monkeypatch, tmp_path):
    root = initialized_workspace
    (root / "data/job_sources.yaml").write_text(yaml.safe_dump([
        {"provider": "greenhouse", "company": "Example", "board_token": "example"},
        {"provider": "lever", "company": "Example", "account": "example"},
    ]))
    gh_url = "https://boards.greenhouse.io/example/jobs/12345"
    lever_id = "12345678-1234-1234-1234-123456789abc"
    lever_url = f"https://jobs.lever.co/example/{lever_id}"
    gh = _add_private_lead(gh_url, "Data Analyst", "Example")
    lv = _add_private_lead(lever_url, "Platform Engineer", "Example")
    canonical_job = db.insert_job({"provider": "greenhouse", "external_id": "67890",
        "source_id": "greenhouse:example", "title": "Canonical Import Role", "company": "Example",
        "source_url": "https://example.com/careers/67890", "apply_url": "https://example.com/careers/67890",
        "location": "New York, US", "status": "saved"})
    canonical_discovery = int(db.fetch_one(
        "SELECT id FROM discovered_jobs WHERE canonical_job_id=?", (canonical_job,))[0])
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO inbox_account(id,account_ref,status) VALUES(1,'synthetic-test','connected')")
    protected_job = db.insert_job({"provider": "manual", "external_id": "synthetic-existing-application",
                                   "title": "Unrelated saved role", "company": "Other Co"})
    update_status(protected_job, "applied", "Synthetic existing application")
    protected_application = dict(db.get_application(protected_job))
    profile_before = applicant_profile.state()
    with closing(db.connect(mode="ro")) as conn:
        applicant_facts_before = applicant_profile.current_facts(conn)

    mock_dir = tmp_path / "fake_transport"
    mock_dir.mkdir()
    log_path = tmp_path / "transport.log"
    (mock_dir / "sitecustomize.py").write_text(f'''
import json, os
import jobpipe.discovery.verification as verification
def fake(url):
    with open(os.environ["JOBPIPE_FAKE_TRANSPORT_LOG"], "a") as stream:
        stream.write(url + "\\n")
    if "boards-api.greenhouse.io" in url:
        if "/67890?" in url:
            return {{"id": 67890, "title": "Canonical Import Role", "companyName": "Example",
                    "location": {{"name": "Remote - US"}},
                    "absolute_url": "https://boards.greenhouse.io/example/jobs/67890",
                    "content": "Python required."}}
        return {{"id": 12345, "title": "Data Analyst", "companyName": "Example",
                "location": {{"name": "Remote - US"}}, "absolute_url": {gh_url!r},
                "content": "<h2>Required Qualifications</h2><p>Python required. SQL required.</p>"
                           "<h2>Preferred Qualifications</h2><p>Tableau preferred.</p>"}}
    return {{"id": {lever_id!r}, "text": "Platform Engineer", "companyName": "Example",
            "categories": {{"location": "New York, US", "commitment": "Full-time"}},
            "workplaceType": "hybrid", "hostedUrl": {lever_url!r}, "applyUrl": {lever_url!r},
            "content": {{"descriptionPlain": "Build platform services.", "lists": [
                {{"text": "Requirements", "content": "Go required"}},
                {{"text": "Preferred Qualifications", "content": "Kubernetes preferred"}}]}}}}
verification._request_json = fake
''')
    repository = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(mock_dir), str(repository))),
           "PYTHONDONTWRITEBYTECODE": "1", "JOBPIPE_FAKE_TRANSPORT_LOG": str(log_path)}

    async def call(client, name, arguments=None, *, error=None):
        response = await client.call_tool(name, arguments or {})
        data = response.structured_content
        assert response.is_error is bool(error), data
        if error:
            assert data["error"]["code"] == error
            return data
        assert data["ok"], data
        return data["data"]

    def client(*flags):
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "jobpipe.mcp_server", "--workspace", str(root), *flags],
            cwd=str(root), env=env)
        return Client(params, read_timeout_seconds=30)

    async def acceptance():
        # Process A performs authorized verification through the real MCP stdio
        # boundary. The endpoint payloads are served only by the synthetic shim.
        async with client("--enable-inbox-read", "--enable-discovery-verification", "--enable-applicant-profile-read") as first:
            private_lead = await call(first, "get_discovered_job", {"discovery_id": gh})
            assert "PRIVATE EMAIL SENTINEL" in (private_lead.get("description") or "")
            assert (await call(first, "verify_discovered_job", {"discovery_id": gh}))[
                "status"] == "verified_active"
            assert (await call(first, "verify_discovered_job", {"discovery_id": gh}))[
                "status"] == "verified_active"
            assert (await call(first, "verify_discovered_job", {"discovery_id": lv}))[
                "status"] == "verified_active"
            canonical_result = await call(first, "verify_discovered_job", {"discovery_id": canonical_discovery})
            assert canonical_result["status"] == "verified_active"
            assert canonical_result["candidate_sources"][0]["resolution"] == "trusted_canonical_import_and_source_registry"
            canonical_evidence = await call(first, "get_verification_evidence", {"discovery_id": canonical_discovery})
            assert canonical_evidence["attempts"][0]["verified_at"]
            ev = await call(first, "get_verification_evidence", {"discovery_id": gh})
            assert len(ev["attempts"]) == 2
            assert ev["attempts"][0]["evidence"]["requirements"]["required_skills"]
            evaluation = await call(first, "evaluate_verified_discovery", {"discovery_id": gh})
            assert evaluation["fit"]["method"] == "canonical_jobpipe_scorer"
            assert "python" in evaluation["requirements"]["required"]
            assert any("tableau" in item.casefold() for item in evaluation["requirements"]["preferred"])
            assert evaluation["eligibility"]["status"] == "needs_review"
            assert evaluation["application_readiness"]["submission_readiness"] == "blocked"
            assert evaluation["application_readiness"]["next_action"] == "promote_discovery"
            assert evaluation["next_action"]
            lever_eval = await call(first, "evaluate_verified_discovery", {"discovery_id": lv})
            assert lever_eval["location"] == "New York, US"
            assert lever_eval["remote_type"] == "hybrid"
            results = await call(first, "search_verified_opportunities", {"limit": 10, "offset": 0})
            assert {gh, lv} <= {row["discovery_id"] for row in results["items"]}
            assert canonical_discovery in {row["discovery_id"] for row in results["items"]}
        # Explicitly promote one verified lead through the existing operation;
        # status/application lifecycle remains the existing review state.
        promoted = discovery_index.promote(gh)
        assert promoted["job_id"] > 0
        update_status(promoted["job_id"], "applied", "Synthetic application linked to verified discovery")
        protected_linked_application = dict(db.get_application(promoted["job_id"]))

        # Process B sees persisted attempts and computes existing readiness.
        async with client("--enable-applicant-profile-read", "--enable-discovery-verification") as second:
            assert (await call(second, "verify_discovered_job", {"discovery_id": gh}))[
                "status"] == "verified_active"
            again = await call(second, "get_verification_status", {"discovery_id": gh})
            assert again["status"] == "verified_active" and len(again["attempts"]) == 3
            public = await call(second, "get_discovered_job", {"discovery_id": gh})
            assert public["discovery_id"] == gh
            assert public["location"] == "Remote - US"
            assert "PRIVATE EMAIL SENTINEL" not in json.dumps(public)
            refreshed = await call(second, "evaluate_verified_discovery", {"discovery_id": gh})
            assert refreshed["application_readiness"]["job_id"] == promoted["job_id"]
            assert refreshed["application_readiness"]["submission_readiness"] == "blocked"
            canonical_status = await call(second, "get_verification_status", {"discovery_id": canonical_discovery})
            assert canonical_status["status"] == "verified_active"
            assert canonical_status["authoritative_source"]["provider"] == "greenhouse"

        # Process C has applicant read permission but no network-verification
        # permission; the fake transport log must not grow on the denied call.
        before = log_path.read_text().splitlines()
        async with client("--enable-applicant-profile-read") as restricted:
            await call(restricted, "verify_discovered_job", {"discovery_id": canonical_discovery}, error="permission_denied")
        assert log_path.read_text().splitlines() == before
        return promoted, protected_linked_application

    promoted, protected_linked_application = asyncio.run(acceptance())
    endpoints = log_path.read_text().splitlines()
    assert len(endpoints) == 5
    assert all("boards-api.greenhouse.io" in url or "api.lever.co" in url for url in endpoints)
    assert dict(db.get_application(protected_job)) == protected_application
    assert dict(db.get_application(promoted["job_id"])) == protected_linked_application
    assert applicant_profile.state() == profile_before
    with closing(db.connect(mode="ro")) as conn:
        assert applicant_profile.current_facts(conn) == applicant_facts_before
    assert db.fetch_one("SELECT count(*) FROM job_observations WHERE discovery_id=? AND source_type='authoritative_verification'", (gh,))[0] == 1
