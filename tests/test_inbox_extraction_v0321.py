import base64
import asyncio
import hashlib
from pathlib import Path
import sys
import pytest

from jobpipe import db
import jobpipe.inbox.service as inbox
from jobpipe.discovery_index import add_observation, search
from jobpipe.inbox_extract import extract


ACCOUNT = hashlib.sha256(b"synthetic@example.invalid").hexdigest()


def message(content):
    return {"id": "m1", "payload": {"mimeType": "text/html", "headers": [{"name": "Subject", "value": "Job alert"}],
            "body": {"data": base64.urlsafe_b64encode(content.encode()).decode()}}}


class Fake:
    def profile(self):
        return {"emailAddress": "synthetic@example.invalid"}

    def get_message(self, mid):
        return message('<a href="https://www.linkedin.com/comm/jobs/view/4485259351/?trk=abc">AI Evaluation Specialist - Remote Y<div>🏢 YO AI Labs</div><div>📍 Boston</div><div>📄 Full-Time</div><div>🕐 Posted today</div>View this role</a>')


def test_vaia_card_fields_and_linkedin_identity():
    from jobpipe.discovery_index import _alert_identity
    card = extract(Fake().get_message("m1"))["candidates"][0]
    assert (card["title"], card["company"], card["location"], card["employment_type"]) == ("AI Evaluation Specialist - Remote", "YO AI Labs", "Boston", "Full-Time")
    assert _alert_identity(card["source_url"]) == "linkedin:4485259351"


def test_reprocessing_preview_idempotence_and_purge(initialized_workspace):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,history_id,pending_json) VALUES(1,?,'partial','cursor','{\"ids\":[\"pending\"]}')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        add_observation(conn, {"title": "AI Evaluation Specialist 🏢 YO AI Labs", "source_url": "https://www.linkedin.com/comm/jobs/view/4485259351/?trk=old"}, source_type="gmail", source_id="gmail:example.invalid", document_id=ACCOUNT + ":m1:0", private=True)
    before = [tuple(row) for row in db.fetch_all("SELECT * FROM job_observations")]
    state = tuple(db.fetch_one("SELECT history_id,pending_json FROM inbox_account"))
    assert inbox.reprocess(provider=Fake(), dry_run=True)["counts"]["corrected"] == 1
    assert [tuple(row) for row in db.fetch_all("SELECT * FROM job_observations")] == before
    assert inbox.reprocess(provider=Fake())["counts"]["corrected"] == 1
    assert inbox.reprocess(provider=Fake())["counts"]["unchanged"] == 1
    assert tuple(db.fetch_one("SELECT history_id,pending_json FROM inbox_account")) == state
    assert search(query="Boston", include_private=True)["total"] == 1
    assert search(query="Boston", include_private=False)["total"] == 0
    assert db.fetch_one("SELECT count(*) FROM inbox_observation_revisions")[0] == 1
    inbox.purge("m1")
    assert db.fetch_one("SELECT count(*) FROM inbox_observation_revisions")[0] == 0


def test_linkedin_repeated_and_distinct_ids(initialized_workspace):
    with db.connect(mode="rw") as conn:
        for i, ident in enumerate(["4485259351", "4485259351", "4485259351", "4485170371", "4484856978"]):
            add_observation(conn, {"title": "Applied AI Engineer (Python/AI)", "source_url": f"https://www.linkedin.com/comm/jobs/view/{ident}/?trk={i}"}, source_type="gmail", source_id="gmail:test.invalid", document_id=f"message:{i}", private=True)
    assert db.fetch_one("SELECT count(*) FROM discovered_jobs")[0] == 3
    assert db.fetch_one("SELECT count(*) FROM job_observations")[0] == 5
    assert inbox.extraction_audit()["counts"]["missing_employer"] == 3


def test_unavailable_refetch_leaves_observation_unchanged(initialized_workspace):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'connected')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        add_observation(conn, {"title": "Python Developer"}, source_type="gmail", source_id="gmail:test.invalid", document_id=ACCOUNT + ":m1:0", private=True)
    class Missing(Fake):
        def get_message(self, mid):
            raise RuntimeError("private details must not be printed")
    result = inbox.reprocess(provider=Missing())
    assert result["counts"]["failed"] == 1
    assert "private details" not in str(result)
    assert db.fetch_one("SELECT count(*) FROM job_observations")[0] == 1


