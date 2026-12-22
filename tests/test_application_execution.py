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

from jobpipe import db, discovery_index
import jobpipe.application.execution as execution
from jobpipe.cli import app


class FakeBrowser:
    def __init__(self, *, supported=True, confirmation=True, submitted=True):
        self.supported = supported
        self.confirmation = confirmation
        self.submitted = submitted
        self.calls = []
        self.security_challenge = False
        self._form = None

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
        self._form = form
        return {**form, "form":form, "unanswered":[],"validation_errors":[],"browser_state":"open"}

    def submit(self, session_id, url, answers, uploads, expected_fingerprint):
        self.calls.append(("submit", expected_fingerprint))
        if self.security_challenge:
            self.security_challenge = False
            return {"confirmed":False,"submitted":True,"kind":"security_challenge_required",
                    "sanitized":"Synthetic CAPTCHA pause","page_state":"form"}
        return {"confirmed":self.confirmation,"submitted":self.submitted,"kind":"confirmation_page" if self.confirmation else "unknown",
                "sanitized":"Synthetic confirmation"}

    def resume_security_challenge(self, session_id, url, answers, uploads):
        self.calls.append(("resume_security_challenge", session_id))
        return {"resolved":True,"kind":"security_challenge_completed","form":self._form}

    def inspect_confirmation(self, session_id, url):
        return {"confirmed":self.confirmation,"kind":"confirmation_page" if self.confirmation else "unknown","sanitized":"Synthetic reconciliation"}

    def close(self, session_id):
        return None

    def review_window(self, session_id, url, answers, uploads, expected_fingerprint):
        self.calls.append(("review_window", expected_fingerprint))


def test_location_lookup_is_bound_to_verified_query():
    from jobpipe.greenhouse_browser import _location_autocomplete_request
    url = "https://api-geocode-earth-proxy.greenhouse.io/v1/autocomplete?api_key=public-key&lang=en&layers=locality&text=Morgantown"
    assert _location_autocomplete_request(url, "GET", "fetch", "Morgantown")
    assert not _location_autocomplete_request(url, "POST", "fetch", "Morgantown")
    assert not _location_autocomplete_request(url, "GET", "fetch", "Other City")
    assert not _location_autocomplete_request(url + "&email=private", "GET", "fetch", "Morgantown")
    assert not _location_autocomplete_request(url.replace("greenhouse.io", "example.com"), "GET", "fetch", "Morgantown")
    assert not _location_autocomplete_request(url, "GET", "fetch", None)


def test_recaptcha_enterprise_allowlist_is_narrow():
    from jobpipe.greenhouse_browser import _recaptcha_enterprise_request
    key = "public-test-key"
    assert _recaptcha_enterprise_request(f"https://www.recaptcha.net/recaptcha/enterprise.js?render={key}", "GET", "script")
    assert _recaptcha_enterprise_request("https://www.gstatic.com/recaptcha/releases/abcdefgh1234/recaptcha__en.js", "GET", "script")
    assert _recaptcha_enterprise_request("https://www.gstatic.com/recaptcha/releases/abcdefgh1234/styles__ltr.css", "GET", "stylesheet")
    assert _recaptcha_enterprise_request("https://www.gstatic.com/recaptcha/releases/abcdefgh1234/recaptcha__en.js", "GET", "other")
    assert _recaptcha_enterprise_request("https://www.gstatic.com/recaptcha/api2/logo_48.png", "GET", "image")
    assert not _recaptcha_enterprise_request("https://www.gstatic.com/recaptcha/api2/anything", "GET", "image")
    assert _recaptcha_enterprise_request("https://www.recaptcha.net/recaptcha/enterprise/webworker.js?hl=en&v=abcdefgh", "GET", "script")
    assert _recaptcha_enterprise_request("https://www.google.com/recaptcha/enterprise/anchor?k=public-test-key", "GET", "document")
    assert _recaptcha_enterprise_request("https://www.recaptcha.net/recaptcha/enterprise/anchor?k=public-test-key", "GET", "document")
    assert _recaptcha_enterprise_request("https://www.google.com/recaptcha/enterprise/reload?k=public-test-key", "POST", "xhr")
    assert not _recaptcha_enterprise_request("https://evil.example/recaptcha/enterprise.js?render=x", "GET", "script")
    assert not _recaptcha_enterprise_request("https://www.recaptcha.net/recaptcha/enterprise.js?render=x&email=private", "GET", "script")
    assert not _recaptcha_enterprise_request("https://www.recaptcha.net/recaptcha/enterprise.js?render=x", "POST", "script")
    assert not _recaptcha_enterprise_request("https://www.google.com/recaptcha/admin", "POST", "xhr")


def test_upload_origin_allows_only_same_job_greenhouse_redirect():
    from urllib.parse import urlsplit
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    target = urlsplit("https://boards.greenhouse.io/figma/jobs/123")
    assert PlaywrightGreenhouseAdapter._upload_origin("https://job-boards.greenhouse.io/figma/jobs/123", target) == "https://job-boards.greenhouse.io"
    assert PlaywrightGreenhouseAdapter._upload_origin("https://job-boards.greenhouse.io/figma/jobs/999", target) == ""
    assert PlaywrightGreenhouseAdapter._upload_origin("https://example.com/figma/jobs/123", target) == ""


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
    monkeypatch.setattr("jobpipe.applicant.profile.state", lambda: {"revision":7,"active":True})
    monkeypatch.setattr(execution, "_profile_values", lambda: (7, {
        "identity.name":{"value":"Synthetic Applicant","verification_status":"verified","review_state":"accepted","revision_id":5,"evidence":"synthetic fact"},
    }))
    monkeypatch.setattr("jobpipe.assessment.context.get_job_eligibility", lambda job_id: {"eligibility":{"status":"eligible","missing_applicant_information":[],"missing_employer_information":[]}})
    monkeypatch.setattr("jobpipe.preparation.readiness.get_application_readiness", lambda job_id: {"submission_readiness":"ready_for_human_review","missing_facts":[],"next_action":"human_review"})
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


