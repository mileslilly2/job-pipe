"""End-to-end stdio acceptance using synthetic provider transports only."""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters
import yaml

from jobpipe import db


def email(mid, subject, body):
    data = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return {"id": mid, "threadId": "thread-" + mid, "internalDate": "1700000000000",
            "payload": {"mimeType": "text/html", "headers": [{"name": "Subject", "value": subject},
                        {"name": "From", "value": "synthetic@example.invalid"}], "body": {"data": data}}}


def test_independent_promotion_and_sync_permissions(initialized_workspace):
    from jobpipe.mcp_server import create_server
    from jobpipe.discovery_index import add_observation
    with db.connect(mode="rw") as conn:
        add_observation(conn, {"title": "Privateonlykeyword Engineer"}, source_type="gmail", source_id="gmail:synthetic", document_id="synthetic", private=True)
    async def run():
        for flags in ({"enable_local_writes": True}, {"enable_discovery_promotion": True}, {"enable_inbox_read": True}):
            async with Client(create_server(**flags)) as session:
                for name, args in (("promote_discovered_job", {"discovery_id": 1}), ("sync_job_inbox", {})):
                    result = await session.call_tool(name, args)
                    assert result.structured_content["error"]["code"] == "permission_denied"
                result = await session.call_tool("search_discovery_index", {"query": "Privateonlykeyword"})
                assert result.structured_content["data"]["total"] == 0
    asyncio.run(run())


