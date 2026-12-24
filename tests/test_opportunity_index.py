"""Regression checks for opportunity retrieval, identity, and v0.5.1 upgrades."""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters
import pytest

from jobpipe.application.tracker import update_status
from jobpipe.core import persistence as db
from jobpipe.core.models import JobSource, SearchProfile
from jobpipe.core.persistence.schema import (
    APPLICATION_EXECUTION_SCHEMA, OPPORTUNITY_SCHEMA, SCHEMA, WORKFLOW_SCHEMA,
)
from jobpipe.discovery import index, service
from jobpipe.discovery.providers import greenhouse
from jobpipe.interfaces.cli.app import app
from jobpipe.use_cases.initialize import init_database

DESCRIPTION = "Build Python and PostgreSQL pipelines. Required qualifications: Python and SQL."
URL = "https://boards.greenhouse.io/acme/jobs/123"


def observe(conn, number, **overrides):
    """Record synthetic ATS evidence using stable document identifiers."""
    facts = {"provider": "lever", "external_id": str(number), "company": "Acme",
             "title": "Junior Data Engineer", "description": DESCRIPTION, "location": "Remote US",
             "remote": True, "posted_at": "2025-01-10", "source_url": f"https://example.test/jobs/{number}"}
    facts.update(overrides)
    return index.add_observation(conn, facts, source_type=facts["provider"], source_id=f"{facts['provider']}:acme",
                                 document_id=str(number), authoritative=True)[0]


def test_identity_across_manual_ats_and_private_alert(initialized_workspace):
    """Recognized ATS aliases and tracking variants share a strong identity."""
    with closing(db.connect()) as conn, conn:
        private, _ = index.add_observation(conn, {"source_url": URL + "?utm_source=mail", "title": "Private title"},
                                          source_type="gmail", source_id="gmail:fixture", document_id="m:0", private=True)
    job_id = index.insert_job({"source_url": "https://job-boards.greenhouse.io/acme/jobs/123/",
                               "title": "Junior Data Engineer", "company": "Acme"})
    update_status(job_id, "applied", "Keep this note")
    before = dict(db.get_application(job_id))
    with closing(db.connect()) as conn, conn:
        first = observe(conn, 123, provider="greenhouse", source_url=URL)
        other_provider = observe(conn, 321, source_url=URL + "?utm_campaign=mirror")
        distinct = observe(conn, 124, provider="greenhouse", source_url=URL.replace("123", "124"))
    assert first == other_provider != distinct
    assert index.get_discovery(private, include_private=True)["discovery_id"] == first
    with pytest.raises(ValueError):
        index.get_discovery(private)
    assert dict(db.get_application(job_id)) == before
    assert index.get_discovery(first)["application_status"] == "applied"
    assert index.search(query="private")["total"] == 0
    assert {item["source_id"] for item in index.get_evidence(first, include_private=True)["items"]} == {
        "gmail:fixture", "manual:url", "greenhouse:acme", "lever:acme",
    }