def test_uncertain_retry_preserves_original_and_requires_acknowledgment(monkeypatch, execution_job):
    original, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(original)
    execution.issue_submission_grant(original, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    browser.confirmation = False
    assert execution.submit(original)["state"] == "submission_uncertain"
    saved = execution.get_status(original)
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"ready_for_human_review"}, [{"kind":"resume"}]))
    retry = execution.prepare_uncertain_retry(original)
    assert retry["id"] != original
    assert retry["answers"] == saved["answers"]
    assert execution.prepare_uncertain_retry(original)["id"] == retry["id"]
    assert execution.get_status(original) == saved
    execution.inspect_form(retry["id"])
    execution.fill_form(retry["id"])
    review = execution.review(retry["id"])
    phrase = f"SUBMIT Fixture Co {review['fingerprint'][:12]}"
    with pytest.raises(ValueError, match="duplicate risk"):
        execution.issue_submission_grant(retry["id"], review["fingerprint"], phrase)
    execution.issue_submission_grant(retry["id"], review["fingerprint"], phrase, duplicate_acknowledged=True)
    assert execution.submit(retry["id"])["state"] == "submission_uncertain"
    with pytest.raises(ValueError, match="already attempted"):
        execution.submit(retry["id"])
    assert execution.get_status(original) == saved


def test_retry_can_link_both_uncertain_attempts_and_acknowledge_them(monkeypatch, execution_job):
    first, browser = prepare_review(monkeypatch, execution_job)
    review = execution.review(first)
    execution.issue_submission_grant(first, review["fingerprint"], f"SUBMIT Fixture Co {review['fingerprint'][:12]}")
    browser.confirmation = False
    assert execution.submit(first)["state"] == "submission_uncertain"
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"ready_for_human_review"}, [{"kind":"resume"}]))
    second = execution.prepare_uncertain_retry(first)["id"]
    execution.inspect_form(second)
    execution.fill_form(second)
    review = execution.review(second)
    execution.issue_submission_grant(second, review["fingerprint"], f"SUBMIT Fixture Co {review['fingerprint'][:12]}", duplicate_acknowledged=True)
    assert execution.submit(second)["state"] == "submission_uncertain"
    first_saved, second_saved = execution.get_status(first), execution.get_status(second)
    third = execution.prepare_uncertain_retry([second, first])
    assert third["id"] not in {first, second}
    assert third["answers"] == second_saved["answers"]
    with closing(db.connect(mode="ro")) as conn:
        event = conn.execute("SELECT detail_json FROM application_execution_events WHERE session_id=? AND event_type='uncertain_retry_prepared'", (third["id"],)).fetchone()
    assert json.loads(event[0])["original_session_ids"] == sorted([first, second])
    assert execution.get_status(first) == first_saved
    assert execution.get_status(second) == second_saved


def test_security_challenge_resume_requires_fresh_single_use_authorization(monkeypatch, execution_job):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    review = execution.review(session_id)
    execution.issue_submission_grant(session_id, review["fingerprint"], f"SUBMIT Fixture Co {review['fingerprint'][:12]}")
    browser.security_challenge = True
    paused = execution.submit(session_id)
    assert paused["state"] == "needs_human_intervention"
    assert paused["confirmation"]["kind"] == "security_challenge_required"
    assert paused["intervention"][0]["kind"] == "security_challenge"
    assert len([call for call in browser.calls if call[0] == "submit"]) == 1

    resumed = execution.resume_security_challenge(session_id)
    assert resumed["state"] == "awaiting_review"
    fresh_review = execution.review(session_id)
    with pytest.raises(ValueError, match="human-approved review"):
        execution.submit(session_id)
    assert len([call for call in browser.calls if call[0] == "submit"]) == 1
    execution.issue_submission_grant(session_id, fresh_review["fingerprint"],
                                     f"SUBMIT Fixture Co {fresh_review['fingerprint'][:12]}")
    result = execution.submit(session_id)
    assert result["state"] == "confirmed_submitted"
    assert len([call for call in browser.calls if call[0] == "submit"]) == 2


@pytest.mark.parametrize("decision,outcome,expected", [("accept", "submission_uncertain", b"uncertain"), ("accept", "confirmed_submitted", b"Confirmed"), ("accept", "failed", b"failed"), ("reject", "awaiting_review", b"Rejected")])
def test_retry_approval_screen_requires_token_and_origin(monkeypatch, execution_job, decision, outcome, expected, capsys):
    import threading
    from playwright.sync_api import sync_playwright
    from jobpipe.application import retry_approval
    original, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(original)
    execution.issue_submission_grant(original, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    browser.confirmation = False
    execution.submit(original)
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"ready_for_human_review"}, [{"kind":"resume"}]))
    retry = execution.prepare_uncertain_retry(original)["id"]
    execution.inspect_form(retry)
    execution.fill_form(retry)
    if outcome == "confirmed_submitted":
        browser.confirmation = True
    if outcome == "failed":
        monkeypatch.setattr(browser, "submit", lambda *args: {"confirmed":False, "submitted":True, "kind":"validation_rejected"})
    ready = threading.Event()
    port = []
    real_server = retry_approval.HTTPServer
    class Server(real_server):
        def __init__(self, *args):
            super().__init__(*args)
            port.append(self.server_port)
            ready.set()
    monkeypatch.setattr(retry_approval, "HTTPServer", Server)
    monkeypatch.setattr(retry_approval.secrets, "token_urlsafe", lambda n: "test-token")
    thread = threading.Thread(target=retry_approval.serve_retry_approval, args=(retry,), kwargs={"result_ttl": 0.3}, daemon=True)
    thread.start()
    assert ready.wait(5)
    origin = f"http://127.0.0.1:{port[0]}"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(origin + "/test-token")
        assert page.evaluate("location.origin") == origin
        action = page.locator("form").get_attribute("action")
        assert action == origin + "/test-token"
        page.get_by_role("button", name=decision.title()).click()
        assert expected.decode() in page.locator("body").inner_text()
        browser.close()
    observed = capsys.readouterr().out
    assert f"Origin={origin}" in observed
    assert f"Host=http://127.0.0.1:{port[0]}" in observed
    assert f"Referer-origin={origin}" in observed
    thread.join(10)
    assert not thread.is_alive()
    state = execution.get_status(retry)["state"]
    assert state == outcome