def test_multi_card_html_and_plain_text():
    html = '''<div class="job-card"><a class="job-title" href="https://www.linkedin.com/comm/jobs/view/4485170371/?trk=a">Applied AI Engineer (Python/AI)</a><div class="company-name">Example &amp; Co</div><div class="job-location">Boston · Hybrid</div></div>
    <div class="job-card"><a class="job-title" href="https://www.linkedin.com/comm/jobs/view/4484856978/?trk=b">Applied AI Engineer (Python/AI)</a><div class="company-name">Other Co</div><div class="job-location">Remote</div></div>
    <a href="https://example.invalid/settings">Settings</a>'''
    cards = extract(message(html))["candidates"]
    assert [(x["title"], x["company"], x["location"]) for x in cards] == [
        ("Applied AI Engineer (Python/AI)", "Example & Co", "Boston · Hybrid"),
        ("Applied AI Engineer (Python/AI)", "Other Co", "Remote")]
    assert [x["remote_type"] for x in cards] == ["hybrid", "remote"]
    vaia = '''<article class="job-alert-card"><div class="job-title">AI Evaluation Specialist - Remote</div><div class="company">YO AI Labs</div><div class="location">Boston</div><div class="employment-type">Full-Time</div><a href="https://example.invalid/jobs/1">View this role</a></article>
    <article class="job-alert-card"><div class="job-title">Python Developer</div><div class="location">Remote</div><a href="https://example.invalid/jobs/2">View this role</a></article>'''
    cards = extract(message(vaia))["candidates"]
    assert [(x["title"], x.get("company"), x["location"], x.get("employment_type")) for x in cards] == [
        ("AI Evaluation Specialist - Remote", "YO AI Labs", "Boston", "Full-Time"), ("Python Developer", None, "Remote", None)]
    plain = '''Your job alert

AI Evaluation Specialist - Remote
🏢 YO AI Labs
📍 Boston
📄 Full-Time
View this role https://example.invalid/jobs/one

Python Developer
Company: Other Co
Location: Chicago
Employment type: Contract
https://example.invalid/jobs/two'''
    mail = message(plain)
    mail["payload"]["mimeType"] = "text/plain"
    cards = extract(mail)["candidates"]
    assert [(x["title"], x["company"], x["location"], x["employment_type"]) for x in cards] == [
        ("AI Evaluation Specialist - Remote", "YO AI Labs", "Boston", "Full-Time"),
        ("Python Developer", "Other Co", "Chicago", "Contract")]
    linkedin = '''Your job alert

Salesforce Developer
Company: Example Co
Location: Boston
https://www.linkedin.com/comm/jobs/view/4485259351/?trk=first

Applied AI Engineer (Python/AI)
Company: Other Co
Location: Remote
https://www.linkedin.com/comm/jobs/view/4484856978/?trk=second'''
    mail = message(linkedin)
    mail["payload"]["mimeType"] = "text/plain"
    cards = extract(mail)["candidates"]
    from jobpipe.discovery_index import _alert_identity
    assert [(x["title"], x["company"], x["location"], _alert_identity(x["source_url"])) for x in cards] == [
        ("Salesforce Developer", "Example Co", "Boston", "linkedin:4485259351"),
        ("Applied AI Engineer (Python/AI)", "Other Co", "Remote", "linkedin:4484856978")]


def test_classification_title_boundaries():
    from jobpipe.classification import classify_job
    assert classify_job({"title": "Salesforce Developer"}).primary_role_family == "software_engineering"
    assert classify_job({"title": "Salesforce Administrator"}).primary_role_family == "other"
    assert classify_job({"title": "Applied AI Engineer (Python/AI)"}).primary_role_family == "other"


