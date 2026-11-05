"""Synthetic, local-only tests for the supervised execution state machine."""
from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
import hashlib
from pathlib import Path
import sys
import uuid

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from typer.testing import CliRunner

from jobpipe import application_execution as execution, db, discovery_index
from jobpipe.cli import app


class FakeBrowser:
    def __init__(self, *, supported=True, confirmation=True, submitted=True):
        self.supported = supported
        self.confirmation = confirmation
        self.submitted = submitted
        self.calls = []

    def inspect(self, session_id, url):
        self.calls.append(("inspect", session_id))
        if not self.supported:
            return {"supported": False, "diagnostic": "synthetic unsupported form", "fields": [], "unanswered": []}
        return {"supported": True, "variant": "greenhouse_application_form_v1", "fields": [
            {"id":"full_name", "label":"Full name", "type":"text", "required":True},
            {"id":"email", "label":"Email", "type":"email", "required":True},
            {"id":"attestation", "label":"I agree to the legal attestation", "type":"checkbox", "required":True, "sensitive":True},
        ], "unanswered": [{"field_id":"email", "label":"Email", "required":True}], "validation_errors": []}

    def fill(self, session_id, url, answers, uploads):
        self.calls.append(("fill", dict(answers)))
        fields = [
            {"id":"full_name", "label":"Full name", "type":"text", "required":True, "current_value":answers.get("full_name", "")},
            {"id":"email", "label":"Email", "type":"email", "required":True, "current_value":answers.get("email", "")},
            {"id":"attestation", "label":"I agree to the legal attestation", "type":"checkbox", "required":True, "sensitive":True, "current_value":bool(answers.get("attestation", False))},
        ]
        form = {"supported":True,"variant":"greenhouse_application_form_v1","fields":fields,"unanswered":[],"validation_errors":[]}
        return {**form, "form":form, "unanswered":[],"validation_errors":[],"browser_state":"open"}

    def submit(self, session_id, url, answers, uploads, expected_fingerprint):
        self.calls.append(("submit", expected_fingerprint))
        return {"confirmed":self.confirmation,"submitted":self.submitted,"kind":"confirmation_page" if self.confirmation else "unknown",
                "sanitized":"Synthetic confirmation"}

    def inspect_confirmation(self, session_id, url):
        return {"confirmed":self.confirmation,"kind":"confirmation_page" if self.confirmation else "unknown","sanitized":"Synthetic reconciliation"}

    def close(self, session_id):
        return None

    def review_window(self, session_id, url, answers, uploads, expected_fingerprint):
        self.calls.append(("review_window", expected_fingerprint))