def test_retry_approval_expiration_can_be_renewed_without_submission(monkeypatch, execution_job):
    import threading
    import time
    import urllib.error
    import urllib.request
    from jobpipe.application import retry_approval
    original, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(original)
    execution.issue_submission_grant(original, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    browser.confirmation = False
    execution.submit(original)
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"ready_for_human_review"}, [{"kind":"resume"}]))
    retry = execution.prepare_uncertain_retry(original)["id"]
    execution.inspect_form(retry)
    execution.fill_form(retry)
    ready = threading.Event()
    port = []
    server_class = retry_approval.HTTPServer
    class Server(server_class):
        def __init__(self, *args):
            super().__init__(*args)
            port.append(self.server_port)
            ready.set()
    monkeypatch.setattr(retry_approval, "HTTPServer", Server)
    tokens = iter(["expired-token", "renewed-token"])
    monkeypatch.setattr(retry_approval.secrets, "token_urlsafe", lambda n: next(tokens))
    thread = threading.Thread(target=retry_approval.serve_retry_approval, args=(retry,), kwargs={"token_ttl": 0.2, "result_ttl": 0}, daemon=True)
    thread.start()
    assert ready.wait(5)
    origin = f"http://127.0.0.1:{port[0]}"
    time.sleep(0.3)
    with urllib.request.urlopen(origin + "/expired-token") as response:
        assert b"Approval link expired" in response.read()
    headers = {"Origin":origin, "Content-Type":"application/x-www-form-urlencoded; charset=UTF-8"}
    with pytest.raises(urllib.error.HTTPError) as expired:
        urllib.request.urlopen(urllib.request.Request(origin + "/expired-token", data=b"decision=accept", headers=headers))
    assert expired.value.code == 410
    assert execution.get_status(retry)["state"] == "awaiting_review"
    with urllib.request.urlopen(urllib.request.Request(origin + "/expired-token", data=b"decision=renew", headers=headers)) as response:
        assert b"duplicate" in response.read()
    with pytest.raises(urllib.error.HTTPError) as stale:
        urllib.request.urlopen(origin + "/expired-token")
    assert stale.value.code == 404
    with urllib.request.urlopen(urllib.request.Request(origin + "/renewed-token", data=b"decision=reject", headers=headers)) as response:
        assert b"Rejected" in response.read()
    thread.join(5)
    assert not thread.is_alive()


def test_retry_approval_keeps_security_challenge_open_and_requires_second_accept(monkeypatch, execution_job):
    import threading
    from playwright.sync_api import sync_playwright
    from jobpipe.application import retry_approval

    original, browser = prepare_review(monkeypatch, execution_job)
    review = execution.review(original)
    execution.issue_submission_grant(original, review["fingerprint"], f"SUBMIT Fixture Co {review['fingerprint'][:12]}")
    browser.confirmation = False
    execution.submit(original)
    monkeypatch.setattr(execution, "_package_state", lambda job: ("synthetic-package-fingerprint", {
        "eligibility_status":"eligible", "submission_readiness":"ready_for_human_review"}, [{"kind":"resume"}]))
    retry = execution.prepare_uncertain_retry(original)["id"]
    execution.inspect_form(retry)
    execution.fill_form(retry)
    browser.confirmation = True
    browser.security_challenge = True
    calls_before = len([call for call in browser.calls if call[0] == "submit"])

    ready = threading.Event()
    ports = []
    real_server = retry_approval.HTTPServer
    class Server(real_server):
        def __init__(self, *args):
            super().__init__(*args)
            ports.append(self.server_port)
            ready.set()
    monkeypatch.setattr(retry_approval, "HTTPServer", Server)
    tokens = iter(["first-review", "security-stage", "second-review"])
    monkeypatch.setattr(retry_approval.secrets, "token_urlsafe", lambda _n: next(tokens))
    thread = threading.Thread(target=retry_approval.serve_retry_approval, args=(retry,), kwargs={"result_ttl":0.3}, daemon=True)
    thread.start()
    assert ready.wait(5)
    origin = f"http://127.0.0.1:{ports[0]}"
    with sync_playwright() as playwright:
        browser_context = playwright.chromium.launch(headless=True)
        page = browser_context.new_page()
        page.goto(origin + "/first-review")
        page.get_by_role("button", name="Accept").click()
        assert "Complete the Greenhouse security check" in page.locator("body").inner_text()
        assert "open Greenhouse browser window" in page.locator("body").inner_text()
        assert len([call for call in browser.calls if call[0] == "submit"]) == calls_before + 1

        page.get_by_role("button", name="Continue after verification").click()
        assert "could create a duplicate application" in page.locator("body").inner_text()
        assert page.get_by_role("button", name="Accept").count() == 1
        assert len([call for call in browser.calls if call[0] == "submit"]) == calls_before + 1

        page.get_by_role("button", name="Accept").click()
        assert "Confirmed" in page.locator("body").inner_text()
        assert len([call for call in browser.calls if call[0] == "submit"]) == calls_before + 2
        browser_context.close()
    thread.join(5)
    assert not thread.is_alive()
    assert execution.get_status(retry)["state"] == "confirmed_submitted"


def test_migration_and_session_persist_across_database_reopen(execution_job):
    session = execution.create_session(execution_job)
    with closing(db.connect(mode="ro")) as conn:
        assert conn.execute("SELECT 1 FROM application_execution_sessions WHERE id=?", (session["id"],)).fetchone()
        assert conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=?", (session["id"],)).fetchone()
    assert execution.get_status(session["id"])["state"] == "created"


@pytest.mark.parametrize("form_id", ["application_form", "application-form"])
def test_real_playwright_adapter_on_local_synthetic_greenhouse_form(initialized_workspace, tmp_path, form_id):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    html = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    fixture_html = html.read_text(encoding="utf-8").replace('id="application_form"', f'id="{form_id}"')
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=fixture_html)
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