def test_failed_transaction_and_lock_are_safe(initialized_workspace, monkeypatch):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'partial')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        add_observation(conn, {"title": "Old Engineer", "source_url": "https://www.linkedin.com/comm/jobs/view/4485259351/"}, source_type="gmail", source_id="gmail:test", document_id=ACCOUNT + ":m1:0", private=True)
    before = tuple(db.fetch_one("SELECT facts_json,fingerprint FROM job_observations"))
    def fail(*args):
        raise RuntimeError("private details")
    monkeypatch.setattr(inbox, "refresh_projection", fail)
    for preview in (True, False):
        result = inbox.reprocess(provider=Fake(), dry_run=preview)
        assert result["counts"]["failed"] == 1 and not result["proposals"]
        assert tuple(db.fetch_one("SELECT facts_json,fingerprint FROM job_observations")) == before
        assert "private details" not in str(result)
    assert db.fetch_one("SELECT count(*) FROM inbox_observation_revisions")[0] == 0
    with inbox._inbox_lock(), pytest.raises(Exception, match="already running"):
        inbox.reprocess(provider=Fake())


def test_multi_card_rollback_and_retry(initialized_workspace, monkeypatch):
    html = '<a href="https://www.linkedin.com/jobs/view/101">New Python Engineer at Acme</a><a href="https://www.linkedin.com/jobs/view/102">New Data Engineer at Beta</a>'
    class TwoCards(Fake):
        def get_message(self, mid):
            return message(html)
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'connected')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        for i, ident in enumerate(("101", "102")):
            add_observation(conn, {"title": "Old Engineer", "source_url": f"https://www.linkedin.com/jobs/view/{ident}"}, source_type="gmail", source_id="gmail:test", document_id=f"{ACCOUNT}:m1:{i}", private=True)
    before = [tuple(r) for r in db.fetch_all("SELECT facts_json,fingerprint FROM job_observations ORDER BY id")]
    original = inbox.refresh_projection
    calls = []
    def fail_second(conn, ident):
        calls.append(ident)
        if len(calls) == 2:
            raise RuntimeError("failure")
        original(conn, ident)
    monkeypatch.setattr(inbox, "refresh_projection", fail_second)
    assert inbox.reprocess(provider=TwoCards())["counts"]["failed"] == 1
    assert [tuple(r) for r in db.fetch_all("SELECT facts_json,fingerprint FROM job_observations ORDER BY id")] == before
    assert db.fetch_one("SELECT count(*) FROM inbox_observation_revisions")[0] == 0
    monkeypatch.setattr(inbox, "refresh_projection", original)
    assert inbox.reprocess(provider=TwoCards())["counts"]["corrected"] == 1
    assert inbox.reprocess(provider=TwoCards())["counts"]["unchanged"] == 1


def test_identity_conflict_is_not_applied(initialized_workspace):
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'connected')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        first, _ = add_observation(conn, {"title": "Old Engineer", "source_url": "https://www.linkedin.com/jobs/view/4485259351"}, source_type="gmail", source_id="gmail:test", document_id=ACCOUNT + ":m1:0", private=True)
        second, _ = add_observation(conn, {"title": "Other Engineer", "source_url": "https://www.linkedin.com/jobs/view/4484856978"}, source_type="gmail", source_id="gmail:test", document_id="other:0", private=True)
        assert first != second
        conn.execute("UPDATE discovery_identities SET discovery_id=? WHERE kind='alert_posting' AND value='linkedin:4485259351'", (second,))
    before = tuple(db.fetch_one("SELECT facts_json,fingerprint FROM job_observations WHERE document_id=?", (ACCOUNT + ":m1:0",)))
    for dry_run in (True, False):
        result = inbox.reprocess(provider=Fake(), dry_run=dry_run)
        assert result["counts"]["identity_conflicts"] == 1
        assert tuple(db.fetch_one("SELECT facts_json,fingerprint FROM job_observations WHERE document_id=?", (ACCOUNT + ":m1:0",))) == before