def test_two_real_stdio_sessions(initialized_workspace, monkeypatch):
    root = initialized_workspace
    (root / "data/job_sources.yaml").write_text(yaml.safe_dump([
        {"provider": "greenhouse", "company": "Acme", "board_token": "fixture", "enabled": True}]))
    (root / "data/search_profiles.yaml").write_text(yaml.safe_dump([{
        "name": "miles", "preferred": ["backend_api"], "positive_keywords": ["python", "api"],
        "excluded_levels": ["senior", "manager"]}]))
    job = db.insert_job({"provider": "greenhouse", "external_id": "100", "title": "Junior Backend Engineer", "company": "Acme", "apply_url": "https://example.invalid/job/100"})
    with db.connect(mode="rw") as conn:
        conn.execute("UPDATE applications SET status='applied' WHERE job_id=?", (job,))
        account_ref = hashlib.sha256(b"synthetic@example.invalid").hexdigest()
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,query,labels_json) VALUES(1,?,'connected','jobs','[]')", (account_ref,))
        before_applications = [tuple(row) for row in conn.execute("SELECT * FROM applications ORDER BY id")]
    before_profile = (root / "data/profiles/candidate.yaml").read_bytes()
    messages = [
        email("alert", "Your job alert", '<a href="https://example.invalid/job/a">Python Automation Engineer at Beta</a><a href="https://example.invalid/job/b">Backend Developer at Gamma</a><a href="https://example.invalid/job/c">Data Engineer at Delta</a>'),
        email("recruiter", "Recruiting opportunity", "Recruiter contract role: Python Automation Engineer moonflowersecret; $80/hour"),
        email("duplicate", "Job alert", '<a href="https://example.invalid/job/100?utm_source=email">Junior Backend Engineer at Acme</a>'),
        email("confirmation", "We received your application", "Thank you for applying to Acme for Junior Backend Engineer."),
        email("interview", "Interview invitation", "Acme invites you to schedule your interview for Junior Backend Engineer."),
        email("rejection", "Application update", "Unfortunately your application for Acme Junior Backend Engineer will not proceed."),
        email("unrelated", "Dinner", "Hello from a friend."),
    ]
    fixture = root / "fake-inbox.json"
    fixture.write_text(json.dumps(messages))
    mock_dir = root / "transport_mock"
    mock_dir.mkdir()
    (mock_dir / "sitecustomize.py").write_text('''
import json, os, socket
from pathlib import Path
import jobpipe.inbox.service as inbox
import jobpipe.discovery.providers.greenhouse as greenhouse
def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected network access")
socket.socket.connect = forbidden
def fetch(url):
    return {"jobs": [
        {"id": 100, "title": "Junior Backend Engineer", "location": {"name": "Remote US"}, "content": "Python automation API", "absolute_url": "https://example.invalid/job/100"},
        {"id": 101, "title": "Senior Backend Engineer", "location": {"name": "Remote US"}, "content": "Python API", "absolute_url": "https://example.invalid/job/101"},
        {"id": 102, "title": "Sales Director", "location": {"name": "US"}, "content": "Sales", "absolute_url": "https://example.invalid/job/102"}]}
greenhouse._fetch_json = fetch
class Fake:
    def __init__(self, credentials):
        self.messages = {m['id']: m for m in json.loads(Path(os.environ['SYNTH_INBOX']).read_text())}
    def profile(self): return {'historyId': '100', 'emailAddress': 'synthetic@example.invalid'}
    def history(self, history_id, page_token=None): return {'historyId': '100', 'history': []}
    def list_messages(self, query, labels, page_token):
        keys = list(self.messages); start = int(page_token or 0); end = start + 3
        return {'messages': [{'id': i} for i in keys[start:end]], **({'nextPageToken': str(end)} if end < len(keys) else {})}
    def get_message(self, message_id): return self.messages[message_id]
inbox._load_credentials = lambda: None
inbox.GmailProvider = Fake
''')
    repo = Path(__file__).resolve().parents[1]
    env = {"PYTHONPATH": os.pathsep.join([str(mock_dir), str(repo)]), "PYTHONDONTWRITEBYTECODE": "1", "SYNTH_INBOX": str(fixture)}
    transcript = {"transport": "stdio", "synthetic_only": True, "steps": []}

    @asynccontextmanager
    async def client(*flags):
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "jobpipe.mcp_server", "--workspace", str(root), *flags], cwd="/tmp", env=env)
        async with Client(params, read_timeout_seconds=60) as session:
            yield session

    async def call(session, name, args=None, error=None):
        response = await session.call_tool(name, args or {})
        payload = response.structured_content
        assert payload["ok"] == (error is None), payload
        if error:
            assert payload["error"]["code"] == error
            return payload
        return payload["data"]

    async def run():
        async with client("--enable-ingest") as session:
            assert len((await session.list_tools()).tools) == 39
            await call(session, "sync_job_inbox", error="permission_denied")
            await call(session, "list_inbox_events", error="permission_denied")
            await call(session, "promote_discovered_job", {"discovery_id": 1}, error="permission_denied")
            await call(session, "search_discovery_index", {"include_eligibility": True}, error="permission_denied")
            started = await call(session, "ingest_sources")
            for _ in range(300):
                run = await call(session, "get_discovery_status", {"run_id": started["run_id"]})
                if run["run"]["status"] != "running":
                    break
                await asyncio.sleep(.05)
            assert run["run"]["status"] == "completed"
            assert (run["fetched"], run["passed"], run["indexed"]) == (3, 1, 3)
            assert (await call(session, "search_discovery_index", {"filter_outcome": "rejected"}))["total"] == 2
        async with client("--enable-inbox-sync", "--enable-inbox-read") as session:
            result = await call(session, "sync_job_inbox", {"days": 30})
            assert result["status"] == "complete" and result["counts"]["inspected"] == 7
            assert result["counts"]["discoveries"] == 4 and result["counts"]["events"] == 3
            matches = await call(session, "search_discovery_index", {"query": '"python automation"'})
            assert matches["total"] >= 1
            all_jobs = await call(session, "search_discovery_index")
            assert all_jobs["total"] == 7
            ats = next(item for item in all_jobs["items"] if item.get("canonical_job_id") == job)
            evidence = await call(session, "get_job_evidence", {"discovery_id": ats["discovery_id"]})
            assert any(item["source_type"] == "gmail" for item in evidence["items"])
            proposed = await call(session, "list_inbox_events")
            assert proposed["total"] == 3
            repeat = await call(session, "sync_job_inbox")
            assert repeat["counts"]["discoveries"] == repeat["counts"]["events"] == 0
            transcript.update(sync=result, total_discoveries=all_jobs["total"], events=proposed["total"], repeat=repeat)
        command = await asyncio.to_thread(subprocess.run, [sys.executable, "-m", "jobpipe.cli", "discovery", "reindex"],
                                          cwd=root, env=env, capture_output=True, text=True, timeout=60)
        assert command.returncode == 0, command.stderr
        async with client("--enable-inbox-read", "--enable-applicant-profile-read") as session:
            shared = await call(session, "search_discovery_index")
            assert shared["total"] == 7
            assert (await call(session, "search_discovery_index", {"query": '"python automation"'}))["total"] == matches["total"]
            assessed = await call(session, "search_discovery_index", {"sort_by": "fit", "include_eligibility": True, "limit": 2})
            assert len(assessed["items"]) == 2
            assert assessed["items"][0]["fit_score"] >= assessed["items"][1]["fit_score"]
            assert all("eligibility" in item for item in assessed["items"])
            transcript["reindex"] = "passed"
        async with client() as session:
            public = await call(session, "search_discovery_index")
            assert public["total"] == 3
            assert (await call(session, "search_discovery_index", {"query": "moonflowersecret"}))["total"] == 0
            await call(session, "list_inbox_events", error="permission_denied")
            transcript["public_discoveries"] = public["total"]
        async with client("--enable-inbox-sync") as session:
            await call(session, "get_inbox_sync_status")
            await call(session, "list_inbox_events", error="permission_denied")
            assert (await call(session, "search_discovery_index", {"query": "moonflowersecret"}))["total"] == 0
        assert db.get_application(job)["status"] == "applied"
        assert db.fetch_one("SELECT count(*) FROM applications")[0] == 1
        assert [tuple(row) for row in db.fetch_all("SELECT * FROM applications ORDER BY id")] == before_applications
        assert (root / "data/profiles/candidate.yaml").read_bytes() == before_profile
        transcript["index_validation"] = {
            "canonical_backfilled": 1,
            "ats_accepted": 1,
            "ats_rejected": 2,
            "ats_observations": db.fetch_one("SELECT count(*) FROM job_observations WHERE source_type='greenhouse'")[0],
            "email_observations": db.fetch_one("SELECT count(*) FROM job_observations WHERE source_type='gmail'")[0],
            "fts_phrase_results": matches["total"],
        }
        transcript["application_status_unchanged"] = True
        transcript["steps"] = ["tool discovery", "ATS ingestion", "email synchronization", "FTS search", "evidence", "proposed events", "repeat sync", "second independent session", "permission isolation", "no submission"]

    asyncio.run(run())
    if os.environ.get("JOBPIPE_ACCEPTANCE_ARTIFACT"):
        artifact = Path(os.environ["JOBPIPE_ACCEPTANCE_ARTIFACT"])
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(json.dumps(transcript, indent=2))
