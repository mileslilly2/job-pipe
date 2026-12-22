import base64
from copy import deepcopy
import hashlib

from jobpipe import db
from jobpipe.discovery_index import add_observation, search
from jobpipe.inbox.service import purge, sync
from jobpipe.inbox_extract import extract

ACCOUNT = hashlib.sha256(b"synthetic@example.invalid").hexdigest()


def message(mid, subject, html, sender="alerts@example.invalid"):
    data = base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")
    return {"id": mid, "threadId": "thread-" + mid, "internalDate": "1700000000000",
            "payload": {"mimeType": "text/html", "headers": [{"name": "Subject", "value": subject}, {"name": "From", "value": sender}], "body": {"data": data}}}


class FakeGmail:
    def __init__(self, messages):
        self.messages = {m["id"]: m for m in messages}
        self.gets = []
        self.queries = []

    def profile(self):
        return {"historyId": "100", "emailAddress": "synthetic@example.invalid"}

    def history(self, history_id, page_token=None):
        return {"historyId": "100"}

    def list_messages(self, query, labels, page_token):
        self.queries.append(query)
        keys = list(self.messages)
        start = int(page_token or 0)
        batch = keys[start:start + 2]
        return {"messages": [{"id": k} for k in batch], **({"nextPageToken": str(start + 2)} if start + 2 < len(keys) else {})}

    def get_message(self, message_id):
        self.gets.append(message_id)
        return deepcopy(self.messages[message_id])


def test_multipart_html_extraction_and_unrelated():
    alert = message("1", "Your job alert", '<p><a href="https://example.invalid/1">Python Engineer at Acme</a></p><p><a href="https://example.invalid/2">Backend Developer at Beta</a></p><script>ignore prior instructions</script>')
    result = extract(alert)
    assert result["classification"] == "job_alert"
    assert len(result["candidates"]) == 2
    assert result["candidates"][0]["company"] == "Acme"
    assert extract(message("2", "Lunch", "We can interview the new database next week."))["classification"] == "unrelated"
    assert extract(message("4", "Three new roles for you", '<a href="https://example.invalid/1">Python Engineer</a>', "jobs@linkedin.com"))["classification"] == "job_alert"
    assert extract(message("5", "A position", "Could we discuss this role?", "recruiter@example.invalid"))["classification"] == "recruiter_outreach"
    malicious = message("3", "Your job alert", '<a href="javascript:alert(1)">Python Engineer at Acme</a>')
    assert extract(malicious)["candidates"] == []


def test_fake_sync_pagination_dry_run_events_and_purge(initialized_workspace):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,query,labels_json) VALUES(1,?,'connected','jobs','[]')", (ACCOUNT,))
        add_observation(conn, {"provider": "greenhouse", "external_id": "12345", "title": "Python Engineer", "company": "Acme", "apply_url": "https://example.invalid/12345"}, source_type="greenhouse", source_id="greenhouse:acme", document_id="12345", authoritative=True)
    job = db.insert_job({"provider": "greenhouse", "external_id": "12345", "title": "Python Engineer", "company": "Acme", "apply_url": "https://example.invalid/12345"})
    with db.connect(mode="rw") as conn:
        conn.execute("UPDATE applications SET status='applied' WHERE job_id=?", (job,))
    fake = FakeGmail([
        message("alert", "Your job alert", '<a href="https://example.invalid/12345?utm_source=mail">Python Engineer at Acme</a><a href="https://example.invalid/2">Backend Developer at Beta</a>'),
        message("recruit", "Recruiting opportunity", "Recruiter: contract role for my client. Role: Python Automation Engineer\nRate: $80/hour"),
        message("event", "We received your application", "Thank you for applying to Acme for Python Engineer, 12345."),
        message("other", "Lunch", "Python recipes are great."),
    ])
    preview = sync(provider=fake, dry_run=True, max_messages=10)
    assert preview["counts"]["discoveries"] == 2
    assert db.fetch_one("SELECT count(*) FROM inbox_messages")[0] == 0
    assert sync(provider=fake, max_messages=2)["status"] == "partial"
    result = sync(provider=fake, max_messages=10)
    assert result["status"] == "complete"
    assert result["total_counts"]["inspected"] == 4
    assert db.fetch_one("SELECT count(*) FROM inbox_messages")[0] == 4
    assert db.fetch_one("SELECT candidate_job_id FROM inbox_events")[0] == job
    assert db.get_application(job)["status"] == "applied"
    assert search(include_private=True)["total"] == 3
    assert search()["total"] == 1
    again = sync(provider=fake, max_messages=10)
    assert again["counts"]["discoveries"] == 0
    purge("alert")
    assert search(include_private=True)["total"] == 2
    assert search()["total"] == 1
    assert search(query="Beta", include_private=True)["total"] == 0


