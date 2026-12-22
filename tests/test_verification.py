"""Regression coverage for authoritative discovery verification and evidence history."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import json
import yaml

from jobpipe import db, discovery_index
import jobpipe.discovery.verification as verification
import pytest


def _lead(url: str) -> int:
    provider = "lever" if "lever.co" in url else "greenhouse"
    board = url.split("/")[3]
    field = "account" if provider == "lever" else "board_token"
    (Path.cwd() / "data" / "job_sources.yaml").write_text(yaml.safe_dump([
        {"provider": provider, "company": "Example", field: board}
    ]))
    with closing(db.connect(mode="rw")) as conn, conn:
        discovery_id, _ = discovery_index.add_observation(
            conn, {"title": "Data Analyst", "company": "Example", "source_url": url, "apply_url": url},
            source_type="test_email", source_id="synthetic", document_id=url, private=False)
    return discovery_id


def test_direct_greenhouse_verification_records_authoritative_evidence(initialized_workspace):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/12345")
    calls = []

    def fetch(url):
        calls.append(url)
        return {"id": 12345, "title": "Data Analyst", "location": {"name": "Remote, US"},
                "absolute_url": "https://boards.greenhouse.io/example/jobs/12345", "content": "Python required"}

    result = verification.verify_discovery(discovery_id, fetcher=fetch)
    assert result["status"] == "verified_active"
    assert result["facts"]["title"] == "Data Analyst"
    assert result["field_provenance"]["title"] == "greenhouse"
    assert calls == ["https://boards-api.greenhouse.io/v1/boards/example/jobs/12345?content=true"]
    assert verification.status(discovery_id)["status"] == "verified_active"


def test_opaque_and_tracking_urls_remain_unresolved(initialized_workspace):
    discovery_id = _lead("https://example.invalid/redirect?url=https%3A%2F%2Fboards.greenhouse.io%2Fx%2Fjobs%2F1")
    result = verification.verify_discovery(discovery_id, dry_run=True)
    assert result["status"] == "unresolved"
    assert verification.status(discovery_id)["status"] == "unverified"


def test_dry_run_never_calls_transport_or_persists(initialized_workspace):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/12345")
    def forbidden(_url):
        raise AssertionError("dry-run performed a network request")
    result = verification.verify_discovery(discovery_id, dry_run=True, fetcher=forbidden)
    assert result["status"] == "candidate_match"
    assert "no network request" in result["evidence"]["reason"]
    assert verification.status(discovery_id)["status"] == "unverified"


def test_provider_failure_is_error_not_closed(initialized_workspace):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/12345")

    def fail(_url):
        raise TimeoutError("synthetic timeout")

    result = verification.verify_discovery(discovery_id, fetcher=fail)
    assert result["status"] == "verification_error"
    assert verification.status(discovery_id)["status"] == "verification_error"


def test_explicit_closed_provider_state_is_closed_and_not_promotable(initialized_workspace):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/98765")
    result = verification.verify_discovery(discovery_id, fetcher=lambda _url: {
        "id": 98765, "title": "Data Analyst", "companyName": "Example",
        "absolute_url": "https://boards.greenhouse.io/example/jobs/98765",
        "content": "Required Qualifications: Python", "active": False})
    assert result["status"] == "verified_closed"
    assert discovery_index.get_discovery(discovery_id)["discovery_status"] == "closed"
    with pytest.raises(ValueError, match="Closed postings"):
        discovery_index.promote(discovery_id)


def test_unconfigured_board_is_only_a_candidate_match(initialized_workspace):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/555")
    (Path.cwd() / "data" / "job_sources.yaml").unlink()
    result = verification.verify_discovery(discovery_id, fetcher=lambda _url: {
        "id": 555, "title": "Data Analyst", "companyName": "Example",
        "absolute_url": "https://boards.greenhouse.io/example/jobs/555",
        "content": "Required Qualifications: Python"})
    assert result["status"] == "candidate_match"
    assert discovery_index.get_discovery(discovery_id, include_private=True)["verification_status"] == "unverified"


def test_verifier_rejects_private_dns_results(monkeypatch):
    monkeypatch.setattr(verification.socket, "getaddrinfo", lambda *a, **k: [
        (2, 1, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(ValueError, match="non-public"):
        verification._safe_url("https://boards-api.greenhouse.io/v1/boards/example/jobs/1")


def test_https_connection_uses_only_the_validated_addresses(monkeypatch):
    calls = []

    class Context:
        def wrap_socket(self, sock, *, server_hostname):
            calls.append(("tls", server_hostname))
            return sock

    raw_socket = object()
    monkeypatch.setattr(verification.socket, "create_connection", lambda address, timeout: calls.append((address, timeout)) or raw_socket)
    connection = verification._PinnedHTTPSConnection("boards-api.greenhouse.io", ["8.8.8.8"], 8)
    connection._context = Context()
    connection.connect()
    assert calls == [(("8.8.8.8", 443), 8), ("tls", "boards-api.greenhouse.io")]


def test_candidate_parser_never_accepts_arbitrary_hosts():
    assert verification._candidate({"apply_url": "https://evil.invalid/example/jobs/42"}) is None
    assert verification._candidate({"apply_url": "http://boards.greenhouse.io/example/jobs/42"}) is None
    assert verification._candidate({"apply_url": "https://boards.greenhouse.io:8443/example/jobs/42"}) is None


def _fake_http_response(monkeypatch, *, status=200, payload=None, content_type="application/json", failure=None):
    body = json.dumps(payload if payload is not None else {}).encode() if not isinstance(payload, bytes) else payload

    class Response:
        def __init__(self):
            self.status = status

        def getheader(self, name, default=""):
            return content_type if name.casefold() == "content-type" else default

        def read(self, limit):
            return body[:limit]

    class Connection:
        def __init__(self):
            self.closed = False

        def request(self, *_args, **_kwargs):
            if failure:
                raise failure

        def getresponse(self):
            return Response()

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(verification, "_safe_url", lambda _url: (
        "boards-api.greenhouse.io", "/v1/boards/example/jobs/12345", "content=true", ["8.8.8.8"]))
    monkeypatch.setattr(verification, "_PinnedHTTPSConnection", lambda *_args, **_kwargs: connection)
    return connection


def test_http_transport_200_verifies_greenhouse_posting(initialized_workspace, monkeypatch):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/12345")
    connection = _fake_http_response(monkeypatch, payload={
        "id": 12345, "title": "Data Analyst", "companyName": "Example",
        "location": {"name": "Remote, US"},
        "absolute_url": "https://boards.greenhouse.io/example/jobs/12345", "content": "Python required."})

    result = verification.verify_discovery(discovery_id)

    assert result["status"] == "verified_active"
    assert verification.status(discovery_id)["verified_at"]
    assert connection.closed


def test_http_404_is_inconclusive_and_not_closed(initialized_workspace, monkeypatch):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/12345")
    _fake_http_response(monkeypatch, payload={
        "id": 12345, "title": "Data Analyst", "companyName": "Example",
        "absolute_url": "https://boards.greenhouse.io/example/jobs/12345", "content": "Python required."})
    successful = verification.verify_discovery(discovery_id)
    prior_verified_at = successful["verified_at"]
    _fake_http_response(monkeypatch, status=404, payload={"error": "not found"})

    result = verification.verify_discovery(discovery_id)

    assert result["status"] == "verification_error"
    assert result["error_code"] == "http_404_inconclusive"
    assert result["evidence"] == {"outcome": "inconclusive", "http_status": 404}
    persisted = verification.status(discovery_id)
    assert persisted["status"] == "verification_error"
    assert persisted["verified_at"] == prior_verified_at
    assert len(persisted["attempts"]) == 2
    assert persisted["attempts"][1]["status"] == "verified_active"
    assert persisted["attempts"][0]["evidence"]["outcome"] == "inconclusive"
    assert "error" not in json.dumps(persisted["attempts"][0]["evidence"])


@pytest.mark.parametrize(("status", "code"), [
    (403, "http_403_access_denied"),
    (429, "http_429_rate_limited"),
    (500, "http_5xx_provider_error"),
    (503, "http_5xx_provider_error"),
])
def test_http_provider_statuses_have_sanitized_categories(initialized_workspace, monkeypatch, status, code):
    discovery_id = _lead("https://boards.greenhouse.io/example/jobs/12345")
    _fake_http_response(monkeypatch, status=status, payload={"private": "must not persist"})

    result = verification.verify_discovery(discovery_id)

    assert result["status"] == "verification_error"
    assert result["error_code"] == code
    assert result["evidence"]["http_status"] == status
    assert "private" not in json.dumps(verification.evidence(discovery_id))
    assert verification.status(discovery_id)["verified_at"] is None


def test_http_timeout_and_malformed_json_are_distinguished(initialized_workspace, monkeypatch):
    timeout_discovery = _lead("https://boards.greenhouse.io/example/jobs/12345")
    _fake_http_response(monkeypatch, failure=TimeoutError("secret transport detail"))
    timeout = verification.verify_discovery(timeout_discovery)
    assert timeout["error_code"] == "request_timeout"
    assert "secret transport detail" not in json.dumps(timeout)

    malformed_discovery = _lead("https://boards.greenhouse.io/example/jobs/12346")
    _fake_http_response(monkeypatch, payload=b"{not-json")
    malformed = verification.verify_discovery(malformed_discovery)
    assert malformed["error_code"] == "invalid_json"
    assert malformed["status"] == "verification_error"

    content_type_discovery = _lead("https://boards.greenhouse.io/example/jobs/12347")
    _fake_http_response(monkeypatch, payload=b"{}", content_type="text/html")
    content_type = verification.verify_discovery(content_type_discovery)
    assert content_type["error_code"] == "invalid_content_type"


@pytest.mark.parametrize(("failure", "code"), [
    (verification.socket.gaierror("private dns detail"), "dns_resolution_error"),
    (verification.ssl.SSLError("certificate details"), "tls_error"),
    (OSError("socket details"), "network_connection_error"),
])
def test_network_failure_categories_are_sanitized(failure, code):
    actual_code, evidence = verification._error_details(failure)
    assert actual_code == code
    assert evidence["outcome"] == "network_error"
    assert str(failure) not in json.dumps(evidence)


def _canonical_job(provider="greenhouse", *, source_id=None, external_id=None, config=True):
    provider = provider.casefold()
    token = "stripe" if provider == "greenhouse" else "acme-lever"
    external_id = external_id or ("8004223" if provider == "greenhouse" else "12345678-1234-1234-1234-123456789abc")
    source_id = source_id or f"{provider}:{token}"
    if config:
        item = {"provider": provider, "company": "Stripe" if provider == "greenhouse" else "Acme",
                "board_token" if provider == "greenhouse" else "account": token}
        (Path.cwd() / "data" / "job_sources.yaml").write_text(yaml.safe_dump([item]))
    else:
        (Path.cwd() / "data" / "job_sources.yaml").unlink(missing_ok=True)
    job_id = db.insert_job({"provider": provider, "external_id": external_id, "source_id": source_id,
        "title": "Data Analyst", "company": "Stripe" if provider == "greenhouse" else "Acme",
        "source_url": "https://stripe.com/jobs/8004223" if provider == "greenhouse" else "https://acme.example/careers/123",
        "apply_url": "https://stripe.com/jobs/8004223" if provider == "greenhouse" else "https://acme.example/careers/123",
        "location": "Remote", "status": "saved"})
    discovery_id = db.fetch_one("SELECT id FROM discovered_jobs WHERE canonical_job_id=?", (job_id,))[0]
    if source_id != f"{provider}:{token}":
        with closing(db.connect(mode="rw")) as conn, conn:
            conn.execute("UPDATE jobs SET source_id=? WHERE id=?", (source_id, job_id))
            # Replace the automatically created provenance row with the source
            # identity the imported canonical record actually carries.
            conn.execute("UPDATE job_observations SET source_id=? WHERE discovery_id=? AND source_type='canonical_import'",
                         (source_id, discovery_id))
    return int(discovery_id), int(job_id), external_id, token


def test_canonical_greenhouse_import_resolves_fixed_api_and_preserves_application(initialized_workspace):
    discovery_id, job_id, external_id, token = _canonical_job()
    before = dict(db.get_application(job_id))
    calls = []
    result = verification.verify_discovery(discovery_id, fetcher=lambda url: calls.append(url) or {
        "id": int(external_id), "title": "Data Analyst", "companyName": "Stripe",
        "absolute_url": "https://boards.greenhouse.io/stripe/jobs/8004223", "content": "Python required."})
    assert result["status"] == "verified_active"
    assert result["candidate_sources"][0]["resolution"] == "trusted_canonical_import_and_source_registry"
    assert calls == [f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{external_id}?content=true"]
    assert dict(db.get_application(job_id)) == before
    assert db.get_job(job_id)["status"] == "saved"


def test_canonical_lever_import_resolves_fixed_api(initialized_workspace):
    discovery_id, _, external_id, token = _canonical_job("lever")
    calls = []
    result = verification.verify_discovery(discovery_id, fetcher=lambda url: calls.append(url) or {
        "id": external_id, "text": "Platform Engineer", "companyName": "Acme",
        "hostedUrl": f"https://jobs.lever.co/{token}/{external_id}",
        "content": {"descriptionPlain": "Build APIs. Required: Go."}})
    assert result["status"] == "verified_active"
    assert calls == [f"https://api.lever.co/v0/postings/{token}/{external_id}?mode=json&include=content"]


@pytest.mark.parametrize("source_id,config,external_id", [
    ("greenhouse:other", True, "8004223"),
    ("greenhouse:stripe", False, "8004223"),
    ("greenhouse:stripe", True, "opaque-id"),
])
def test_canonical_resolution_requires_matching_config_and_valid_id(initialized_workspace, source_id, config, external_id):
    discovery_id, _, _, _ = _canonical_job(source_id=source_id, external_id=external_id, config=config)
    called = []
    result = verification.verify_discovery(discovery_id, fetcher=lambda url: called.append(url) or {})
    assert result["status"] == "unresolved"
    assert called == []


def test_email_observation_cannot_impersonate_canonical_import(initialized_workspace):
    (Path.cwd() / "data" / "job_sources.yaml").write_text(yaml.safe_dump([
        {"provider": "greenhouse", "company": "Stripe", "board_token": "stripe"}]))
    with closing(db.connect(mode="rw")) as conn, conn:
        discovery_id, _ = discovery_index.add_observation(conn, {
            "provider": "greenhouse", "external_id": "8004223", "title": "Data Analyst",
            "company": "Stripe", "source_url": "https://stripe.com/jobs/8004223"},
            source_type="email", source_id="greenhouse:stripe", document_id="8004223", private=False)
    called = []
    result = verification.verify_discovery(discovery_id, fetcher=lambda url: called.append(url) or {})
    assert result["status"] == "unresolved"
    assert called == []


@pytest.mark.parametrize("provider,token,external_id", [
    ("greenhouse", "example", "12345"),
    ("lever", "example", "12345678-1234-1234-1234-123456789abc"),
])
def test_indexed_authoritative_ats_identity_resolves(initialized_workspace, provider, token, external_id):
    source = {"provider": provider, "company": "Example", "board_token" if provider == "greenhouse" else "account": token}
    (Path.cwd() / "data" / "job_sources.yaml").write_text(yaml.safe_dump([source]))
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = discovery_index.add_observation(conn, {"provider": provider, "external_id": external_id,
            "title": "Engineer", "company": "Example", "source_url": "https://example.com/careers/job"},
            source_type=provider, source_id=f"{provider}:{token}", document_id=external_id, authoritative=True)
    result = verification.verify_discovery(did, fetcher=lambda url: {"id": external_id, "title": "Engineer",
        "companyName": "Example", "absolute_url": "https://example.com/careers/job", "content": "Python required"})
    assert result["status"] == "verified_active"
    assert result["candidate_sources"][0]["resolution"] == "trusted_indexed_ats_observation"
    assert verification.status(did)["status"] == "verified_active"


def test_private_tracking_url_is_never_promoted_when_ats_omits_destination(initialized_workspace):
    secret = "private-tracking-secret"
    (Path.cwd() / "data" / "job_sources.yaml").write_text(yaml.safe_dump([
        {"provider": "greenhouse", "company": "Example", "board_token": "example"}]))
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = discovery_index.add_observation(conn, {"title": "PRIVATE EMAIL SENTINEL",
            "source_url": f"https://boards.greenhouse.io/example/jobs/98765?token={secret}"},
            source_type="gmail", source_id="gmail:private.example", document_id="private-message", private=True)
    result = verification.verify_discovery(did, fetcher=lambda url: {"id": 98765, "title": "Public Engineer",
        "companyName": "Example", "content": "Python required."})
    assert result["status"] == "verified_active"
    public = discovery_index.get_discovery(did, include_private=False)
    for value in (result, public, verification.status(did)):
        text = json.dumps(value)
        assert secret not in text and "PRIVATE EMAIL SENTINEL" not in text and "private.example" not in text
    assert not public.get("source_url") and not public.get("apply_url")


@pytest.mark.parametrize("change", ["wrong_document", "untrusted", "wrong_board", "wrong_provider", "missing_config", "malformed"])
def test_indexed_identity_fails_closed(initialized_workspace, change):
    path = Path.cwd() / "data" / "job_sources.yaml"
    path.write_text(yaml.safe_dump([{"provider": "greenhouse", "company": "Example", "board_token": "example"}]))
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = discovery_index.add_observation(conn, {"provider": "greenhouse", "external_id": "12345",
            "title": "Engineer", "source_url": "https://example.com/careers/job"},
            source_type="greenhouse", source_id="greenhouse:example", document_id="12345", authoritative=True)
        if change == "wrong_document":
            conn.execute("UPDATE job_observations SET document_id='999' WHERE discovery_id=?", (did,))
        elif change == "untrusted":
            conn.execute("UPDATE job_observations SET authoritative=0 WHERE discovery_id=?", (did,))
        elif change == "wrong_board":
            conn.execute("UPDATE job_observations SET source_id='greenhouse:other' WHERE discovery_id=?", (did,))
        elif change == "wrong_provider":
            conn.execute("UPDATE job_observations SET source_type='lever' WHERE discovery_id=?", (did,))
        elif change == "malformed":
            conn.execute("UPDATE job_observations SET facts_json='[]' WHERE discovery_id=?", (did,))
    if change == "missing_config":
        path.unlink()
    calls = []
    result = verification.verify_discovery(did, fetcher=lambda url: calls.append(url) or {})
    assert result["status"] == "unresolved"
    assert calls == []


def test_conflicting_authoritative_index_identities_are_not_resolved(initialized_workspace):
    (Path.cwd() / "data" / "job_sources.yaml").write_text(yaml.safe_dump([
        {"provider": "greenhouse", "company": "Example", "board_token": "example"}]))
    with closing(db.connect(mode="rw")) as conn, conn:
        did, _ = discovery_index.add_observation(conn, {"provider": "greenhouse", "external_id": "12345",
            "source_url": "https://example.com/careers/one"}, source_type="greenhouse",
            source_id="greenhouse:example", document_id="12345", authoritative=True)
        discovery_index.add_observation(conn, {"provider": "greenhouse", "external_id": "67890",
            "source_url": "https://example.com/careers/two"}, source_type="greenhouse",
            source_id="greenhouse:example", document_id="67890", authoritative=True, target_discovery_id=did)
    calls = []
    assert verification.verify_discovery(did, fetcher=lambda url: calls.append(url) or {})["status"] == "unresolved"
    assert not calls


def test_canonical_import_requires_authoritative_identity_and_404_is_inconclusive(initialized_workspace):
    discovery_id, _, external_id, _ = _canonical_job()
    result = verification.verify_discovery(discovery_id, fetcher=lambda _url: {"id": "different"})
    assert result["status"] == "verification_error"
    status = verification.status(discovery_id)
    assert status["verified_at"] is None
    assert status["last_attempted_at"]
    result = verification.verify_discovery(discovery_id,
        fetcher=lambda _url: (_ for _ in ()).throw(verification._ATSHTTPStatusError(404)))
    assert result["status"] == "verification_error"
    assert result["error_code"] == "http_404_inconclusive"
    status = verification.status(discovery_id)
    assert status["verified_at"] is None
    assert status["attempts"][0]["last_attempted_at"]


def test_canonical_greenhouse_network_failure_and_explicit_close(initialized_workspace):
    discovery_id, _, external_id, _ = _canonical_job()
    result = verification.verify_discovery(discovery_id,
        fetcher=lambda _url: (_ for _ in ()).throw(TimeoutError("synthetic timeout")))
    assert result["status"] == "verification_error"
    assert verification.status(discovery_id)["verified_at"] is None
    closed = verification.verify_discovery(discovery_id, fetcher=lambda _url: {
        "id": int(external_id), "title": "Data Analyst", "companyName": "Stripe", "active": False,
        "absolute_url": "https://boards.greenhouse.io/stripe/jobs/8004223", "content": "Python required."})
    assert closed["status"] == "verified_closed"
    assert verification.status(discovery_id)["verified_at"]


def test_canonical_lever_requires_uuid_provider_id(initialized_workspace):
    discovery_id, _, _, _ = _canonical_job("lever", external_id="not-a-uuid")
    called = []
    result = verification.verify_discovery(discovery_id, fetcher=lambda url: called.append(url) or {})
    assert result["status"] == "unresolved"
    assert called == []


def test_repeated_canonical_verification_keeps_success_time_separate(initialized_workspace):
    discovery_id, _, external_id, _ = _canonical_job()
    response = lambda _url: {"id": int(external_id), "title": "Data Analyst", "companyName": "Stripe",
        "absolute_url": "https://boards.greenhouse.io/stripe/jobs/8004223", "content": "Python required."}
    assert verification.verify_discovery(discovery_id, fetcher=response)["status"] == "verified_active"
    first_verified_at = verification.status(discovery_id)["verified_at"]
    assert verification.verify_discovery(discovery_id, fetcher=response)["status"] == "verified_active"
    status = verification.status(discovery_id)
    assert len(status["attempts"]) == 2
    assert status["verified_at"] == first_verified_at or status["verified_at"] >= first_verified_at
    assert all(row["verified_at"] for row in status["attempts"])