def test_review_and_submit_reconstruct_dynamic_form_without_relaxing_fingerprint(initialized_workspace, tmp_path, monkeypatch):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter

    fixture = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    html = fixture.read_text(encoding="utf-8").replace(
        '<button type="submit">',
        '<label for="cover_letter">Cover letter</label>'
        '<input id="cover_letter" type="file" accept=".docx" '
        'onchange="this.setAttribute(\'accept\', \'\')">'
        '<button type="submit">',
    )
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    url = "https://boards.greenhouse.io/fixture/jobs/42"
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"synthetic resume")
    uploads = [{"kind": "resume", "path": str(resume), "sha256": hashlib.sha256(resume.read_bytes()).hexdigest()}]
    answers = {"full_name": "Synthetic Applicant", "email": "synthetic@example.test",
               "employer_question": "Synthetic answer", "consent": True}
    monkeypatch.setattr("builtins.input", lambda _: "")
    try:
        filled = adapter.fill(session_id, url, answers, uploads)
        fingerprint = adapter._form_fingerprint(filled["form"])
        adapter.review_window(session_id, url, answers, uploads, fingerprint)

        # A genuine change remains visible after the same events and blocks both paths.
        adapter._fixture_html = html.replace("Describe your experience with a synthetic test system", "Changed employer question")
        with pytest.raises(ValueError, match="Live browser form changed"):
            adapter.review_window(session_id, url, answers, uploads, fingerprint)
        result = adapter.submit(session_id, url, answers, uploads, fingerprint)
        assert result["kind"] == "changed_form"
        assert result["submitted"] is False

        adapter._fixture_html = html
        assert adapter.submit(session_id, url, answers, uploads, fingerprint)["confirmed"] is True
    finally:
        adapter.close(session_id)


def test_real_playwright_adapter_rejects_multiple_supported_forms(initialized_workspace):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    fixture = Path(__file__).parent / "fixtures/greenhouse_application_form.html"
    html = fixture.read_text(encoding="utf-8").replace('</body>', '<form id="application-form"></form></body>')
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    try:
        result = adapter.inspect(session_id, "https://boards.greenhouse.io/fixture/jobs/42")
        assert result["supported"] is False
        assert result["diagnostic"] == "Expected exactly one Greenhouse application form."
    finally:
        adapter.close(session_id)


def test_greenhouse_static_assets_are_bounded():
    from jobpipe.greenhouse_browser import _greenhouse_static_request
    assert _greenhouse_static_request("https://job-boards.cdn.greenhouse.io/assets/main.js", "GET", "script")
    assert _greenhouse_static_request("https://job-boards.cdn.greenhouse.io/locales/en/job_post.hash.json", "GET", "fetch")
    assert not _greenhouse_static_request("https://job-boards.cdn.greenhouse.io/locales/en/job_post.hash.json?email=secret", "GET", "fetch")
    assert not _greenhouse_static_request("https://job-boards.cdn.greenhouse.io/assets/main.js", "POST", "script")
    assert not _greenhouse_static_request("https://job-boards.cdn.greenhouse.io/assets/../capture.js", "GET", "script")
    assert not _greenhouse_static_request("https://job-boards.cdn.greenhouse.io/assets/main.js", "GET", "fetch")
    assert not _greenhouse_static_request("https://other.example/assets/main.js", "GET", "script")


def test_greenhouse_signed_upload_rule_is_narrow_and_document_bound():
    from jobpipe.greenhouse_browser import _authorized_upload_request, _UPLOAD_FIELDS, GREENHOUSE_UPLOAD_URL
    document = b"synthetic resume bytes"
    digest = hashlib.sha256(document).hexdigest()
    body = b""
    for name in sorted(_UPLOAD_FIELDS - {"file"}):
        body += f'--boundary\r\nContent-Disposition: form-data; name="{name}"\r\n\r\nvalue\r\n'.encode()
    body += b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="resume.docx"\r\n\r\n' + document + b'\r\n--boundary--\r\n'
    headers = {"content-type": "multipart/form-data; boundary=boundary", "origin": "https://job-boards.greenhouse.io"}
    args = (GREENHOUSE_UPLOAD_URL, "POST", "xhr", headers, body, "resume.docx", digest, "https://job-boards.greenhouse.io")
    assert _authorized_upload_request(*args)
    assert not _authorized_upload_request(*args[:5], "other.docx", *args[6:])
    assert not _authorized_upload_request(*args[:6], "0" * 64, *args[7:])
    assert not _authorized_upload_request("https://example.test/", *args[1:])
    assert not _authorized_upload_request(args[0], "GET", *args[2:])
    assert not _authorized_upload_request(*args[:3], {**headers, "origin": "https://example.test"}, *args[4:])


def test_greenhouse_upload_progress_blocks_review_until_filename_is_visible(initialized_workspace):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    base = '''<html><body><form id="application-form"><div role="group" aria-labelledby="upload-label-resume" aria-required="true">
      <div id="upload-label-resume">Resume/CV*</div>UPLOAD_STATE</div><button type="submit">Submit application</button></form></body></html>'''
    for markup, expected in [('<div role="progressbar">Uploading</div>', False), ('<div>resume.docx</div>', True)]:
        adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=base.replace("UPLOAD_STATE", markup))
        sid = str(uuid.uuid4())
        try:
            form = adapter.inspect(sid, "https://boards.greenhouse.io/fixture/jobs/42")
            field = next(f for f in form["fields"] if f["id"] == "resume")
            assert field["required"] is True
            assert bool(field["current_value"]) is expected
            assert bool(form["unanswered"]) is not expected
        finally:
            adapter.close(sid)