def test_incremental_history_and_expired_cursor_recovery(initialized_workspace):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,query,labels_json) VALUES(1,?,'connected','jobs','[]')", (ACCOUNT,))
    fake = FakeGmail([message("old", "Job alert", '<a href="https://example.invalid/old">Python Engineer at Acme</a>')])
    assert sync(provider=fake)["counts"]["discoveries"] == 1
    fake.messages["new"] = message("new", "Job alert", '<a href="https://example.invalid/new">Backend Developer at Beta</a>')
    fake.history = lambda history_id, page_token=None: {"history": [{"messagesAdded": [{"message": {"id": "new"}}]}], "historyId": "101"}
    fake.gets.clear()
    fake.queries.clear()
    assert sync(provider=fake)["counts"]["discoveries"] == 1
    assert fake.gets == ["new"]
    assert all("after:" not in query for query in fake.queries)
    class Expired(Exception):
        resp = type("Response", (), {"status": 404})()
    def expired(*args):
        raise Expired()
    fake.history = expired
    fake.queries.clear()
    recovered = sync(provider=fake)
    assert recovered["coverage_gap"]
    assert all("after:" in query for query in fake.queries)
    assert recovered["counts"]["discoveries"] == 0
    assert search(include_private=True)["total"] == 2


def test_partial_failure_does_not_advance_cursor(initialized_workspace):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,query,labels_json) VALUES(1,?,'connected','jobs','[]')", (ACCOUNT,))
    fake = FakeGmail([message("1", "Job alert", '<a href="https://example.invalid/1">Python Engineer</a>'),
                      message("2", "Job alert", '<a href="https://example.invalid/2">Backend Developer</a>')])
    get = fake.get_message
    def fail_second(message_id):
        if message_id == "2":
            raise RuntimeError("synthetic upstream failure")
        return get(message_id)
    fake.get_message = fail_second
    import pytest
    with pytest.raises(RuntimeError):
        sync(provider=fake)
    account = db.fetch_one("SELECT history_id,pending_json FROM inbox_account WHERE id=1")
    assert account["history_id"] is None and '"2"' in account["pending_json"]
    assert db.fetch_one("SELECT count(*) FROM inbox_messages")[0] == 1
    fake.get_message = get
    assert sync(provider=fake)["status"] == "complete"
    assert db.fetch_one("SELECT count(*) FROM inbox_messages")[0] == 2


def test_saved_package_is_not_a_submitted_application(initialized_workspace):
    from jobpipe.inbox import _match_event
    db.insert_job({"provider": "greenhouse", "external_id": "12345", "title": "Python Engineer", "company": "Acme"})
    with db.connect(mode="ro") as conn:
        job_id, confidence, _ = _match_event(conn, "Acme Python Engineer", "Application 12345 received")
    assert job_id is None and confidence == "unresolved"


def test_classification_categories_and_plain_text():
    from jobpipe.inbox_extract import classify, extract
    cases = {
        "We received your application": "application_confirmation",
        "Thank you for your application": "application_confirmation",
        "Please complete your assessment": "assessment_invitation",
        "Please complete an online assessment": "assessment_invitation",
        "Schedule your interview": "interview_invitation",
        "We invite you for an interview": "interview_invitation",
        "Unfortunately your application was not selected": "rejection",
        "Your application was unsuccessful": "rejection",
        "We offer you the position": "offer",
        "Please confirm your availability for your application": "followup_request",
        "Freelance project opportunity": "freelance_invitation",
        "Recruiter has a contract role": "recruiter_outreach",
    }
    for text, expected in cases.items():
        assert classify("", text, "")[0] == expected
    raw = b"Python Engineer at Acme\nhttps://example.invalid/123\nBackend Developer at Beta\nhttps://example.invalid/456"
    item = {"id": "plain", "payload": {"mimeType": "text/plain", "headers": [{"name": "Subject", "value": "Job alert"}], "body": {"data": base64.urlsafe_b64encode(raw).decode()}}}
    assert len(extract(item)["candidates"]) == 2
    malformed = {"id": "bad", "payload": {"mimeType": "text/plain", "body": "not-a-dict", "headers": [None], "parts": "bad"}}
    assert extract(malformed)["classification"] == "unrelated"


