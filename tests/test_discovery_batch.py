"""Next-batch acceptance uses disposable SQLite workspaces and synthetic transport."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
import yaml

from jobpipe import db, discovery_index as index
import jobpipe.use_cases.services as services
import jobpipe.workflows.shortlist as shortlist
import jobpipe.discovery.verification as verification
from jobpipe.cli import app
from jobpipe.models import DiscoveredJob, ParsedJob
from jobpipe.tracker import update_status
from test_applicant_profile import applicant_workspace, canonical_applicant
from test_workflow_runs import workflow_workspace

DESCRIPTION = "Required qualifications: Python, SQL, Git and backend API development; 1 year experience. Build automation and ETL pipelines."


def manual(company: str = "Fixture Labs", url: str = "https://careers.example.test/jobs/python") -> dict:
    return {"provider": "manual", "title": "Junior Software Engineer", "company": company,
        "location": "Remote - United States", "remote_type": "remote", "description": DESCRIPTION,
        "source_url": url, "apply_url": url}


def discovery(job_id: int) -> int:
    return int(db.fetch_one("SELECT discovery_id FROM discovery_job_members WHERE job_id=?", (job_id,))[0])


@pytest.fixture
def last_batch(initialized_workspace):
    records = yaml.safe_load((Path(__file__).parent / "fixtures/next_batch.yaml").read_text())
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES('jobs',10)")
    for record in records:
        jid = db.insert_job({**manual(record["company"], record["source_url"]), "title": record["title"]})
        assert jid == record["id"]
        update_status(jid, record["status"], record["notes"])
        if record.get("followup_at"):
            db.set_followup_at(jid, record["followup_at"])
    return records


def test_last_batch_reimport_keeps_ids_history_and_link_report(last_batch, runner, monkeypatch):
    before = {row["id"]: dict(db.get_application(row["id"])) for row in last_batch}
    for record in last_batch[:2]:
        payload = manual(record["company"], record["source_url"])
        text = f"Title: {record['title']}\nCompany: {record['company']}\nLocation: Remote - United States\n{DESCRIPTION}"
        monkeypatch.setattr("jobpipe.interfaces.cli.app.ingest_url", lambda url, p=payload, t=text: (ParsedJob(**{**p, "raw_text": t}), None))
        result = runner.invoke(app, ["add-url", record["source_url"] + "&utm_source=reimport"])
        assert result.exit_code == 0, result.output
        assert f"Added job {record['id']}" in result.output
    assert {row["id"]: dict(db.get_application(row["id"])) for row in last_batch} == before
    all_rows = {item["job_id"]: item for item in shortlist.search(view="all")["items"]}
    assert all_rows[13]["link_status"] == "user_reported_dead"
    assert all_rows[13]["link_evidence"] == "legacy_tracker_note"
    assert all_rows[14]["notes"] == "Previously applied. Technical assessment pending."
    assert {i["job_id"] for i in shortlist.search(view="followups")["items"]} == {11, 12, 14}
    assert not shortlist.search()["items"]
    # Clearing a legacy report is explicit; it does not unarchive the tracker.
    shortlist.report_link(discovery(13), "unknown", "Recheck later")
    assert shortlist.search(view="all")["items"]
    with closing(db.connect(mode="ro")) as conn:
        assert shortlist.link_evidence(conn, index.get_discovery(discovery(13)))["link_status"] == "unchecked"
    assert dict(db.get_application(13)) == before[13]


@pytest.mark.parametrize("email_first", [True, False])
def test_gmail_and_ats_share_opening_without_public_private_leak(initialized_workspace, email_first):
    facts = {**manual(), "provider": "greenhouse", "external_id": "301"}
    def observe(private):
        with closing(db.connect(mode="rw")) as conn, conn:
            return index.add_observation(conn, {**facts, **({"description": "PRIVATE_EMAIL_SENTINEL"} if private else {})},
                source_type="gmail" if private else "greenhouse", source_id="gmail:private.example" if private else "greenhouse:fixture",
                document_id="mail:0" if private else "301", private=private, authoritative=not private)[0]
    first = observe(email_first)
    second = observe(not email_first)
    assert index.search(include_private=True)["total"] == 1
    assert index.search()["total"] == 1
    assert len(index.get_evidence(second, include_private=True)["items"]) == 2
    assert "PRIVATE_EMAIL_SENTINEL" not in json.dumps(shortlist.search(view="all"))
    assert index.get_discovery(first, include_private=True)["discovery_id"] == second


@pytest.mark.parametrize("work_styles,location_blocked", [(["remote"], True), (["remote", "hybrid"], False)])
def test_shortlist_respects_multiple_preferred_work_styles(workflow_workspace, work_styles, location_blocked):
    jid = db.insert_job({**manual(), "location": "Hybrid - Boston, United States", "remote_type": "hybrid", "remote": False})
    shortlist.report_link(discovery(jid), "open", "Manual application is open")
    profile = services.selected_profile().model_copy(update={"preferred_work_styles": work_styles})
    row = shortlist.search(view="all", profile=profile)["items"][0]
    assert ("location" in row["preference_reasons"]) is location_blocked
    if not location_blocked:
        assert row["queue"] == "next"


def test_manual_link_ranks_globally_with_canonical_score(workflow_workspace, runner):
    weak = db.insert_job({**manual("Weak Co", "https://careers.example.test/jobs/weak"), "description": "Software development."})
    strong = db.insert_job(manual())
    shortlist.report_link(discovery(weak), "open", "Application form is open")
    report = runner.invoke(app, ["discovery", "report-link", str(discovery(strong)), "--status", "open", "--note", "I can apply manually", "--json"])
    assert report.exit_code == 0, report.output
    result = shortlist.search(min_fit=0, limit=1)
    item = result["items"][0]
    assert item["job_id"] == strong
    assert item["fit"]["score"] == services.job_score(db.get_job(strong))[0]
    assert item["application_url"] == manual()["apply_url"]
    assert item["link_status"] == "user_reported_open"
    assert item["link_last_checked_at"] and item["next_action"] == "apply_manually"
    assert verification.status(discovery(strong))["status"] == "unverified"
    assert shortlist.search(min_fit=0, limit=1, offset=1)["items"][0]["job_id"] == weak
    assert runner.invoke(app, ["shortlist", "--view", "next", "--min-fit", "0", "--json"]).exit_code == 0
    from jobpipe import workflow_runs
    run = workflow_runs.search_opportunities(request_id="manual-handoff", refresh_sources=False,
        criteria={"technologies": ["Python"], "remote": True})["run_id"]
    match = next(row for row in workflow_runs.get_search_results(run)["items"] if row["job_id"] == strong)
    assert match["form_support"] == "unsupported_destination"
    assert match["supported_application_destination"] == manual()["apply_url"]
    workflow_runs.select_opportunities(run_id=run, selected_ids=[match["discovery_id"]], selection_source="fixture")
    workflow_runs.prepare_selected_applications(run)
    assert workflow_runs._rows(run)[-1]["preparation_state"] == "manual_application_handoff"
    assert db.fetch_one("SELECT count(*) FROM application_execution_sessions")[0] == 0


def test_incomplete_manual_import_stays_searchable(initialized_workspace, runner, monkeypatch):
    monkeypatch.setattr("jobpipe.interfaces.cli.app.ingest_url", lambda url: (ParsedJob(source_url=url), "Unable to extract job page"))
    url = "https://careers.example.test/jobs/incomplete"
    result = runner.invoke(app, ["add-url", url])
    assert result.exit_code == 0
    lead = index.search()["items"][0]
    assert {"title", "company", "location", "description"} <= set(lead["missing_fields"])
    assert lead["sources"]
    assert index.search(query="incomplete")["total"] == 1
    assert index.search(query="canonical")["total"] == 1
    assert shortlist.search(view="review", min_fit=0)["items"][0]["application_url"] == url
    rendered = runner.invoke(app, ["discovery", "search"])
    assert "Missing:" in rendered.output and "Sources:" in rendered.output
    assert url in rendered.output


def test_workflow_retains_outside_preferences_before_capacity(workflow_workspace, monkeypatch):
    from jobpipe import workflow_runs
    jobs = [DiscoveredJob(**{**manual("Synthetic Co", f"https://boards.greenhouse.io/synthetic/jobs/{jid}"),
        "provider": "greenhouse", "external_id": str(jid), **overrides})
        for jid, overrides in [(401, {}), (402, {"title": "Senior Technical Recruiter", "location": "Toronto, Canada"})]]
    monkeypatch.setattr("jobpipe.discovery.providers.discover_jobs", lambda source: jobs)
    workflow_runs.search_opportunities(request_id="retain-before-preference", limits={"discoveries": 1},
        criteria={"role_families": ["software_engineering"], "seniority": ["junior"], "remote": True, "location": "United States"})
    leads = index.search(query="Recruiter")["items"]
    assert len(leads) == 1 and leads[0]["filter_outcome"] == "rejected"
    assert leads[0]["canonical_job_id"] is None
    assert not any(item["title"] == "Senior Technical Recruiter" for item in shortlist.search(min_fit=0)["items"])


def test_dead_reports_survive_reimport_and_timeouts_stay_inconclusive(initialized_workspace):
    job = db.insert_job(manual())
    did = discovery(job)
    shortlist.report_link(did, "dead", "The form says applications are closed")
    db.insert_job(manual())
    assert shortlist.search(view="all")["items"][0]["link_status"] == "user_reported_dead"
    shortlist.report_link(did, "open", "The form reopened")
    assert shortlist.search(view="all")["items"][0]["link_status"] == "user_reported_open"
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("UPDATE discovery_link_reports SET reported_at=? WHERE status='open'", ((datetime.now(timezone.utc) - timedelta(days=8)).isoformat(),))
    assert shortlist.search(view="all")["items"][0]["link_status"] == "stale"


def test_cross_source_import_reuses_applied_manual_id(initialized_workspace):
    job = db.insert_job(manual())
    update_status(job, "applied", "Keep this application")
    before = dict(db.get_application(job))
    ats = {**manual(), "provider": "greenhouse", "external_id": "508", "source_id": "greenhouse:fixture"}
    imported = db.insert_job(ats, review_status="new")
    assert imported == job
    with closing(db.connect(mode="rw")) as conn, conn:
        index.add_observation(conn, ats, source_type="greenhouse", source_id="greenhouse:fixture", document_id="508", authoritative=True, canonical_job_id=imported)
    assert index.search()["total"] == 1
    assert dict(db.get_application(job)) == before
    assert db.fetch_one("SELECT count(*) FROM jobs")[0] == 1


def test_ats_ingest_retains_rejected_leads_without_tracker_rows(initialized_workspace, monkeypatch):
    from jobpipe import discovery_service
    from jobpipe.catalog import load_search_profile
    from jobpipe.models import JobSource
    posting = DiscoveredJob(**{**manual(), "provider": "greenhouse", "external_id": "809",
        "title": "Senior Technical Recruiter", "location": "Toronto, Canada"})
    monkeypatch.setattr("jobpipe.discovery.ingest.discover_provider_jobs", lambda source: [posting])
    source = JobSource(provider="greenhouse", company="Fixture Labs", board_token="fixture")
    discovery_service.ingest_sync([source], load_search_profile())
    result = index.search(query="Recruiter")["items"][0]
    assert result["filter_outcome"] == "rejected" and result["filter_reasons"]
    assert result["sources"] == ["greenhouse:fixture"]
    assert db.fetch_one("SELECT count(*) FROM applications")[0] == 0


def test_ingest_counts_cross_source_reuse_as_update(initialized_workspace, monkeypatch):
    from jobpipe import discovery_service
    from jobpipe.catalog import load_search_profile
    from jobpipe.models import JobSource
    payload = {**manual(), "title": "Junior Backend Engineer", "remote": True}
    jid = db.insert_job(payload)
    update_status(jid, "applied", "Existing manual application")
    before = dict(db.get_application(jid))
    posting = DiscoveredJob(**{**payload, "provider": "greenhouse", "external_id": "810"})
    monkeypatch.setattr("jobpipe.discovery.ingest.discover_provider_jobs", lambda source: [posting])
    source = JobSource(provider="greenhouse", company="Fixture Labs", board_token="fixture")
    run, _ = discovery_service.ingest_sync([source], load_search_profile())
    stats = db.fetch_one("SELECT inserted,updated FROM source_run_stats WHERE run_id=?", (run,))
    assert tuple(stats) == (0, 1)
    assert dict(db.get_application(jid)) == before
    assert db.fetch_one("SELECT count(*) FROM jobs")[0] == 1


def test_batch_scoring_reuses_inputs_without_changing_canonical_scores(initialized_workspace, monkeypatch):
    from jobpipe.assessment import knowledge, eligibility
    first = db.insert_job(manual("First Labs", "https://careers.example.test/jobs/first"))
    second = db.insert_job({**manual("Second Labs", "https://careers.example.test/jobs/second"), "description": "Backend software development."})
    expected = {jid: services.job_score(db.get_job(jid)) for jid in (first, second)}
    profile = services.selected_profile()
    original_catalog, original_applicant = knowledge.load_knowledge, eligibility.load_applicant
    calls = {"catalog": 0, "applicant": 0}
    def catalog():
        calls["catalog"] += 1
        return original_catalog()
    def applicant():
        calls["applicant"] += 1
        return original_applicant()
    monkeypatch.setattr(knowledge, "load_knowledge", catalog)
    monkeypatch.setattr(eligibility, "load_applicant", applicant)
    rows = shortlist.search(view="all", profile=profile)["items"]
    assert calls == {"catalog": 1, "applicant": 1}
    assert {row["job_id"]: (row["fit_score"], row["fit"]["notes"]) for row in rows} == expected


def test_merge_keeps_verification_and_user_reports_and_both_urls(initialized_workspace):
    source = "https://careers.example.test/jobs/detail"
    application = "https://careers.example.test/jobs/apply"
    with closing(db.connect(mode="rw")) as conn, conn:
        mail, _ = index.add_observation(conn, {"title": "Junior Software Engineer", "source_url": source},
            source_type="gmail", source_id="gmail:private.example", document_id="mail", private=True)
    verification._record({"discovery_id": mail, "status": "verification_error", "error_code": "request_timeout"})
    shortlist.report_link(mail, "dead", "Private link report")
    job = db.insert_job({**manual(), "source_url": source, "apply_url": application})
    current = discovery(job)
    assert index.search(include_private=True)["total"] == 1
    assert verification.status(current)["attempts"][0]["error_code"] == "request_timeout"
    assert index.get_evidence(current)["link_reports"] == []
    assert len(index.get_evidence(current, include_private=True)["link_reports"]) == 1
    with closing(db.connect(mode="rw")) as conn, conn:
        again, _ = index.add_observation(conn, {"source_url": source}, source_type="gmail", source_id="gmail:private.example", document_id="mail2", private=True)
    assert again == current
    assert db.insert_job(manual("Fixture Labs", application + "?utm_source=again")) == job


@pytest.mark.parametrize("failure", [TimeoutError(), verification._ATSHTTPStatusError(403), verification._ATSHTTPStatusError(429)])
def test_failed_link_check_is_inconclusive_and_preserves_prior_evidence(workflow_workspace, failure):
    from test_verification import _lead
    did = _lead("https://boards.greenhouse.io/example/jobs/901")
    posting = {"id": 901, "title": "Junior Software Engineer", "absolute_url": "https://boards.greenhouse.io/example/jobs/901",
        "content": DESCRIPTION, "location": {"name": "Remote - United States"}}
    verification.verify_discovery(did, fetcher=lambda _: posting)
    def fail(_):
        raise failure
    verification.verify_discovery(did, fetcher=fail)
    row = next(item for item in shortlist.search(view="all")["items"] if item["discovery_id"] == did)
    assert row["link_status"] == "inconclusive"
    assert row["previous_verified_status"] == "verified_active"
    assert row["previous_verified_at"] and row["link_last_checked_at"]
    assert row["queue"] == "review"


@pytest.mark.parametrize("failure", [TimeoutError(), verification._ATSHTTPStatusError(403)])
def test_first_failed_check_is_inconclusive_without_prior_ats_evidence(initialized_workspace, failure):
    from test_verification import _lead
    did = _lead("https://boards.greenhouse.io/example/jobs/907")
    def fail(_):
        raise failure
    verification.verify_discovery(did, fetcher=fail)
    row = shortlist.search(view="all")["items"][0]
    assert row["link_status"] == "inconclusive" and row["link_last_checked_at"]
    assert row["previous_verified_status"] is None


def test_employer_conflict_is_inconclusive_not_an_open_link(initialized_workspace):
    from test_verification import _lead
    did = _lead("https://boards.greenhouse.io/example/jobs/908")
    verification.verify_discovery(did, fetcher=lambda _: {"id": 908, "title": "Junior Software Engineer", "companyName": "Different Employer"})
    row = shortlist.search(view="all")["items"][0]
    assert row["link_status"] == "inconclusive" and row["link_last_checked_at"]


@pytest.mark.parametrize("payload", [{}, {"id": 902}, {"id": 999, "title": "Wrong opening"}])
def test_successful_http_response_needs_matching_posting_identity(initialized_workspace, payload):
    from test_verification import _lead
    did = _lead("https://boards.greenhouse.io/example/jobs/902")
    result = verification.verify_discovery(did, fetcher=lambda _: payload)
    assert result["status"] == "verification_error"
    assert result["error_code"] in {"provider_identity_mismatch", "invalid_posting"}
    assert not shortlist.search(min_fit=0)["items"]


def test_explicit_closure_needs_identity_but_can_omit_title(initialized_workspace):
    from test_verification import _lead
    did = _lead("https://boards.greenhouse.io/example/jobs/905")
    result = verification.verify_discovery(did, fetcher=lambda _: {"id": 905, "active": False})
    assert result["status"] == "verified_closed"
    assert shortlist.search(view="all")["items"][0]["link_status"] == "verified_closed"


def test_best_link_falls_back_to_valid_posting_url(initialized_workspace):
    jid = db.insert_job({**manual(), "apply_url": "javascript:invalid"})
    row = shortlist.search(view="all")["items"][0]
    assert row["job_id"] == jid and row["application_url"] == manual()["source_url"]
    assert "application_url" not in row["missing_fields"]


def test_user_reports_are_url_scoped_and_private_reports_stay_private(initialized_workspace):
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = index.add_observation(conn, {"title": "Private role", "apply_url": "https://private.example.test/jobs/1"},
            source_type="gmail", source_id="gmail:private.example", document_id="private", private=True)
    shortlist.report_link(did, "dead", "PRIVATE_REPORT_SENTINEL")
    assert shortlist.search(view="all")["total"] == 0
    assert "PRIVATE_REPORT_SENTINEL" not in json.dumps(shortlist.search(view="all"))
    with closing(db.connect(mode="rw")) as conn, conn:
        index.add_observation(conn, {"title": "Public role", "apply_url": "https://public.example.test/jobs/1"},
            source_type="manual", source_id="public", document_id="public", target_discovery_id=did)
    public = shortlist.search(view="all")["items"][0]
    assert public["link_status"] == "unchecked" and "PRIVATE_REPORT_SENTINEL" not in json.dumps(public)
    assert not index.get_evidence(did)["link_reports"]
    assert index.search(query="private")["total"] == 0
    assert index.search(query="private", include_private=True)["total"] == 1


def test_verification_batch_reuses_fresh_evidence(initialized_workspace, monkeypatch):
    from test_verification import _lead
    did = _lead("https://boards.greenhouse.io/example/jobs/903")
    verification.verify_discovery(did, fetcher=lambda _: {"id": 903, "title": "Junior Software Engineer", "content": DESCRIPTION})
    def forbidden(*args, **kwargs):
        raise AssertionError("Fresh evidence was fetched again")
    monkeypatch.setattr(verification, "verify_discovery", forbidden)
    assert verification.batch()["items"] == [{"discovery_id": did, "status": "verified_active", "reused": True,
        "verified_at": verification.status(did)["verified_at"]}]


def test_two_existing_histories_are_preserved_and_flagged(initialized_workspace):
    one = db.insert_job(manual("Fixture Labs", "https://careers.example.test/jobs/one"))
    two = db.insert_job(manual("Fixture Labs", "https://careers.example.test/jobs/two"))
    update_status(one, "applied", "First history")
    update_status(two, "applied", "Second history")
    before = [dict(db.get_application(jid)) for jid in (one, two)]
    db.update_job(two, {"apply_url": manual("", "https://careers.example.test/jobs/one")["apply_url"]})
    assert index.search()["total"] == 2
    assert [dict(db.get_application(jid)) for jid in (one, two)] == before
    assert any("conflict" in row["evidence"] for row in index.get_evidence(discovery(one))["possible_duplicates"])
    assert {i["job_id"] for i in shortlist.search(view="followups")["items"]} == {one, two}


def test_verifying_conflicting_histories_keeps_requested_record(initialized_workspace):
    ats = db.insert_job({**manual("Example", "https://careers.example.test/older-posting"),
        "provider": "greenhouse", "external_id": "906"})
    url = "https://boards.greenhouse.io/example/jobs/906"
    imported = db.insert_job(manual("Example", url))
    for jid in (ats, imported):
        update_status(jid, "applied", f"History for {jid}")
    protected = [dict(db.get_application(jid)) for jid in (ats, imported)]
    Path("data/job_sources.yaml").write_text(yaml.safe_dump([{"provider": "greenhouse", "company": "Example", "board_token": "example"}]))
    did = discovery(imported)
    result = verification.verify_discovery(did, fetcher=lambda _: {"id": 906, "title": "Junior Software Engineer",
        "absolute_url": url, "content": DESCRIPTION, "location": {"name": "Remote - United States"}})
    assert result["status"] == "verified_active" and result["discovery_id"] == did
    assert index.search()["total"] == 2
    assert [dict(db.get_application(jid)) for jid in (ats, imported)] == protected
    assert any("conflict" in row["evidence"] for row in index.get_evidence(did)["possible_duplicates"])


def test_upgrade_reconciles_legacy_duplicates_without_refreshing_evidence(initialized_workspace):
    one = db.insert_job(manual("Fixture Labs", "https://careers.example.test/jobs/one"))
    two = db.insert_job(manual("Fixture Labs", "https://careers.example.test/jobs/two"))
    update_status(one, "applied", "Preserve the original handoff")
    protected = dict(db.get_application(one))
    old_id = discovery(two)
    # Simulate a legacy index which retained two canonical rows for one URL.
    with closing(db.connect(mode="rw")) as conn, conn:
        row = conn.execute("SELECT id,facts_json FROM job_observations WHERE discovery_id=?", (old_id,)).fetchone()
        facts = json.loads(row["facts_json"])
        facts.update(source_url="https://careers.example.test/jobs/one", apply_url="https://careers.example.test/jobs/one")
        conn.execute("UPDATE job_observations SET source_url=?,facts_json=?,last_seen_at=? WHERE id=?",
            (facts["source_url"], json.dumps(facts), "2020-01-01T00:00:00+00:00", row["id"]))
        observed = dict(conn.execute("SELECT id,last_seen_at FROM job_observations").fetchall())
    db.init_database()
    db.init_database()
    assert index.search()["total"] == 1
    assert discovery(one) == discovery(two)
    assert index.get_discovery(old_id)["canonical_job_id"] == one
    assert db.get_job(two) is not None
    assert dict(db.get_application(one)) == protected
    assert dict(db.fetch_all("SELECT id,last_seen_at FROM job_observations")) == observed


def test_upgrade_indexes_source_terms_for_legacy_incomplete_leads(initialized_workspace):
    jid = db.insert_job({"source_url": "https://careers.example.test/jobs/uniquestublead"})
    did = discovery(jid)
    with closing(db.connect(mode="rw")) as conn, conn:
        # Simulate a projection produced before URL/source terms were indexed.
        conn.execute("UPDATE discovery_public SET metadata=? WHERE discovery_id=?", ("", did))
        conn.execute("UPDATE discovery_private SET metadata=? WHERE discovery_id=?", ("", did))
    assert index.search(query="uniquestublead")["total"] == 0
    db.init_database()
    assert index.search(query="uniquestublead")["items"][0]["canonical_job_id"] == jid


def test_shared_form_url_does_not_identify_text_only_jobs(initialized_workspace):
    one = db.insert_job({"title": "Junior Backend Engineer", "company": "Fixture Labs", "apply_url": "https://example.test/application"})
    two = db.insert_job({"title": "Junior Data Engineer", "company": "Fixture Labs", "apply_url": "https://example.test/application"})
    db.init_database()
    assert one != two and index.search()["total"] == 2


def test_private_redirect_verification_requires_inbox_capability(initialized_workspace):
    import asyncio
    from mcp import Client
    from jobpipe.mcp_server import create_server
    with closing(db.connect(mode="rw")) as conn, conn:
        old_id, _ = index.add_observation(conn, {"source_url": manual()["source_url"]},
            source_type="gmail", source_id="gmail:private.example", document_id="private", private=True)
    facts = {**manual(), "provider": "greenhouse", "external_id": "904"}
    jid = db.insert_job(facts)
    with closing(db.connect(mode="rw")) as conn, conn:
        current, _ = index.add_observation(conn, facts, source_type="greenhouse", source_id="greenhouse:fixture",
            document_id="904", authoritative=True, canonical_job_id=jid)
    assert old_id != current
    async def check():
        async with Client(create_server(enable_applicant_profile_read=True, enable_discovery_verification=True)) as client:
            for tool in ("get_verification_status", "get_verification_evidence", "verify_discovered_job"):
                result = (await client.call_tool(tool, {"discovery_id": old_id})).structured_content
                assert result["error"]["code"] == "permission_denied"
    asyncio.run(check())


def test_email_first_title_similarity_is_private_suggestion(initialized_workspace):
    with closing(db.connect(mode="rw")) as conn, conn:
        private, _ = index.add_observation(conn, {**manual(), "source_url": "https://private.example.test/opening/1", "apply_url": ""},
            source_type="gmail", source_id="gmail:private.example", document_id="private", private=True)
    jid = db.insert_job(manual())
    assert index.search(include_private=True)["total"] == 2
    assert not index.get_evidence(discovery(jid))["possible_duplicates"]
    suggestions = index.get_evidence(discovery(jid), include_private=True)["possible_duplicates"]
    assert suggestions == [{"discovery_id": private, "evidence": "similar company and title; identity unconfirmed"}]


def test_init_preserves_empty_source_config(initialized_workspace, runner):
    config = Path("data/job_sources.yaml")
    config.write_text("[]\n")
    assert runner.invoke(app, ["init"]).exit_code == 0
    assert config.read_text() == "[]\n"


def test_fixture_shortlist_example(last_batch, capsys):
    jid = db.insert_job(manual("Example Labs"))
    shortlist.report_link(discovery(jid), "open", "User confirmed a manual application form")
    shortlist.render(shortlist.search(view="all", min_fit=0))
    output = capsys.readouterr().out
    assert "user_reported_dead" in output and "Technical assessment pending" in output
    assert "LandOffer" in output and "Mercury Insurance" in output and "Example Labs" in output