def test_greenhouse_upload_must_be_visible_after_attachment():
    from jobpipe.application_browser import HumanIntervention
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    before = {"fields": [{"id": "resume", "label": "Resume/CV*", "type": "file", "required": True}]}
    upload = [{"kind": "resume", "path": "/tmp/resume.docx", "sha256": "synthetic"}]
    with pytest.raises(HumanIntervention):
        PlaywrightGreenhouseAdapter._verify_uploaded_documents(before, {"fields": []}, upload)
    with pytest.raises(HumanIntervention):
        PlaywrightGreenhouseAdapter._verify_uploaded_documents(before, {"fields": [{"id": "resume", "current_value": []}]}, upload)
    PlaywrightGreenhouseAdapter._verify_uploaded_documents(before, {"fields": [{"id": "resume", "current_value": ["resume.docx"]}]}, upload)


def test_greenhouse_react_controls_are_inspected_and_filled(initialized_workspace, tmp_path):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    html = '''<html><body><form id="application-form">
      <label for="first_name">First Name*</label><input id="first_name" aria-required="true">
      <div role="group" aria-labelledby="upload-label-resume" aria-required="true">
        <span id="upload-label-resume">Resume/CV*</span><label for="resume">Attach</label><input id="resume" type="file">
      </div>
      <label for="question">Previous employment?*</label>
      <div class="select-shell"><span class="select__single-value"></span>
        <input id="question" role="combobox" aria-required="true"><input required tabindex="-1" aria-hidden="true">
        <div id="choices"></div>
      </div><div class="iti__dropdown-content" style="display:none"><input id="iti-0__search-input" class="iti__search-input" type="search" role="combobox" aria-label="Search"></div>
      <button type="submit">Submit application</button></form>
      <script>
      const q = document.getElementById('question'), choices = document.getElementById('choices');
      q.addEventListener('click', () => { choices.innerHTML = '<div role="option">Yes</div><div role="option">No</div>'; });
      q.addEventListener('keydown', (e) => { if (e.key === 'Escape') choices.innerHTML = ''; });
      choices.addEventListener('click', e => { if (e.target.getAttribute('role') === 'option') {
        document.querySelector('.select__single-value').innerText = e.target.innerText;
        document.querySelector('input[aria-hidden="true"]').value = e.target.innerText; choices.innerHTML = ''; } });
      document.querySelector('form').addEventListener('submit', e => { e.preventDefault(); document.body.innerText = 'Thank you for applying'; });
      </script></body></html>'''
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4\nsynthetic resume\n")
    uploads = [{"kind": "resume", "path": str(resume), "sha256": hashlib.sha256(resume.read_bytes()).hexdigest()}]
    url = "https://boards.greenhouse.io/fixture/jobs/42"
    try:
        form = adapter.inspect(session_id, url)
        assert form["supported"] is True
        fields = {f["id"]: f for f in form["fields"]}
        assert fields["resume"]["required"] and "Resume/CV" in fields["resume"]["label"]
        assert fields["question"]["type"] == "combobox"
        assert "iti-0__search-input" not in fields
        assert [o["label"] for o in fields["question"]["options"]] == ["Yes", "No"]
        assert not any(f["id"].startswith("field-") for f in form["fields"])
        answers = {"first_name": "Synthetic", "question": "No"}
        from jobpipe.application_browser import HumanIntervention
        with pytest.raises(HumanIntervention):
            adapter.fill(session_id, url, answers, [])
        filled = adapter.fill(session_id, url, answers, uploads)
        assert not filled["unanswered"]
        assert next(f for f in filled["fields"] if f["id"] == "resume")["current_value"] == ["resume.pdf"]
        confirmation = adapter.submit(session_id, url, answers, uploads, adapter._form_fingerprint(filled["form"]))
        assert confirmation["confirmed"] is True, confirmation
    finally:
        adapter.close(session_id)


def test_greenhouse_combobox_waits_for_delayed_hydration(initialized_workspace):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    html = '''<html><body><form id="application-form"><label for="choice">Choice</label>
      <div class="select-shell"><input id="choice" role="combobox"><div id="options"></div></div>
      <button type="submit">Submit application</button></form><script>
      setTimeout(() => { document.getElementById('choice').addEventListener('click', () => {
        document.getElementById('options').innerHTML = '<div role="option">Yes</div>'; }); }, 1000);
      </script></body></html>'''
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    try:
        result = adapter.inspect(session_id, "https://boards.greenhouse.io/fixture/jobs/42")
        assert result["supported"] is True
        assert result["fields"][0]["options"] == [{"label": "Yes", "value": "Yes"}]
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


def test_partial_fill_retains_verified_provenance_after_human_answers(execution_job, monkeypatch):
    use_browser(monkeypatch)
    session_id = execution.create_session(execution_job)["id"]
    execution.inspect_form(session_id)
    assert execution.fill_form(session_id, allow_partial=True)["state"] == "needs_information"
    execution.answer_questions(session_id, {"email": "synthetic@example.test", "attestation": True})
    assert execution.fill_form(session_id)["state"] == "awaiting_review"
    fields = {f["field_id"]: f for f in execution.review(session_id)["snapshot"]["completed_fields"]}
    assert fields["full_name"]["provenance"][0]["fact_key"] == "identity.name"
    assert fields["attestation"]["provenance"][0]["source"] == "explicit_session_answer"


def test_split_name_mapping_requires_unambiguous_verified_name():
    fact = {"identity.name": {"value": "Synthetic Applicant", "verification_status": "verified", "review_state": "accepted", "revision_id": 7}}
    first = execution._mapping({"label": "First Name*", "type": "text"}, fact)
    last = execution._mapping({"label": "Last Name*", "type": "text"}, fact)
    assert first[0] == "Synthetic" and last[0] == "Applicant"
    assert first[1][0]["fact_key"] == "identity.name"
    fact["identity.name"]["value"] = "Synthetic Middle Applicant"
    assert execution._mapping({"label": "First Name*", "type": "text"}, fact) is None