@pytest.fixture
def execution_job(initialized_workspace, monkeypatch):
    job_id = db.insert_job({"provider":"greenhouse", "external_id":"synthetic-42", "title":"Synthetic Engineer",
        "company":"Fixture Co", "location":"Remote - US", "source_url":"https://boards.greenhouse.io/fixture/jobs/42",
        "apply_url":"https://boards.greenhouse.io/fixture/jobs/42", "status":"saved"}, review_status="saved")
    with closing(db.connect(mode="rw")) as conn, conn:
        discovery_id, _ = discovery_index.add_observation(conn, {"provider":"greenhouse","external_id":"synthetic-42",
            "title":"Synthetic Engineer","company":"Fixture Co","source_url":"https://boards.greenhouse.io/fixture/jobs/42",
            "apply_url":"https://boards.greenhouse.io/fixture/jobs/42"}, source_type="canonical_import", source_id="greenhouse:fixture",
            document_id="synthetic-42", canonical_job_id=job_id)
        now = datetime.now(UTC)
        conn.execute("""INSERT INTO discovery_verification_attempts
            (discovery_id,attempted_at,status,candidate_sources_json,authoritative_source_json,evidence_json,error_code,stale_after,verified_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (discovery_id, now.isoformat(), "verified_active", "[]", "{}",
            json.dumps({"facts":{"apply_url":"https://boards.greenhouse.io/fixture/jobs/42"}}), None,
            (now + timedelta(days=2)).isoformat(), now.isoformat()))
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"ready_for_human_review", "missing_facts":[], "next_action":"human_review"}, []))
    monkeypatch.setattr("jobpipe.applicant_profile.state", lambda: {"revision":7,"active":True})
    monkeypatch.setattr(execution, "_profile_values", lambda: (7, {
        "identity.name":{"value":"Synthetic Applicant","verification_status":"verified","review_state":"accepted","revision_id":5,"evidence":"synthetic fact"},
    }))
    monkeypatch.setattr("jobpipe.services.get_job_eligibility", lambda job_id: {"eligibility":{"status":"eligible","missing_applicant_information":[],"missing_employer_information":[]}})
    monkeypatch.setattr("jobpipe.readiness.get_application_readiness", lambda job_id: {"submission_readiness":"ready_for_human_review","missing_facts":[],"next_action":"human_review"})
    monkeypatch.setattr(execution, "_uploads", lambda job_id: [])
    return job_id


def use_browser(monkeypatch, **kwargs):
    browser = FakeBrowser(**kwargs)
    monkeypatch.setattr(execution, "_adapter_factory", lambda: browser)
    monkeypatch.setattr(execution, "_adapter_instance", browser)
    return browser


def prepare_review(monkeypatch, execution_job):
    browser = use_browser(monkeypatch)
    session = execution.create_session(execution_job)
    session_id = session["id"]
    execution.inspect_form(session_id)
    execution.answer_questions(session_id, {"email":"synthetic@example.test", "attestation":True})
    ready = execution.fill_form(session_id)
    assert ready["state"] == "awaiting_review"
    return session_id, browser


def test_migration_and_session_persist_across_database_reopen(execution_job):
    session = execution.create_session(execution_job)
    with closing(db.connect(mode="ro")) as conn:
        assert conn.execute("SELECT 1 FROM application_execution_sessions WHERE id=?", (session["id"],)).fetchone()
        assert conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=?", (session["id"],)).fetchone()
    assert execution.get_status(session["id"])["state"] == "created"


def test_real_playwright_adapter_on_local_synthetic_greenhouse_form(initialized_workspace, tmp_path):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    html = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html.read_text(encoding="utf-8"))
    session_id = str(uuid.uuid4())
    url = "https://boards.greenhouse.io/fixture/jobs/42"
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4\nsynthetic test resume\n")
    uploads = [{"kind":"resume","path":str(resume),"sha256":hashlib.sha256(resume.read_bytes()).hexdigest()}]
    try:
        inspection = adapter.inspect(session_id, url)
        assert inspection["supported"] is True
        assert {f["label"] for f in inspection["fields"]} >= {"Full name", "Email", "Resume", "Describe your experience with a synthetic test system"}
        assert any(item["field_id"] == "employer_question" for item in inspection["unanswered"])
        answers = {"full_name":"Synthetic Applicant", "email":"synthetic@example.test",
                   "employer_question":"Synthetic answer supplied for a browser fixture.", "consent":True}
        filled = adapter.fill(session_id, url, answers, uploads)
        assert not filled["unanswered"]
        assert next(f for f in filled["fields"] if f["id"] == "resume")["current_value"] == ["resume.pdf"]
        expected_fp = adapter._form_fingerprint(filled["form"])
        confirmation = adapter.submit(session_id, url, answers, uploads, expected_fp)
        assert confirmation["confirmed"] is True, confirmation
        assert confirmation["kind"] == "confirmation_page"
    finally:
        adapter.close(session_id)


def test_real_playwright_adapter_refuses_unknown_control(initialized_workspace, tmp_path):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    fixture = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    html = fixture.read_text(encoding="utf-8").replace('type="tel"', 'type="date"')
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    try:
        result = adapter.inspect(session_id, "https://boards.greenhouse.io/fixture/jobs/42")
        assert result["supported"] is False
        assert result["unsupported_controls"]
        assert "Unsupported form controls" in result["diagnostic"]
    finally:
        adapter.close(session_id)


def test_real_playwright_material_form_change_after_approval_invalidates_grant(execution_job, monkeypatch, tmp_path):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    fixture = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    original_html = fixture.read_text(encoding="utf-8")
    changed_html = original_html.replace("Describe your experience with a synthetic test system",
                                        "Describe your experience with a changed synthetic test system")
    session_id = execution.create_session(execution_job)["id"]
    original_adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=original_html)
    resume = tmp_path / "synthetic-resume.pdf"
    resume.write_bytes(b"%PDF-1.4\nsynthetic resume\n")
    upload = {"kind":"resume", "path":str(resume), "sha256":hashlib.sha256(resume.read_bytes()).hexdigest()}
    monkeypatch.setattr(execution, "_adapter_factory", lambda: original_adapter)
    monkeypatch.setattr(execution, "_adapter_instance", original_adapter)
    monkeypatch.setattr(execution, "_uploads", lambda job_id: [upload])
    try:
        execution.inspect_form(session_id)
        execution.answer_questions(session_id, {"email":"synthetic@example.test", "employer_question":"Synthetic answer", "consent":True})
        assert execution.fill_form(session_id)["state"] == "awaiting_review"
        snapshot = execution.review(session_id)
        execution.issue_submission_grant(session_id, snapshot["fingerprint"],
            f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
        changed_adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=changed_html)
        monkeypatch.setattr(execution, "_adapter_factory", lambda: changed_adapter)
        monkeypatch.setattr(execution, "_adapter_instance", changed_adapter)
        result = execution.submit(session_id)
        assert result["state"] == "awaiting_review"
        assert result["review_fingerprint"] is None
        assert result["submission_authorized"] is False
    finally:
        original_adapter.close(session_id)


def test_real_playwright_submission_without_confirmation_stays_uncertain(execution_job, monkeypatch, tmp_path):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    fixture = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    html = fixture.read_text(encoding="utf-8").replace("Thank you for applying", "Your request will be reviewed")
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)

    class CountingAdapter:
        def __init__(self, delegate):
            self.delegate = delegate
            self.submit_calls = 0
        def __getattr__(self, name):
            return getattr(self.delegate, name)
        def submit(self, *args, **kwargs):
            self.submit_calls += 1
            return self.delegate.submit(*args, **kwargs)

    counting = CountingAdapter(adapter)
    monkeypatch.setattr(execution, "_adapter_factory", lambda: counting)
    monkeypatch.setattr(execution, "_adapter_instance", counting)
    resume = tmp_path / "synthetic-resume.pdf"
    resume.write_bytes(b"%PDF-1.4\nsynthetic resume\n")
    upload = {"kind":"resume", "path":str(resume), "sha256":hashlib.sha256(resume.read_bytes()).hexdigest()}
    monkeypatch.setattr(execution, "_uploads", lambda job_id: [upload])
    session_id = execution.create_session(execution_job)["id"]
    try:
        execution.inspect_form(session_id)
        execution.answer_questions(session_id, {"email":"synthetic@example.test", "employer_question":"Synthetic answer", "consent":True})
        assert execution.fill_form(session_id)["state"] == "awaiting_review"
        snapshot = execution.review(session_id)
        execution.issue_submission_grant(session_id, snapshot["fingerprint"],
            f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
        uncertain = execution.submit(session_id)
        assert uncertain["state"] == "submission_uncertain"
        assert uncertain["confirmation"]["kind"] == "unknown"
        with pytest.raises(ValueError, match="already attempted"):
            execution.submit(session_id)
        assert counting.submit_calls == 1
    finally:
        adapter.close(session_id)


def test_playwright_fixture_redirect_cannot_escape_to_external_destination(initialized_workspace):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    html = """<!doctype html><meta charset='utf-8'><script>
      window.location.replace('https://example.invalid/external-application');
    </script><p>synthetic redirect fixture</p>"""
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    try:
        with pytest.raises(Exception):
            adapter.inspect(session_id, "https://boards.greenhouse.io/fixture/jobs/42")
        with pytest.raises(ValueError, match="outside the supported"):
            adapter._validate_location("https://example.invalid/external-application")
    finally:
        adapter.close(session_id)


def test_unsupported_form_pauses_and_does_not_fill(execution_job, monkeypatch):
    use_browser(monkeypatch, supported=False)
    session_id = execution.create_session(execution_job)["id"]
    paused = execution.inspect_form(session_id)
    assert paused["state"] == "needs_human_intervention"
    assert paused["intervention"][0]["kind"] == "unsupported_form"


def test_verified_mapping_provenance_and_sensitive_fields(execution_job, monkeypatch):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    form_answers = browser.calls[-1][1]
    assert form_answers["full_name"] == "Synthetic Applicant"
    assert form_answers["email"] == "synthetic@example.test"
    assert form_answers["attestation"] is True
    review = execution.review(session_id)["snapshot"]
    full_name = next(field for field in review["completed_fields"] if field["field_id"] == "full_name")
    assert full_name["provenance"][0]["fact_key"] == "identity.name"
    assert review["attestations_and_consent"][0]["label"] == "I agree to the legal attestation"


def test_submission_requires_trusted_snapshot_approval_and_is_single_use(execution_job, monkeypatch):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    with pytest.raises(ValueError, match="human-approved"):
        execution.submit(session_id)
    snapshot = execution.review(session_id)
    wrong = f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]} extra"
    with pytest.raises(ValueError, match="did not match"):
        execution.issue_submission_grant(session_id, snapshot["fingerprint"], wrong)
    phrase = f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}"
    grant = execution.issue_submission_grant(session_id, snapshot["fingerprint"], phrase)
    assert grant["single_use"] is True
    result = execution.submit(session_id)
    assert result["state"] == "confirmed_submitted"
    assert result["confirmation"]["kind"] == "confirmation_page"
    assert db.get_application(execution_job)["status"] == "applied"
    with pytest.raises(ValueError, match="already attempted"):
        execution.submit(session_id)
    assert [call[0] for call in browser.calls].count("submit") == 1


def test_form_change_before_click_invalidates_review_without_uncertain_submission(execution_job, monkeypatch):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(session_id)
    execution.issue_submission_grant(session_id, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    browser.submitted = False
    browser.confirmation = False
    result = execution.submit(session_id)
    assert result["state"] == "awaiting_review"
    assert result["review_fingerprint"] is None


def test_readiness_change_after_approval_revokes_grant_before_submission(execution_job, monkeypatch):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(session_id)
    execution.issue_submission_grant(session_id, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"blocked", "missing_facts":["work authorization"], "next_action":"review facts"}, []))
    result = execution.submit(session_id)
    assert result["state"] == "awaiting_review"
    assert not result["submission_authorized"]
    assert "readiness" in result["outstanding"][0]
    assert not any(call[0] == "submit" for call in browser.calls)


def test_uncertain_submission_reconciles_without_retry(execution_job, monkeypatch):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(session_id)
    execution.issue_submission_grant(session_id, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    browser.confirmation = False
    uncertain = execution.submit(session_id)
    assert uncertain["state"] == "submission_uncertain"
    assert execution.inspect_confirmation(session_id)["state"] == "submission_uncertain"
    browser.confirmation = True
    confirmed = execution.inspect_confirmation(session_id)
    assert confirmed["state"] == "confirmed_submitted"
    assert db.get_application(execution_job)["status"] == "applied"
    assert [call[0] for call in browser.calls].count("submit") == 1


def test_answers_invalidate_review_and_cancel_revokes_authorization(execution_job, monkeypatch):
    session_id, _browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(session_id)
    execution.issue_submission_grant(session_id, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    with pytest.raises(ValueError):
        execution.answer_questions(session_id, {"email":"new@example.test"})
    assert execution.cancel(session_id)["state"] == "cancelled"


def test_independent_mcp_client_runs_synthetic_flow_with_local_cli_approval(execution_job, tmp_path, monkeypatch):
    root = tmp_path
    shim = root / "mcp_fixture"
    shim.mkdir()
    fixture_html = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    (shim / "sitecustomize.py").write_text('''
from jobpipe import application_execution as ae, applicant_profile, services, readiness
class Browser:
 def inspect(self, session_id, url):
  return {"supported":True,"variant":"greenhouse_application_form_v1","fields":[
   {"id":"full_name","label":"Full name","type":"text","required":True},
   {"id":"email","label":"Email","type":"email","required":True},
   {"id":"employer_question","label":"Describe your experience with a synthetic test system","type":"textarea","required":True},
   {"id":"consent","label":"I agree to the legal attestation","type":"checkbox","required":True,"sensitive":True}],
   "unanswered":[{"field_id":"email","label":"Email","required":True}],"validation_errors":[]}
 def fill(self, session_id, url, answers, uploads):
  fields=[{"id":"full_name","label":"Full name","type":"text","required":True,"current_value":answers.get("full_name","")},
   {"id":"email","label":"Email","type":"email","required":True,"current_value":answers.get("email","")},
   {"id":"employer_question","label":"Describe your experience with a synthetic test system","type":"textarea","required":True,"current_value":answers.get("employer_question","")},
   {"id":"consent","label":"I agree to the legal attestation","type":"checkbox","required":True,"sensitive":True,"current_value":bool(answers.get("consent",False))}]
  form={"supported":True,"variant":"greenhouse_application_form_v1","fields":fields,"unanswered":[],"validation_errors":[]}
  return {**form,"form":form,"browser_state":"open"}
 def submit(self, session_id, url, answers, uploads, expected_fingerprint):
  return {"confirmed":True,"submitted":True,"kind":"confirmation_page","sanitized":"Synthetic confirmation"}
 def inspect_confirmation(self, session_id, url):
  return {"confirmed":True,"kind":"confirmation_page","sanitized":"Synthetic confirmation"}
 def close(self, session_id): pass
 def review_window(self, session_id, url, answers, uploads, expected_fingerprint): pass
ae.set_adapter_factory(Browser)
ae._package_state=lambda job:("synthetic-package-fingerprint",{"eligibility_status":"eligible","submission_readiness":"ready_for_human_review","missing_facts":[],"next_action":"human_review"},[])
ae._profile_values=lambda:(7,{"identity.name":{"value":"Synthetic Applicant","verification_status":"verified","review_state":"accepted","revision_id":5,"evidence":"synthetic fixture"}})
ae._uploads=lambda job_id:[]
applicant_profile.state=lambda:{"revision":7,"active":True}
services.get_job_eligibility=lambda job_id:{"eligibility":{"status":"eligible","missing_applicant_information":[],"missing_employer_information":[]}}
readiness.get_application_readiness=lambda job_id:{"submission_readiness":"ready_for_human_review","missing_facts":[],"next_action":"human_review"}
''', encoding="utf-8")

    async def flow():
        async def session(flags):
            params = StdioServerParameters(command=sys.executable,
                args=["-m", "jobpipe.mcp_server", "--workspace", str(root), *flags], cwd="/tmp",
                env={"PYTHONDONTWRITEBYTECODE":"1", "PYTHONPATH":str(shim)})
            return Client(params, read_timeout_seconds=20)

        async with await session(["--enable-applicant-profile-read", "--enable-application-execution"]) as client:
            started = (await client.call_tool("application_execution_start", {"job_id":execution_job})).structured_content
            assert started["ok"], started
            session_id = started["data"]["id"]
            inspected = (await client.call_tool("application_execution_inspect", {"session_id":session_id})).structured_content
            assert inspected["data"]["state"] == "inspecting", inspected["data"].get("intervention")
            pending = (await client.call_tool("application_execution_fill", {"session_id":session_id})).structured_content
            assert pending["data"]["state"] == "needs_information", pending
            denied = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert denied.structured_content["error"]["code"] == "permission_denied"
        answered = CliRunner().invoke(app, ["application-execution", "answer", session_id,
            "--field", "email", "--field", "employer_question", "--field", "consent"],
            input="synthetic@example.test\nSynthetic employer answer.\nyes\n")
        assert answered.exit_code == 0, answered.stdout
        async with await session(["--enable-applicant-profile-read", "--enable-application-execution"]) as client:
            ready = await client.call_tool("application_execution_fill", {"session_id":session_id})
            assert ready.structured_content["data"]["state"] == "awaiting_review"
            reviewed = (await client.call_tool("application_execution_review", {"session_id":session_id})).structured_content
            assert reviewed["data"]["fingerprint"]
            denied = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert denied.structured_content["error"]["code"] == "permission_denied"
        return session_id, reviewed["data"]["fingerprint"]

    import asyncio
    session_id, fingerprint = asyncio.run(flow())
    browser = FakeBrowser()
    monkeypatch.setattr(execution, "_adapter_factory", lambda: browser)
    monkeypatch.setattr(execution, "_adapter_instance", browser)
    approved = CliRunner().invoke(app, ["application-execution", "approve", session_id],
        input=f"SUBMIT Fixture Co {fingerprint[:12]}\n")
    assert approved.exit_code == 0, approved.stdout
    assert "authorized" in approved.stdout

    async def submit_and_reopen():
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "jobpipe.mcp_server", "--workspace", str(root), "--enable-applicant-profile-read", "--enable-application-execution", "--enable-application-submission"],
            cwd="/tmp", env={"PYTHONDONTWRITEBYTECODE":"1", "PYTHONPATH":str(shim)})
        async with Client(params, read_timeout_seconds=20) as client:
            submitted = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert submitted.structured_content["data"]["state"] == "confirmed_submitted"
        params = StdioServerParameters(command=sys.executable,
            args=["-m", "jobpipe.mcp_server", "--workspace", str(root), "--enable-applicant-profile-read", "--enable-application-execution", "--enable-application-submission"],
            cwd="/tmp", env={"PYTHONDONTWRITEBYTECODE":"1", "PYTHONPATH":str(shim)})
        async with Client(params, read_timeout_seconds=20) as client:
            status = await client.call_tool("application_execution_status", {"session_id":session_id})
            assert status.structured_content["data"]["state"] == "confirmed_submitted"
            duplicate = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert duplicate.structured_content["error"]["code"] == "invalid_state_transition"
    asyncio.run(submit_and_reopen())
    assert db.get_application(execution_job)["status"] == "applied"


def test_independent_mcp_client_runs_production_playwright_adapter_on_synthetic_form(execution_job, tmp_path, monkeypatch):
    """Run the MCP workflow across processes with real Chromium and zero network access."""
    pytest.importorskip("playwright")
    import asyncio
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter

    root = tmp_path
    shim = root / "mcp_playwright_fixture"
    shim.mkdir()
    fixture_html = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    resume = root / "synthetic-resume.pdf"
    resume.write_bytes(b"%PDF-1.4\nsynthetic resume used only by the local fixture\n")
    resume_hash = hashlib.sha256(resume.read_bytes()).hexdigest()
    sitecustomize = f'''\
from pathlib import Path
from jobpipe import application_execution as ae, applicant_profile, services, readiness
from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
fixture_html = Path({str(fixture_html.resolve())!r}).read_text(encoding="utf-8")
ae.set_adapter_factory(lambda: PlaywrightGreenhouseAdapter(headless=True, fixture_html=fixture_html))
ae._package_state = lambda job: ("synthetic-package-fingerprint", {{"eligibility_status":"eligible", "submission_readiness":"ready_for_human_review", "missing_facts":[], "next_action":"human_review"}}, [])
ae._profile_values = lambda: (7, {{
 "identity.name":{{"value":"Synthetic Applicant","verification_status":"verified","review_state":"accepted","revision_id":5,"evidence":"synthetic fixture"}},
 "contact.email":{{"value":"synthetic@example.test","verification_status":"verified","review_state":"accepted","revision_id":6,"evidence":"synthetic fixture"}},
}})
ae._uploads = lambda job_id: [{{"kind":"resume","path":{str(resume)!r},"sha256":{resume_hash!r}}}]
applicant_profile.state = lambda: {{"revision":7,"active":True}}
services.get_job_eligibility = lambda job_id: {{"eligibility":{{"status":"eligible","missing_applicant_information":[],"missing_employer_information":[]}}}}
readiness.get_application_readiness = lambda job_id: {{"submission_readiness":"ready_for_human_review","missing_facts":[],"next_action":"human_review"}}
'''
    (shim / "sitecustomize.py").write_text(sitecustomize, encoding="utf-8")

    def parameters(*flags):
        return StdioServerParameters(command=sys.executable,
            args=["-m", "jobpipe.mcp_server", "--workspace", str(root), *flags], cwd="/tmp",
            env={"PYTHONDONTWRITEBYTECODE":"1", "PYTHONPATH":str(shim)})

    async def inspect_fill_review():
        async with Client(parameters("--enable-applicant-profile-read", "--enable-application-execution"), read_timeout_seconds=60) as client:
            visible = {tool.name for tool in (await client.list_tools()).tools}
            assert "application_execution_submit" not in visible
            started = (await client.call_tool("application_execution_start", {"job_id":execution_job})).structured_content
            assert started["ok"], started
            session_id = started["data"]["id"]
            inspected = (await client.call_tool("application_execution_inspect", {"session_id":session_id})).structured_content
            assert inspected["ok"] and inspected["data"]["form"].get("variant") == "greenhouse_application_form_v1", {
                "state": inspected["data"]["state"], "form": inspected["data"]["form"],
                "intervention": inspected["data"]["intervention"],
            }
            labels = {field["id"]: field["label"] for field in inspected["data"]["form"]["fields"]}
            assert labels["resume"] == "Resume"
            assert "experience" in labels["employer_question"].casefold()
            pending = (await client.call_tool("application_execution_fill", {"session_id":session_id})).structured_content
            assert pending["data"]["state"] == "needs_information"
            assert {item["field_id"] for item in pending["data"]["outstanding"]} >= {"employer_question", "consent"}
            denied = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert denied.structured_content["error"]["code"] == "permission_denied"
            return session_id

    session_id = asyncio.run(inspect_fill_review())
    answered = CliRunner().invoke(app, ["application-execution", "answer", session_id,
        "--field", "employer_question", "--field", "consent"],
        input="Synthetic answer for the synthetic employer question.\nyes\n")
    assert answered.exit_code == 0, answered.stdout

    async def resumed_review():
        async with Client(parameters("--enable-applicant-profile-read", "--enable-application-execution"), read_timeout_seconds=60) as client:
            ready = (await client.call_tool("application_execution_fill", {"session_id":session_id})).structured_content
            assert ready["data"]["state"] == "awaiting_review", ready["data"]["outstanding"]
            snapshot = ready["data"]["review_snapshot"]
            assert snapshot["form_fingerprint"] and snapshot["uploaded_documents"][0]["kind"] == "resume"
            reviewed = (await client.call_tool("application_execution_review", {"session_id":session_id})).structured_content
            assert reviewed["data"]["fingerprint"]
            denied = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert denied.structured_content["error"]["code"] == "permission_denied"
            return reviewed["data"]["fingerprint"]

    fingerprint = asyncio.run(resumed_review())
    monkeypatch.setattr(execution, "_adapter_factory", lambda: PlaywrightGreenhouseAdapter(
        headless=True, fixture_html=fixture_html.read_text(encoding="utf-8")))
    monkeypatch.setattr(execution, "_adapter_instance", None)
    monkeypatch.setattr(execution, "_uploads", lambda job_id: [{"kind":"resume", "path":str(resume), "sha256":resume_hash}])
    approved = CliRunner().invoke(app, ["application-execution", "approve", session_id],
        input=f"\nSUBMIT Fixture Co {fingerprint[:12]}\n")
    assert approved.exit_code == 0, approved.stdout
    assert "authorized" in approved.stdout

    async def submit_restart_and_check():
        async with Client(parameters("--enable-applicant-profile-read", "--enable-application-execution", "--enable-application-submission"), read_timeout_seconds=60) as client:
            submitted = (await client.call_tool("application_execution_submit", {"session_id":session_id})).structured_content
            assert submitted["data"]["state"] == "confirmed_submitted", submitted
            assert submitted["data"]["confirmation"]["kind"] == "confirmation_page"
        async with Client(parameters("--enable-applicant-profile-read", "--enable-application-execution", "--enable-application-submission"), read_timeout_seconds=60) as client:
            persisted = (await client.call_tool("application_execution_status", {"session_id":session_id})).structured_content
            assert persisted["data"]["state"] == "confirmed_submitted"
            duplicate = await client.call_tool("application_execution_submit", {"session_id":session_id})
            assert duplicate.structured_content["error"]["code"] == "invalid_state_transition"
    asyncio.run(submit_restart_and_check())
    assert db.get_application(execution_job)["status"] == "applied"