def test_combined_filters_stable_pages_and_manual_cli(initialized_workspace, runner):
    """Search all matching rows before fit pagination and omit closed leads from handoff."""
    with closing(db.connect()) as conn, conn:
        first, second, third = [observe(conn, number) for number in (1, 2, 3)]
        observe(conn, 4, company="Other")
        observe(conn, 5, location="Remote Canada")
        observe(conn, 6, posted_at=None)
        observe(conn, 7, availability="unavailable")
    filters = dict(query="Python", company="acme", title="data", skill="PostgreSQL", role_family="data_engineering",
                   location="Remote", remote=True, remote_country="US", source="lever:acme", posted_since="2025-01-01",
                   application_status="untracked", shortlist=True, min_fit=0)
    whole = index.search(**filters)
    assert [row["discovery_id"] for row in whole["items"]] == [first, second, third]
    assert all(row["application_method"] == "manual" and row["application_url"] and row["fit_reasons"] for row in whole["items"])
    assert index.search(**filters, limit=1)["next_offset"] == 1
    assert index.search(**filters, limit=1, offset=1)["items"] == whole["items"][1:2]
    result = runner.invoke(app, ["discovery", "search", "--shortlist", "--title", "Data Engineer", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["items"][0]["application_method"] == "manual"


def test_purged_discovery_identity_is_not_reissued(initialized_workspace):
    """Keep draft references from pointing to a new record after an inbox purge."""
    from jobpipe.inbox.service import purge

    with closing(db.connect()) as conn, conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,'test','connected')")
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES('test','a','job_alert')")
        did, _ = index.add_observation(conn, {"title": "Python Engineer", "source_url": "https://example.test/inbox"},
                                      source_type="gmail", source_id="gmail:fixture", document_id="test:a:0", private=True)
    assert purge("a")["observations"] == 1
    with closing(db.connect()) as conn, conn:
        assert observe(conn, 2) > did
    with pytest.raises(ValueError):
        index.get_discovery(did, include_private=True)



def test_availability_uses_observation_age_and_explicit_expiry(initialized_workspace):
    """Availability tracks time and preserves the distinction between unknown and unavailable."""
    with closing(db.connect()) as conn, conn:
        stale = observe(conn, 1)
        expired = observe(conn, 2, expires_at="2000-01-01")
        closed = observe(conn, 3, availability="closed")
        conn.execute("UPDATE job_observations SET last_seen_at='2000-01-01T00:00:00Z' WHERE discovery_id=?", (stale,))
        index.refresh_projection(conn, stale)
    for expected, did in (("stale", stale), ("expired", expired), ("closed", closed)):
        assert index.get_discovery(did)["discovery_status"] == expected
        assert index.search(discovery_status=expected)["items"][0]["discovery_id"] == did
    manual = index.insert_job({"title": "Data Engineer", "company": "Local", "source_url": "https://example.test/listing"})
    lead = index.search(shortlist=True)["items"][0]
    assert lead["job_id"] == manual
    assert lead["discovery_status"] == "unverified" and lead["requires_availability_check"]
    assert service.get_discovery_status()["index_corpus"]["expired_opportunities"] == 1


def test_source_diagnostics_and_repeat_ingest(initialized_workspace, monkeypatch):
    """Malformed rows and failed boards retain earlier observations and measured denominators."""
    acme = JobSource(provider="greenhouse", company="Acme", board_token="acme", include_keywords=["not-a-match"])
    Path("data/job_sources.yaml").write_text(json.dumps([acme.model_dump()]), encoding="utf-8")
    failed = JobSource(provider="greenhouse", company="Unavailable", board_token="failed")
    active = SearchProfile(name="synthetic", excluded_levels=["senior"])
    posting = {"id": 123, "title": "Senior Data Engineer", "absolute_url": URL, "content": DESCRIPTION,
               "updated_at": "2025-02-11T05:00:00Z", "salary": "USD 100000/year"}
    with monkeypatch.context() as patch:
        patch.setattr(greenhouse, "_fetch_json", lambda _: {"jobs": [posting, posting, None, {"title": "missing ID"}]})
        first, _ = service.ingest_sync([acme], active)
        second, _ = service.ingest_sync([acme], active)
    monkeypatch.setattr(greenhouse, "_fetch_json", lambda _: {"invalid": []})
    bad, _ = service.ingest_sync([failed], active)
    status = service.get_discovery_status(second, include_eligibility=True)
    assert status["fetched"] == 4 and status["passed"] == status["inserted"] == 0
    assert status["indexed"] == 2 and status["source_results"][0]["rejected"] == 4
    assert status["source_results"][0]["index_measurement"]["preference_rejected"] == 2
    counts = status["index_run"]
    assert (counts["normalized"], counts["malformed"], counts["unique_opportunities"],
            counts["duplicate_postings"], counts["new_opportunities"]) == (2, 2, 1, 1, 0)
    assert counts["eligible_postings"] is not None
    assert service.get_discovery_status(first)["index_run"]["new_opportunities"] == 1
    assert service.get_discovery_status(bad)["failed_sources"] == 1
    assert service.get_discovery_status(bad)["index_run"] is None
    match = index.search(query="Python", filter_outcome="rejected")["items"][0]
    assert match["job_id"] is None and match["posted_at"] is None and match["source_updated_at"].startswith("2025-02-11")
    assert match["salary_text"] == "USD 100000/year" and match["fit_at_ingest"]["score"] >= 0
    assert index.get_evidence(match["discovery_id"])["total"] == 1
    with closing(db.connect()) as conn, conn:
        conn.execute("UPDATE ingest_runs SET completed_at='2000-01-01T00:00:00+00:00'")
    assert service.get_discovery_status()["source_freshness"]["greenhouse:acme"]["state"] == "stale"


def test_interrupted_source_rolls_back_its_records(initialized_workspace, monkeypatch):
    """A source transaction retains prior boards and discards partial new rows."""
    good = JobSource(provider="greenhouse", company="Acme", board_token="good")
    bad = JobSource(provider="greenhouse", company="Beta", board_token="bad")

    def board(url):
        """Return two records for the second board so the interrupted row is observable."""
        ids = [12] if "/good/" in url else [13, 14]
        return {"jobs": [{"id": number, "title": "Junior Data Engineer", "content": DESCRIPTION,
                          "absolute_url": f"https://example.test/jobs/{number}"} for number in ids]}

    original = index.add_observation

    def interrupted(conn, facts, **kwargs):
        """Raise after writing one record in the second board transaction."""
        result = original(conn, facts, **kwargs)
        if kwargs["source_type"] == "greenhouse" and facts["external_id"] == "14":
            raise RuntimeError("synthetic local interruption")
        return result

    monkeypatch.setattr(greenhouse, "_fetch_json", board)
    monkeypatch.setattr(index, "add_observation", interrupted)
    with pytest.raises(RuntimeError, match="synthetic local interruption"):
        service.ingest_sync([good, bad], SearchProfile(name="synthetic"))
    result = index.search()
    assert result["total"] == 1 and result["items"][0]["company"] == "Acme"
    run_id = db.fetch_one("SELECT max(id) FROM ingest_runs")[0]
    status = service.get_discovery_status(run_id)
    assert status["run"]["status"] == "aborted" and status["index_run"]["normalized"] == 1



def test_upgrade_v051_keeps_stable_history(tmp_path, monkeypatch):
    """Initialize twice over the v0.5.1 DDL and preserve tracker and evidence rows."""
    monkeypatch.chdir(tmp_path)
    with closing(db.connect()) as conn, conn:
        conn.executescript(SCHEMA.removesuffix(OPPORTUNITY_SCHEMA) + APPLICATION_EXECUTION_SCHEMA + WORKFLOW_SCHEMA)
        conn.execute("""INSERT INTO jobs(id,provider,external_id,title,company,source_url,discovered_at,created_at,updated_at)
            VALUES (48,'manual','legacy:48','Python Engineer','Acme',?,'2024-01-01','2024-01-01','2024-01-01')""", (URL,))
        conn.execute("""INSERT INTO applications(job_id,status,notes,applied_at,followup_at,created_at,updated_at)
            VALUES(48,'applied','Existing note','2024-01-02','2024-01-09','2024-01-01','2024-01-02')""")
        conn.execute("INSERT INTO discovered_jobs(id,canonical_job_id,created_at) VALUES(19,48,'2024-01-01')")
        conn.execute("INSERT INTO discovery_job_members(job_id,discovery_id) VALUES(48,19)")
        facts = json.dumps({"title": "Python Engineer", "company": "Acme", "source_url": URL, "discovered_at": "2024-01-01"})
        conn.execute("""INSERT INTO job_observations(discovery_id,source_type,source_id,document_id,source_url,
            observed_at,last_seen_at,fingerprint,facts_json,private,authoritative) VALUES
            (19,'canonical_import','canonical:unattributed','48',?,'2024-01-01','2024-01-01','legacy',?,0,0)""", (URL, facts))
        before = [dict(row) for row in conn.execute("SELECT * FROM job_observations")]
    history = dict(db.get_application(48))
    for _ in range(2):
        init_database()
        assert index.check() == {"status": "ok"}
        assert dict(db.get_application(48)) == history
        assert [dict(row) for row in db.fetch_all("SELECT * FROM job_observations")] == before
        assert not db.fetch_all("PRAGMA foreign_key_check")
        assert index.search(query="Python", application_status="applied")["items"][0]["discovery_id"] == 19
        assert index.search(shortlist=True)["total"] == 0


def test_mcp_search_and_partner_capabilities(initialized_workspace):
    """MCP exposes public ranked leads and keeps applicant evidence gated."""
    index.insert_job({"title": "Python Engineer", "company": "Local", "source_url": "https://example.test/posting"})

    async def check():
        """Launch the installed Python entry point over the real MCP transport."""
        parameters = StdioServerParameters(command=sys.executable,
            args=["-m", "jobpipe.mcp_server", "--workspace", str(initialized_workspace)])
        async with Client(parameters, read_timeout_seconds=20) as client:
            result = (await client.call_tool("search_discovery_index", {"skill": "Python", "shortlist": True})).structured_content
            item = result["data"]["items"][0]
            assert item["job_id"] and item["application_status"] == "saved" and item["application_method"] == "manual"
            denied = (await client.call_tool("search_discovery_index", {"include_eligibility": True})).structured_content
            assert denied["error"]["code"] == "permission_denied"
            status = (await client.call_tool("get_discovery_status", {})).structured_content
            assert status["data"]["index_corpus"]["scope"] == "public"
    asyncio.run(check())