def test_verified_residence_maps_only_exact_supported_combobox_choices():
    fact = {"residence.country": {"value": "US", "verification_status": "verified", "review_state": "accepted", "revision_id": 8}}
    country = {"label": "What is your current country of residence?*", "type": "combobox", "options": [{"label": "United States of America", "value": "United States of America"}]}
    resident = {"label": "Do you reside in the United States or Canada?*", "type": "combobox", "options": [{"label": "Yes", "value": "Yes"}, {"label": "No", "value": "No"}]}
    assert execution._mapping(country, fact)[0] == "United States of America"
    assert execution._mapping(resident, fact)[0] == "Yes"
    country["options"] = []
    assert execution._mapping(country, fact) is None
    fact["residence.country"]["verification_status"] = "inferred"
    assert execution._mapping(resident, fact) is None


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


@pytest.mark.parametrize("kind,confirmed,expected_state", [
    ("confirmation_page", True, "confirmed_submitted"),
    ("validation_rejected", False, "failed"),
    ("unknown", False, "submission_uncertain"),
])
def test_submission_outcomes_persist_only_bounded_evidence(execution_job, monkeypatch, kind, confirmed, expected_state):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    review = execution.review(session_id)
    execution.issue_submission_grant(session_id, review["fingerprint"], f"SUBMIT Fixture Co {review['fingerprint'][:12]}")
    secret = "sensitive-secret-123"
    evidence = {"kind": kind, "confirmed": confirmed, "submitted": True,
                "sanitized": secret, "page_state": "form", "validation_error_count": 1,
                "requests": [{"method": "POST", "host_kind": "greenhouse", "status": 200,
                              "redirect_from": None, "url": "https://example.test/?token=" + secret,
                              "headers": {"Cookie": secret}, "body": secret},
                             {"method": "GET", "host_kind": "greenhouse", "status": 302, "redirect_from": 0}],
                "browser_state": {"email": secret}, "validation_errors": [secret]}
    monkeypatch.setattr(browser, "submit", lambda *args: evidence)
    result = execution.submit(session_id)
    assert result["state"] == expected_state
    assert secret not in json.dumps(result["confirmation"])
    assert result["confirmation"]["requests"] == [
        {"method": "POST", "host_kind": "greenhouse", "status": 200, "redirect_from": None},
        {"method": "GET", "host_kind": "greenhouse", "status": 302, "redirect_from": 0}]
    assert result["confirmation"]["validation_error_count"] == 1
    assert not result["submission_authorized"]
    assert (db.get_application(execution_job)["status"] == "applied") is confirmed
    with pytest.raises(ValueError):
        execution.submit(session_id)


def test_confirmation_evidence_caps_untrusted_input():
    safe = execution._safe_confirmation_evidence({"kind": "unknown", "page_state": "private", "validation_error_count": 10000,
        "requests": [{"method": "POST", "host_kind": "greenhouse", "status": 200, "redirect_from": None}] * 100})
    assert len(safe["requests"]) == 32
    assert safe["validation_error_count"] == 100
    assert "page_state" not in safe
    reference = "secret-bearer-token"
    confirmation = execution._safe_confirmation_evidence({"kind": "submission_reference", "reference": reference})
    assert reference not in json.dumps(confirmation)
    assert confirmation["reference_sha256"] == hashlib.sha256(reference.encode()).hexdigest()


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "uncertain", "neutral_alert", "contradictory"])
def test_playwright_submission_observes_response_and_validation(initialized_workspace, outcome):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    if outcome == "rejected":
        action = "document.querySelector('#error').textContent='Please correct the form';"
    elif outcome == "neutral_alert":
        action = "document.querySelector('#error').textContent='Your request is being processed';"
    elif outcome == "contradictory":
        action = "fetch(location.href,{method:'POST',body:'private-body'}).then(()=>{document.querySelector('#error').textContent='Please correct the form';});"
    else:
        message = "Thank you for applying" if outcome == "accepted" else "Processing request"
        action = "fetch(location.href,{method:'POST',body:'private-body'}).then(()=>{document.body.textContent=" + json.dumps(message) + ";});"
    html = """<!doctype html><body><form id="application_form">
      <label for="full_name">Full name</label><input id="full_name" required>
      <span id="error" role="alert"></span><button type="submit">Submit Application</button>
      </form><script>document.querySelector('form').onsubmit = event => {event.preventDefault(); ACTION};</script></body>""".replace("ACTION", action)
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html)
    session_id = str(uuid.uuid4())
    url = "https://boards.greenhouse.io/fixture/jobs/42"
    try:
        answers = {"full_name": "Private Applicant"}
        filled = adapter.fill(session_id, url, answers, [])
        result = adapter.submit(session_id, url, answers, [], adapter._form_fingerprint(filled["form"]))
        assert result["kind"] == {"accepted": "confirmation_page", "rejected": "validation_rejected", "uncertain": "unknown", "neutral_alert": "unknown", "contradictory": "unknown"}[outcome]
        if outcome == "rejected":
            assert result["validation_error_count"] == 1
        elif outcome == "neutral_alert":
            assert result["validation_error_count"] == 0
        else:
            assert any(x["method"] == "POST" and x["status"] == 200 for x in result["requests"])
            assert "Private Applicant" not in json.dumps(result)
            assert "private-body" not in json.dumps(result)
    finally:
        adapter.close(session_id)


def test_submission_network_recorder_captures_redacted_redirect_chain():
    from types import SimpleNamespace
    from jobpipe.greenhouse_browser import _SubmissionNetworkEvidence

    class Request:
        def __init__(self, method, url, parent=None, resource_type="fetch", content_type="application/json"):
            self.method, self.url, self.redirected_from = method, url, parent
            self.resource_type = resource_type
            self.headers = {"Authorization": "secret-token", "content-type": content_type}
            self.post_data = "private-body"

    network = _SubmissionNetworkEvidence("https://boards.greenhouse.io/job")
    first = Request("POST", "https://boards.greenhouse.io/job?token=secret-token")
    second = Request("GET", "https://boards.greenhouse.io/result?token=secret-token", first)
    network.observe_request(first)
    network.observe_response(SimpleNamespace(request=first, status=302))
    network.observe_request(second)
    network.observe_response(SimpleNamespace(request=second, status=200))
    assert [(item["method"], item["status"], item["role"], item["redirect_from"]) for item in network.requests] == [
        ("POST", 302, "submission_candidate", None), ("GET", 200, "redirect", 0)]
    assert network.requests[0]["route_id"] == "/job"
    assert network.requests[0]["redirected"] is False
    assert network.requests[1]["redirected"] is True
    assert "secret-token" not in json.dumps(network.requests)
    assert "private-body" not in json.dumps(network.requests)