def test_correction_preserves_ats_state_and_independent_mcp(initialized_workspace):
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters
    from jobpipe import applicant_profile as ap
    from jobpipe.discovery_index import get_discovery, get_evidence

    url = "https://www.linkedin.com/comm/jobs/view/4485259351/?trk=abc"
    job = db.insert_job({"provider": "greenhouse", "external_id": "abc", "title": "Official Engineer", "company": "Official Co", "apply_url": url})
    with db.connect(mode="rw") as conn:
        conn.execute("UPDATE applications SET status='applied' WHERE job_id=?", (job,))
        ident, _ = add_observation(conn, {"provider": "greenhouse", "external_id": "abc", "title": "Official Engineer", "company": "Official Co", "apply_url": url}, source_type="greenhouse", source_id="greenhouse:official", document_id="abc", authoritative=True, canonical_job_id=job)
        add_observation(conn, {"title": "Old Engineer", "source_url": url}, source_type="gmail", source_id="gmail:test", document_id=ACCOUNT + ":m1:0", private=True)
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,history_id,pending_json) VALUES(1,?,'partial','cursor','{\"ids\":[\"next\"]}')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
    with db.connect(mode="rw") as conn:
        ap._begin(conn, 0)
        ap._append(conn, ap._source_item("residence.country", "US", "synthetic", verified=True), review_state="accepted")
        ap._bump(conn, activate=True)
    def snapshot():
        return {table: [tuple(row) for row in db.fetch_all(f"SELECT * FROM {table} ORDER BY rowid")] for table in ("jobs", "applications", "applicant_profiles", "applicant_facts", "applicant_fact_revisions", "inbox_account")}
    before = snapshot()
    with db.connect(mode="ro") as conn:
        before_dump = list(conn.iterdump())
    assert inbox.reprocess(provider=Fake(), dry_run=True)["counts"]["corrected"] == 1
    with db.connect(mode="ro") as conn:
        assert list(conn.iterdump()) == before_dump
    assert inbox.reprocess(provider=Fake())["counts"]["corrected"] == 1
    assert inbox.reprocess(provider=Fake())["counts"]["unchanged"] == 1
    assert snapshot() == before
    assert get_discovery(ident, include_private=True)["title"] == "Official Engineer"
    assert get_discovery(ident, include_private=True)["company"] == "Official Co"
    assert len([x for x in get_evidence(ident, include_private=True)["items"] if x["source_type"] == "gmail"]) == 1
    assert search(query="Boston", include_private=True)["total"] == 1
    assert search(query="Boston")["total"] == 0

    async def verify():
        repo = Path(__file__).resolve().parents[1]
        env = {"PYTHONPATH": str(repo), "PYTHONDONTWRITEBYTECODE": "1"}
        for flags, expected in ((["--enable-inbox-read"], 1), ([], 0)):
            params = StdioServerParameters(command=sys.executable, args=["-m", "jobpipe.mcp_server", "--workspace", str(initialized_workspace), *flags], cwd="/tmp", env=env)
            async with Client(params, read_timeout_seconds=60) as client:
                result = await client.call_tool("search_discovery_index", {"query": "Boston"})
                assert result.structured_content["data"]["total"] == expected
                evidence = await client.call_tool("get_job_evidence", {"discovery_id": ident})
                gmail = [item for item in evidence.structured_content["data"]["items"] if item["source_type"] == "gmail"]
                assert len(gmail) == expected
                if gmail:
                    assert gmail[0]["facts"]["location"] == "Boston"
    asyncio.run(verify())


CARD_CASES = [
    ("Remote Data Quality & CRM Evaluator for AI Outputs", "W", "Weekday AI"),
    ("Remote AI Solutions Consultant: Strategy & Design", "I", "iCiDIGITAL"),
    ("Remote AI Evaluation & Feedback Specialist", "A", "AuraOne"),
]