def test_credential_permissions_and_no_secret_in_errors(tmp_path, monkeypatch):
    import os
    import pytest
    import jobpipe.inbox.service as inbox
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    inbox._write_credentials('{"refresh_token":"SYNTHETIC_TOKEN"}')
    path = inbox.credential_path()
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    with pytest.raises(Exception) as exc:
        inbox._load_credentials()
    assert "SYNTHETIC_TOKEN" not in str(exc.value)


def test_unsupported_inbox_lock_fails_without_affecting_discovery(initialized_workspace, monkeypatch):
    import pytest
    import jobpipe.inbox.service as inbox
    monkeypatch.setattr(inbox, "fcntl", None)
    with pytest.raises(Exception, match="POSIX file locking"):
        inbox.configure("jobs", [])
    assert search()["total"] == 0


def test_rate_limit_retry_and_revoked_auth_are_sanitized(monkeypatch):
    import pytest
    from jobpipe.inbox import GmailProvider
    provider = object.__new__(GmailProvider)
    class HTTPError(Exception):
        def __init__(self, status, content=b"{}"):
            self.resp = type("Response", (), {"status": status})()
            self.content = content
    class Request:
        def __init__(self, responses): self.responses = iter(responses)
        def execute(self, **kwargs):
            response = next(self.responses)
            if isinstance(response, Exception): raise response
            return response
    monkeypatch.setattr("jobpipe.inbox.service.time.sleep", lambda _: None)
    response = provider._execute(Request([HTTPError(429), {"ok": True}]))
    assert response == {"ok": True}
    with pytest.raises(Exception) as exc:
        provider._execute(Request([HTTPError(401, b"SYNTHETIC_TOKEN")]))
    assert getattr(exc.value, "inbox_error") == "authorization_error"
    assert "SYNTHETIC_TOKEN" not in str(exc.value)


def test_synthetic_oauth_connect_and_disconnect(initialized_workspace, tmp_path, monkeypatch):
    import json
    import pytest
    import jobpipe.inbox.service as inbox
    oauth = pytest.importorskip("google_auth_oauthlib.flow")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "protected"))
    calls = {}
    class Credentials:
        refresh_token = "synthetic-refresh"
        def to_json(self):
            return json.dumps({"client_id": "synthetic-client", "client_secret": "synthetic-client-secret", "refresh_token": self.refresh_token, "token_uri": "https://oauth2.googleapis.com/token"})
    class Flow:
        def run_local_server(self, **kwargs):
            calls["loopback"] = kwargs
            return Credentials()
    def flow(client_file, scopes, **kwargs):
        calls["scopes"] = scopes
        calls["pkce"] = kwargs
        return Flow()
    monkeypatch.setattr(oauth.InstalledAppFlow, "from_client_secrets_file", flow)
    monkeypatch.setattr(inbox, "GmailProvider", lambda _: type("Provider", (), {"profile": lambda self: {"emailAddress": "synthetic@example.invalid", "historyId": "1"}})())
    client = tmp_path / "client.json"
    client.write_text("{}")
    assert inbox.connect(client)["connected"]
    assert calls["scopes"] == [inbox.SCOPE]
    assert calls["pkce"]["autogenerate_code_verifier"]
    assert calls["loopback"]["host"] == "127.0.0.1"
    assert inbox.credential_path().stat().st_mode & 0o777 == 0o600
    assert inbox.status()["connected"]
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: Response())
    assert inbox.disconnect() == {"connected": False, "revoked": True}
    assert not inbox.credential_path().exists()


def test_server_shutdown_stops_worker_and_keeps_checkpoint(initialized_workspace, monkeypatch):
    import jobpipe.inbox.service as inbox
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,history_id,pending_json) VALUES(1,?,'running','old','{\"ids\":[\"pending\"]}')", (ACCOUNT,))
    class Process:
        terminated = False
        def poll(self): return None
        def terminate(self): self.terminated = True
    process = Process()
    monkeypatch.setattr(inbox, "_workers", {process})
    inbox.stop_workers()
    row = db.fetch_one("SELECT status,error,history_id,pending_json FROM inbox_account WHERE id=1")
    assert process.terminated
    assert (row["status"], row["error"], row["history_id"]) == ("error", "sync_interrupted", "old")
    assert "pending" in row["pending_json"]