def test_submission_428_has_actionable_sanitized_diagnostics():
    from types import SimpleNamespace
    from jobpipe.greenhouse_browser import _SubmissionNetworkEvidence

    class Request:
        method = "POST"
        url = "https://boards.greenhouse.io/internal_job_board/applications/5691911004?token=private"
        redirected_from = None
        resource_type = "fetch"
        headers = {"content-type": "application/json", "x-csrf-token": "csrf-secret"}
        post_data_json = {"authenticity_token": "csrf-secret", "fingerprint": "fingerprint-secret",
                          "g-recaptcha-response": "captcha-secret", "email": "applicant@example.com"}

    class Response:
        request = Request()
        status = 428
        headers = {"content-type": "application/problem+json; charset=utf-8", "set-cookie": "cookie-secret"}

        @staticmethod
        def text():
            return json.dumps({"code": "PRECONDITION_REQUIRED", "message": "Missing CSRF token for applicant@example.com", "token": "response-secret"})

    network = _SubmissionNetworkEvidence("https://boards.greenhouse.io/figma/jobs/5691911004")
    network.observe_request(Response.request)
    network.observe_response(Response())
    evidence = {"kind": "unknown", "requests": network.requests, "required_field_state": [
        {"field_id": "email", "value_present": True}, {"field_id": "question_42", "value_present": False}],
        "unanswered_count": 1, "review_fingerprint_matched": True}
    persisted = execution._safe_confirmation_evidence(evidence)
    request = persisted["requests"][0]
    assert request["role"] == "submission_candidate"
    assert request["status"] == 428
    assert request["route_id"] == "/internal_job_board/applications/{id}"
    assert request["content_type"] == "application/json"
    assert request["error_code"] == "PRECONDITION_REQUIRED"
    assert request["reason_class"] == "csrf"
    assert request["csrf_present"] is True
    assert request["fingerprint_present"] is True
    assert request["recaptcha_present"] is True
    assert persisted["required_field_state"] == evidence["required_field_state"]
    serialized = json.dumps(persisted)
    for secret in ("csrf-secret", "fingerprint-secret", "captcha-secret", "applicant@example.com", "cookie-secret", "response-secret"):
        assert secret not in serialized
    assert persisted["kind"] == "unknown"  # 428 diagnostics alone do not determine submission outcome.


def test_playwright_captcha_failure_keeps_same_page_for_human_recovery(initialized_workspace):
    pytest.importorskip("playwright")
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    url = "https://boards.greenhouse.io/fixture/jobs/42"
    html = '''<!doctype html><body><form id="application-form">
      <label for="full_name">Full name*</label><input id="full_name" required>
      <button type="submit">Submit application</button></form>
      <script>document.querySelector('form').addEventListener('submit', e => {
        e.preventDefault(); fetch(location.href, {method:'POST', headers:{'content-type':'application/json'},
          body:JSON.stringify({csrf_token:'csrf-secret', fingerprint:'fingerprint-secret',
            'g-recaptcha-response':'captcha-secret', email:'private@example.com'})})
          .then(() => { const box=document.createElement('section'); box.className='security-challenge';
            box.innerHTML='<p>Enter the security code</p>'+Array.from({length:8},(_,i)=>`<input required id="security-input-${i}">`).join('');
            document.querySelector('form').append(box); }); });</script></body>'''
    adapter = PlaywrightGreenhouseAdapter(headless=True, fixture_html=html, fixture_responses={url: {
        "status":428,"content_type":"application/problem+json",
        "body":json.dumps({"code":"CAPTCHA-FAILED","message":"Security verification failed"})}})
    sid = str(uuid.uuid4())
    try:
        filled = adapter.fill(sid, url, {"full_name":"Private Applicant"}, [])
        result = adapter.submit(sid, url, {"full_name":"Private Applicant"}, [], adapter._form_fingerprint(filled["form"]))
        assert result["kind"] == "security_challenge_required"
        candidate = next(r for r in result["requests"] if r.get("role") == "submission_candidate")
        assert candidate["status"] == 428 and candidate["error_code"] == "CAPTCHA-FAILED"
        assert candidate["csrf_present"] and candidate["fingerprint_present"] and candidate["recaptcha_present"]
        assert "csrf-secret" not in json.dumps(result) and "private@example.com" not in json.dumps(result)
        retained_page = adapter._contexts[sid][3]
        assert retained_page.locator("#security-input-0").count() == 1
        pending = adapter.resume_security_challenge(sid, url, {"full_name":"Private Applicant"}, [])
        assert pending["resolved"] is False
        assert adapter._contexts[sid][3] is retained_page

        challenge_inputs = retained_page.locator('input[id^="security-input-"]')
        assert challenge_inputs.count() == 8
        for index in range(challenge_inputs.count()):
            challenge_inputs.nth(index).fill("human-entered-test-code")
        resumed = adapter.resume_security_challenge(sid, url, {"full_name":"Private Applicant"}, [])
        assert resumed["resolved"] is True
        assert adapter._contexts[sid][3] is retained_page
        assert retained_page.locator("#full_name").input_value() == "Private Applicant"
        assert "human-entered-test-code" not in json.dumps(resumed)

        # A browser click or fetch during the pause cannot send another application POST.
        blocked = retained_page.evaluate("""async () => { try {
          await fetch(location.href, {method:'POST',headers:{'content-type':'application/json'},body:'{}'});
          return false;
        } catch (_) { return true; } }""")
        assert blocked is True
        assert any(x.get("decision") == "blocked_without_fresh_authorization" for x in adapter.request_observations(sid))
    finally:
        adapter.close(sid)