@pytest.mark.parametrize("title,initial,company", CARD_CASES)
def test_marked_alert_card_formats(title, initial, company):
    import html
    url = "https://example.invalid/jobs/synthetic"
    contaminated = f"{title} {initial} 🏢 {company} 📍 United States 📄 Full-Time 🕐 Posted today View this role ↗"
    variants = [
        ("text/html", f'<a href="{url}">{html.escape(contaminated)}</a>'),
        ("text/html", f'<div><a href="{url}">{html.escape(title)} {initial}</a><span>🏢 {company}</span><div>📍 United States</div><div>📄 Full-Time</div><div>🕐 Posted today</div></div>'),
        ("text/plain", f"Job alert\n\n{contaminated}\n{url}"),
    ]
    for mime, body in variants:
        mail = message(body)
        mail["payload"]["mimeType"] = mime
        candidate = extract(mail)["candidates"][0]
        assert (candidate["title"], candidate["company"], candidate["location"], candidate["employment_type"]) == (title, company, "United States", "Full-Time")
        assert candidate["extraction_field_provenance"]["company"]["evidence_status"] == "email_derived_unverified"


@pytest.mark.parametrize("title,initial,company", CARD_CASES)
def test_retained_card_reprocessing_end_to_end(initialized_workspace, title, initial, company):
    import html
    from jobpipe.discovery_index import get_discovery
    url = "https://example.invalid/jobs/synthetic"
    contaminated = f"{title} {initial} 🏢 {company} 📍 United States 📄 Full-Time 🕐 Posted today View this role ↗"
    class PartialCard(Fake):
        def get_message(self, mid):
            return message(f'<a href="{url}">{html.escape(title)} {initial}</a>')
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status,history_id,pending_json) VALUES(1,?,'partial','cursor','{\"ids\":[\"next\"]}')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        ident, _ = add_observation(conn, {"title": contaminated, "source_url": url}, source_type="gmail", source_id="gmail:synthetic", document_id=ACCOUNT + ":m1:0", private=True)
    with db.connect(mode="ro") as conn:
        before = list(conn.iterdump())
    preview = inbox.reprocess(provider=PartialCard(), dry_run=True)
    assert preview["counts"]["corrected"] == 1
    assert {"title", "company", "location", "employment_type"} <= set(preview["proposals"][0]["changed_fields"])
    with db.connect(mode="ro") as conn:
        assert list(conn.iterdump()) == before
    assert inbox.reprocess(provider=PartialCard())["counts"]["corrected"] == 1
    record = get_discovery(ident, include_private=True)
    assert (record["title"], record["company"], record["location"], record["employment_type"]) == (title, company, "United States", "Full-Time")
    assert record["verification_status"] == "unverified"
    assert record["extraction_field_provenance"]["company"]["evidence_status"] == "email_derived_unverified"
    assert inbox.reprocess(provider=PartialCard())["counts"]["unchanged"] == 1
    assert tuple(db.fetch_one("SELECT history_id,pending_json FROM inbox_account")) == ("cursor", '{"ids":["next"]}')


def test_retained_card_conflicts_and_roman_level(initialized_workspace):
    from jobpipe.inbox_extract import normalize_card
    roman = normalize_card("Software Engineer I 🏢 Initech 📍 Boston", "https://example.invalid/job")
    assert roman["title"] == "Software Engineer I"
    assert "ambiguous_logo_initial" in roman["quality_flags"]
    url = "https://example.invalid/job"
    class Conflicting(Fake):
        def get_message(self, mid):
            return message(f'<a href="{url}">Python Developer P 🏢 Different Co 📍 Boston</a>')
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'connected')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        add_observation(conn, {"title": "Python Developer P 🏢 Pear Co 📍 Boston", "source_url": url}, source_type="gmail", source_id="gmail:synthetic", document_id=ACCOUNT + ":m1:0", private=True)
    before = tuple(db.fetch_one("SELECT facts_json,fingerprint FROM job_observations"))
    for dry in (True, False):
        assert inbox.reprocess(provider=Conflicting(), dry_run=dry)["counts"]["review"] == 1
        assert tuple(db.fetch_one("SELECT facts_json,fingerprint FROM job_observations")) == before


def test_recovered_email_fields_do_not_override_ats(initialized_workspace):
    from jobpipe.discovery_index import get_discovery, get_evidence
    url = "https://example.invalid/jobs/synthetic"
    title, initial, company = CARD_CASES[0]
    class PartialCard(Fake):
        def get_message(self, mid):
            return message(f'<a href="{url}">{title} {initial}</a>')
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'connected')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        ident, _ = add_observation(conn, {"provider": "greenhouse", "external_id": "123", "title": "Official Title", "company": "Official Employer", "location": "Official Location", "employment_type": "Contract", "apply_url": url}, source_type="greenhouse", source_id="greenhouse:official", document_id="123", authoritative=True)
        add_observation(conn, {"title": f"{title} {initial} 🏢 {company} 📍 United States 📄 Full-Time 🕐 Posted today View this role", "source_url": url}, source_type="gmail", source_id="gmail:synthetic", document_id=ACCOUNT + ":m1:0", private=True)
    assert inbox.reprocess(provider=PartialCard())["counts"]["corrected"] == 1
    record = get_discovery(ident, include_private=True)
    assert (record["title"], record["company"], record["location"], record["employment_type"]) == ("Official Title", "Official Employer", "Official Location", "Contract")
    email = next(item for item in get_evidence(ident, include_private=True)["items"] if item["source_type"] == "gmail")
    assert (email["facts"]["company"], email["facts"]["location"], email["facts"]["employment_type"]) == (company, "United States", "Full-Time")
    assert not email["authoritative"]
    assert search(query="Weekday", include_private=True)["total"] == 1
    assert search(query="Weekday")["total"] == 0


def test_marked_cards_do_not_cross_multiple_jobs():
    body = '''<section><div><a href="https://example.invalid/a">Python Developer A</a> 🏢 Acme 📍 Boston 📄 Full-Time</div>
    <div><a href="https://example.invalid/b">Data Engineer B</a> 🏢 Beta 📍 Chicago 📄 Contract</div></section>'''
    cards = extract(message(body))["candidates"]
    assert [(x["title"], x["company"], x["location"]) for x in cards] == [("Python Developer", "Acme", "Boston"), ("Data Engineer", "Beta", "Chicago")]
    ambiguous = '<section><a href="https://example.invalid/a">Python Developer A</a><a href="https://example.invalid/b">Data Engineer B</a> 🏢 Acme 📍 Boston</section>'
    assert all(not x.get("company") for x in extract(message(ambiguous))["candidates"])


def test_multipart_prefers_matching_richer_text_without_cross_card_guessing():
    import base64
    url = "https://example.invalid/job"
    title, initial, company = CARD_CASES[0]
    def part(mime, value):
        return {"mimeType": mime, "body": {"data": base64.urlsafe_b64encode(value.encode()).decode()}}
    html = f'<a href="{url}">{title} {initial}</a>'
    rich = f"Job alert\n\n{title} {initial} 🏢 {company} 📍 United States 📄 Full-Time\n{url}"
    mail = {"payload": {"mimeType": "multipart/alternative", "headers": [{"name": "Subject", "value": "Job alert"}], "parts": [part("text/plain", rich), part("text/html", html)]}}
    candidate = extract(mail)["candidates"][0]
    assert (candidate["title"], candidate["company"], candidate["location"], candidate["employment_type"]) == (title, company, "United States", "Full-Time")
    different = rich.replace(title, "Different Python Engineer")
    mail["payload"]["parts"][0] = part("text/plain", different)
    assert not extract(mail)["candidates"][0].get("company")


def test_ambiguous_retained_initial_remains_in_audit(initialized_workspace):
    url = "https://example.invalid/job"
    class Partial(Fake):
        def get_message(self, mid):
            return message(f'<a href="{url}">Software Engineer I</a>')
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,?,'connected')", (ACCOUNT,))
        conn.execute("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES(?,'m1','job_alert')", (ACCOUNT,))
        add_observation(conn, {"title": "Software Engineer I 🏢 Initech 📍 Boston", "source_url": url}, source_type="gmail", source_id="gmail:synthetic", document_id=ACCOUNT + ":m1:0", private=True)
    assert inbox.reprocess(provider=Partial())["counts"]["corrected"] == 1
    result = inbox.extraction_audit()
    assert "ambiguous_logo_initial" in result["review_sample"][0]["flags"]
    assert result["quality_categories"]["needs_review"] == 1