def test_required_field_diagnostics_record_presence_only():
    from jobpipe.greenhouse_browser import _required_field_presence

    summary = _required_field_presence({"fields": [
        {"id": "name", "required": True, "type": "text", "current_value": "Private Applicant"},
        {"id": "resume", "required": True, "type": "file", "current_value": []},
        {"id": "agree", "required": True, "type": "checkbox", "current_value": False},
        {"id": "optional", "required": False, "type": "text", "current_value": "private"},
    ]})
    assert summary == [{"field_id": "name", "value_present": True},
                       {"field_id": "resume", "value_present": False},
                       {"field_id": "agree", "value_present": False}]


def test_security_code_is_excluded_from_review_snapshot_and_fingerprint():
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter
    first = {"fields": [{"id":"security-input-0", "required":True, "type":"text", "current_value":"13572468"}]}
    second = {"fields": [{"id":"security-input-0", "required":True, "type":"text", "current_value":"24681357"}]}
    sanitized = PlaywrightGreenhouseAdapter._review_form(first)
    assert sanitized["fields"] == [{"id":"security-input-0", "required":True, "type":"text", "current_value_present":True}]
    assert "13572468" not in json.dumps(sanitized)
    assert PlaywrightGreenhouseAdapter._form_fingerprint(first) == PlaywrightGreenhouseAdapter._form_fingerprint(second)


def test_background_428_is_not_identified_as_form_submission():
    from types import SimpleNamespace
    from jobpipe.greenhouse_browser import _SubmissionNetworkEvidence, _validation_rejected
    network = _SubmissionNetworkEvidence("https://boards.greenhouse.io/fixture/jobs/42")
    background = SimpleNamespace(method="POST", url="https://boards.greenhouse.io/metrics", redirected_from=None)
    submission = SimpleNamespace(method="POST", url="https://boards.greenhouse.io/internal_job_board/applications/42", redirected_from=None)
    # Requests are identity keyed, as are Playwright request objects.
    class Request:
        def __init__(self, request):
            self.method, self.url, self.redirected_from = request.method, request.url, None
            self.resource_type = "fetch"
            self.headers = {"content-type":"application/json" if "applications/" in self.url else "text/plain"}
    background, submission = Request(background), Request(submission)
    for request, status in ((background, 428), (submission, 200)):
        network.observe_request(request)
        network.observe_response(SimpleNamespace(request=request, status=status))
    assert [(item["role"], item["category"], item["status"]) for item in network.requests] == [
        ("background", "greenhouse_other", 428), ("submission_candidate", "greenhouse_submission_candidate", 200)]
    assert network.requests[0]["error_class"] == "client_error"
    assert not _validation_rejected(network.requests, 1, "form")
    persisted = execution._safe_confirmation_evidence({"kind": "unknown", "requests": network.requests})
    assert persisted["requests"] == network.requests


def test_javascript_submission_route_is_attributed_without_json_content_type():
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from jobpipe.greenhouse_browser import PlaywrightGreenhouseAdapter, _SubmissionNetworkEvidence

    action = "https://boards.greenhouse.io/figma/jobs/5691911004"
    class Request:
        method = "POST"
        redirected_from = None
        resource_type = "fetch"
        headers = {"content-type": "text/plain;charset=UTF-8"}
        post_data = "sensitive-answer"

        def __init__(self, path):
            self.url = "https://boards.greenhouse.io" + path

    api_post = Request("/internal_job_board/applications/5691911004")
    unrelated = Request("/internal_job_board/analytics")
    network = _SubmissionNetworkEvidence(action)
    network.observe_request(api_post)
    network.observe_response(SimpleNamespace(request=api_post, status=428, headers={"content-type":"application/problem+json"}))
    network.observe_request(unrelated)
    network.observe_response(SimpleNamespace(request=unrelated, status=428, headers={"content-type":"application/problem+json"}))

    assert network.requests[0]["role"] == "submission_candidate"
    assert network.requests[0]["status"] == 428
    assert network.requests[1]["role"] == "background"
    target = urlsplit(action)
    assert PlaywrightGreenhouseAdapter._is_application_submission_request(api_post, target)
    assert not PlaywrightGreenhouseAdapter._is_application_submission_request(unrelated, target)
    assert "sensitive-answer" not in json.dumps(network.requests)


def test_form_change_before_click_invalidates_review_without_uncertain_submission(execution_job, monkeypatch):
    session_id, browser = prepare_review(monkeypatch, execution_job)
    snapshot = execution.review(session_id)
    execution.issue_submission_grant(session_id, snapshot["fingerprint"], f"SUBMIT Fixture Co {snapshot['fingerprint'][:12]}")
    browser.submitted = False
    browser.confirmation = False
    result = execution.submit(session_id)
    assert result["state"] == "awaiting_review"
    assert result["review_fingerprint"] is None


def test_successful_refill_clears_previous_browser_intervention(execution_job, monkeypatch):
    sid, _browser = prepare_review(monkeypatch, execution_job)
    with closing(db.connect(mode="rw")) as conn, conn:
        conn.execute("UPDATE application_execution_sessions SET intervention_json=? WHERE id=?",
                     (json.dumps([{"kind": "document_upload", "message": "Previous upload failed"}]), sid))
    result = execution.fill_form(sid)
    assert result["state"] == "awaiting_review"
    assert result["intervention"] == []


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
import jobpipe.application.execution as ae
import jobpipe.applicant.profile as applicant_profile
import jobpipe.assessment.context as context
import jobpipe.preparation.readiness as readiness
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
context.get_job_eligibility=lambda job_id:{"eligibility":{"status":"eligible","missing_applicant_information":[],"missing_employer_information":[]}}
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
import jobpipe.application.execution as ae
import jobpipe.applicant.profile as applicant_profile
import jobpipe.assessment.context as context
import jobpipe.preparation.readiness as readiness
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
context.get_job_eligibility = lambda job_id: {{"eligibility":{{"status":"eligible","missing_applicant_information":[],"missing_employer_information":[]}}}}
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

