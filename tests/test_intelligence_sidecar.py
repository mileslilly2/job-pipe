"""Offline contract and transaction checks for the v1 intelligence sidecar."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from jobpipe.core.persistence.database import connect, initialize_schema
from jobpipe.core.errors import ServiceError
from jobpipe.discovery import external_acquisition, intelligence, opportunities, structured_employment
from jobpipe.discovery import independent_verification
from jobpipe.use_cases.initialize import init_database
from jobpipe.use_cases.services import validate_database

FIXTURES = Path(__file__).parent / "fixtures"


def test_schema_validation_requires_v063_intelligence_tables(tmp_path, monkeypatch):
    """Read-only adapter validation detects a missing v0.6.3 sidecar table."""
    monkeypatch.chdir(tmp_path)
    init_database()
    validate_database()
    with connect() as conn:
        conn.execute("DROP TABLE intelligence_imports")
        conn.commit()
    with pytest.raises(ServiceError, match="schema is incomplete or outdated"):
        validate_database()


def _observation(record: dict, identity: str, observed_at: str) -> dict:
    """Build the smallest schema-valid observation tied to one structured record."""
    source = record["source"]
    return {
        "contract": "neon-document-intelligence", "schema_version": 1,
        "intelligence_version": "1.0.0", "id": hashlib.sha256(json.dumps(
            ("document-intelligence-v1", record["id"], "1.0.0", identity), sort_keys=True,
            separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest(),
        "record_id": record["id"], "source": source,
        "extractor": {"id": "employment", "version": "1.0.0", "schema": "employment", "schema_version": 1},
        "observed_at": observed_at, "revision": identity,
        "application_destinations": [{"type": "application_form", "url": "https://jobs.example/apply/1",
            "email": None, "label": "Apply", "preferred": True, "preference_reason": "explicit form",
            "functionality_verified": False, "evidence": {"mechanism": "semantic-html", "locator": "/form", "original": "Apply"}}],
        "temporal": {"publication": [], "updated": [], "deadline": [], "expiration": [],
                     "closure": [], "rolling_application": False},
        "geography": {"workplace_location": None, "remote_arrangement": "unknown", "permitted_locations": [],
                      "excluded_locations": [], "timezone_restrictions": [], "work_authorization": [],
                      "relocation": [], "travel": [], "evidence": []},
        "availability": {"status": "accessible_unknown", "observed_at": observed_at,
                         "source_observed_at": None, "evidence": [], "application_destination_present": True},
        "consistency": {"consistent": True, "flags": []},
        "quality": {"required_fields": {"present": 1, "total": 1, "missing": []},
            "optional_fields": {"present": 0, "total": 0, "unknown": []},
            "application_destinations": {"present": True, "candidate_count": 1, "application_url_field_present": False},
            "temporal_information": {"kinds_present": 0, "kinds_total": 4, "rolling_language": False},
            "geographic_information": {"signals_present": 0, "remote_arrangement": "unknown"},
            "availability_evidence": {"status": "accessible_unknown", "evidence_count": 0},
            "internal_consistency": {"consistent": True, "flag_count": 0},
            "provenance": {"fields_with_selected_evidence": 0, "nonnull_fields": 0, "complete": False},
            "conflicting_observations": {"count": 0, "present": False}},
        "diagnostics": [],
    }


def _bundle(root: Path, crawl: str, records: list[dict], after: int = 0) -> Path:
    """Write a producer-canonical sidecar slice with exact hashes and cursors."""

    root.mkdir()
    rows = [{"cursor": after + index + 1, "data": observation} for index, observation in enumerate(records)]
    raw = b"".join((json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii") for row in rows)
    (root / "observations.jsonl").write_bytes(raw)
    manifest = {"contract": "neon-document-intelligence-export", "schema_version": 1,
        "producer": "neon-crawler", "producer_version": "0.4.0", "crawl_id": crawl,
        "crawl_created_at": "2026-12-24T12:00:00.000000+00:00", "created_at": "2026-12-24T12:01:00.000000+00:00",
        "limit": 500, "files": {"observations.jsonl": {"bytes": len(raw), "count": len(rows),
            "sha256": hashlib.sha256(raw).hexdigest(), "after": after, "next_after": after + len(rows)}}}
    raw_manifest = (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
    (root / "manifest.json").write_bytes(raw_manifest)
    sums = {"manifest.json": hashlib.sha256(raw_manifest).hexdigest(), "observations.jsonl": hashlib.sha256(raw).hexdigest()}
    (root / "checksums.sha256").write_text("".join(f"{sums[name]}  {name}\n" for name in sorted(sums)), encoding="ascii")
    return root


def _dependencies(tmp_path: Path) -> tuple[dict, str]:
    """Install disposable acquisition and structured fixtures and return a record."""
    import os
    os.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    external_acquisition.import_bundle(FIXTURES / "neon-structured-acquisition-v1")
    structured_employment.import_bundle(FIXTURES / "neon-structured-v1")
    rows = [json.loads(line)["data"] for line in (FIXTURES / "neon-structured-v1" / "records.jsonl").read_text().splitlines()]
    return rows[0], rows[0]["source"]["crawl_id"]


def test_sidecar_validation_replay_current_projection_and_dependencies(tmp_path, monkeypatch):
    """A valid import is atomic, replay-safe, and keeps historical rows."""
    monkeypatch.chdir(tmp_path)
    record, crawl = _dependencies(tmp_path)
    first = _observation(record, "revision-one", "2026-12-25T12:02:00+00:00")
    second = _observation(record, "revision-two", "2026-12-24T12:02:00+00:00")
    first_bundle = _bundle(tmp_path / "first", crawl, [first])
    next_bundle = _bundle(tmp_path / "next", crawl, [second], after=1)
    assert intelligence.validate_bundle(first_bundle)["count"] == 1
    assert intelligence.import_bundle(first_bundle)["inserted"] == 1
    assert intelligence.import_bundle(first_bundle)["idempotent_replay"] is True
    assert intelligence.import_bundle(next_bundle)["inserted"] == 1
    view = intelligence.inspect(crawl, record["id"])
    assert len(view["observations"]) == 2
    assert view["current"][0]["observation"]["id"] == first["id"]
    assert view["current"][0]["observation"]["application_destinations"][0]["functionality_verified"] is False
    queue = opportunities.review_queue(limit=50)
    assert queue["total"] == sum(row["extractor"]["schema"] == "employment" for row in
        (json.loads(line)["data"] for line in (FIXTURES / "neon-structured-v1" / "records.jsonl").read_text().splitlines()))
    assert next(item for item in queue["items"] if item["record_id"] == record["id"])["classification"] == "promising_requires_verification"
    review = intelligence.review_destination(crawl, record["id"], first["id"], 0,
                                             "verified_application_route", "fixture-specific form")
    assert review["external_action_performed"] is False
    queue = opportunities.review_queue(limit=50)
    assert next(item for item in queue["items"] if item["record_id"] == record["id"])["classification"] == "promising_requires_verification"
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT next_after FROM intelligence_cursors WHERE crawl_id=?", (crawl,)).fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 0


def test_independent_preparation_is_explicit_and_keeps_unknown_route(tmp_path, monkeypatch, runner):
    """Import creates no tracker row; explicit preparation keeps the posting URL separate."""
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(__import__("jobpipe.cli", fromlist=["app"]).app, ["init"]).exit_code == 0
    record, crawl = _dependencies(tmp_path)
    assert structured_employment.integrate()["integrated"] > 0
    observation = _observation(record, "revision-one", "2026-12-24T12:02:00+00:00")
    bundle = _bundle(tmp_path / "sidecar", crawl, [observation])
    intelligence.import_bundle(bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 0
    prepared = opportunities.prepare_independent(crawl, record["id"])
    assert prepared["application_destination_status"] == "requires_destination_review"
    assert prepared["application_url"] is None and prepared["submission_performed"] is False
    with connect(mode="ro") as conn:
        job = conn.execute("SELECT source_url,apply_url FROM jobs WHERE id=?", (prepared["job_id"],)).fetchone()
        tracker = conn.execute("SELECT status FROM applications WHERE job_id=?", (prepared["job_id"],)).fetchone()
        assert job["source_url"].startswith("https://") and job["apply_url"] in {None, ""}
        assert tracker["status"] == "saved"


def test_sidecar_rejects_corruption_unsupported_version_and_missing_dependencies(tmp_path, monkeypatch):
    """Invalid inputs and absent dependencies never create a receipt or cursor."""
    monkeypatch.chdir(tmp_path)
    record, crawl = _dependencies(tmp_path)
    bundle = _bundle(tmp_path / "bundle", crawl, [_observation(record, "revision-one", "2026-12-24T12:02:00+00:00")])
    # A second clean database illustrates that a valid export alone is insufficient.
    other = tmp_path / "other"
    other.mkdir()
    import os
    os.chdir(other)
    with connect() as conn:
        initialize_schema(conn)
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="dependency missing"):
        intelligence.import_bundle(bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM intelligence_cursors").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM intelligence_imports").fetchone()[0] == 0
    raw = (bundle / "observations.jsonl").read_bytes()
    (bundle / "observations.jsonl").write_bytes(raw.replace(b'"label":"Apply"', b'"label":"Apply!"'))
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="inventory mismatch"):
        intelligence.validate_bundle(bundle)
    (bundle / "observations.jsonl").write_bytes(raw)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["schema_version"] = 2
    (bundle / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="unsupported"):
        intelligence.validate_bundle(bundle)


def test_temporal_and_geographic_projection_preserves_unknowns():
    """Expired deadlines and explicit WV restrictions classify independently."""
    observation = {
        "availability": {"status": "accessible_unknown"},
        "temporal": {"deadline": [{"normalized_date": "2026-01-01"}], "expiration": [], "closure": []},
        "geography": {"remote_arrangement": "country_restricted_remote",
                      "permitted_locations": [{"value": "United States"}], "excluded_locations": [],
                      "timezone_restrictions": [], "work_authorization": []},
        "application_destinations": [],
    }
    result = opportunities.classify_observation(observation, today=__import__("datetime").date(2026, 12, 25))
    assert result["classification"] == "explicitly_expired"
    assert result["geographic_eligibility"] == "eligibility_uncertain"
    observation["temporal"]["deadline"] = []
    observation["geography"]["excluded_locations"] = [{"value": "WV", "original": "West Virginia"}]
    assert opportunities.classify_observation(observation, today=__import__("datetime").date(2026, 12, 25))["classification"] == "explicitly_ineligible"


def test_geography_requires_state_evidence_and_keeps_authorization_review_separate():
    """A named US workplace cannot prove WV eligibility; explicit WV can."""
    classify = opportunities._geographic_status
    status, evidence = classify({"workplace_location": "United States"})
    assert status == "eligibility_uncertain"
    assert evidence == ["No explicit West Virginia work-location evidence"]
    status, evidence = classify({"workplace_location": "Morgantown, WV"})
    assert status == "eligible_geography_evidence"
    assert "West Virginia workplace is explicitly stated" in evidence
    observation = {
        "availability": {"status": "accessible_unknown"},
        "temporal": {"deadline": [], "expiration": [], "closure": []},
        "geography": {"work_authorization": [{"value": "authorized to work in US"}]},
        "application_destinations": [],
    }
    result = opportunities.classify_observation(observation, today=__import__("datetime").date(2026, 12, 25))
    assert result["classification"] == "promising_requires_verification"
    assert result["geographic_eligibility"] == "eligibility_uncertain"
    assert result["work_authorization_requirements"] == [{"value": "authorized to work in US"}]


def test_sidecar_missing_acquisition_dependency_and_conflicting_identity_roll_back(tmp_path, monkeypatch):
    """Missing source references and changed bytes for one ID never advance its cursor."""
    monkeypatch.chdir(tmp_path)
    record, crawl = _dependencies(tmp_path)
    first = _observation(record, "revision-one", "2026-12-24T12:02:00+00:00")
    first_bundle = _bundle(tmp_path / "first", crawl, [first])
    with connect() as conn:
        conn.execute("DELETE FROM external_acquisition_documents WHERE crawl_id=? AND id=?",
                     (crawl, record["source"]["acquisition_id"]))
        conn.commit()
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="acquisition attempt"):
        intelligence.import_bundle(first_bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM intelligence_observations").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM intelligence_cursors").fetchone()[0] == 0

    # Rebuild a fresh dependency workspace, then change bytes while retaining the producer ID.
    clean = tmp_path / "clean"
    clean.mkdir()
    monkeypatch.chdir(clean)
    record, crawl = _dependencies(clean)
    first = _observation(record, "revision-one", "2026-12-24T12:02:00+00:00")
    first_bundle = _bundle(clean / "first", crawl, [first])
    assert intelligence.import_bundle(first_bundle)["inserted"] == 1
    conflict = json.loads(json.dumps(first))
    conflict["application_destinations"][0]["label"] = "Changed label under same immutable ID"
    conflict_bundle = _bundle(clean / "conflict", crawl, [conflict], after=1)
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="conflicting intelligence observation"):
        intelligence.import_bundle(conflict_bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT next_after FROM intelligence_cursors WHERE crawl_id=?", (crawl,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM intelligence_imports").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM intelligence_observations").fetchone()[0] == 1


def test_independent_verification_is_bounded_and_persists_only_status(tmp_path, monkeypatch):
    """Mocked explicit status text is classified without retaining response content."""
    import io
    import socket

    monkeypatch.chdir(tmp_path)
    record, crawl = _dependencies(tmp_path)
    class Response(io.BytesIO):
        status = 200
        headers = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}
        def __enter__(self): return self
        def __exit__(self, *_): self.close()
    class PinnedConnection:
        def __init__(self, host, address, port, timeout):
            assert host == "fixture.example" and address == "8.8.8.8"
            assert timeout == independent_verification.REQUEST_TIMEOUT_SECONDS
        def request(self, method, path, headers):
            assert method == "GET" and path.startswith("/") and headers["Host"] == "fixture.example"
        def getresponse(self):
            return Response(b"<p>We are currently accepting applications until February 1.</p>")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))])
    monkeypatch.setattr(independent_verification, "_PinnedHTTPSConnection", PinnedConnection)
    result = independent_verification.verify_record(crawl, record["id"])
    assert result["status"] == "confirmed_open"
    assert result["cache_no_store"] is True
    assert result["bytes_read"] < 1024
    history = independent_verification.history(crawl, record["id"])
    assert "status_text_retained" not in history["attempts"][0]["evidence"]
    with connect(mode="ro") as conn:
        stored = conn.execute("SELECT evidence_json FROM independent_verification_attempts").fetchone()[0]
        assert "currently accepting" not in stored


def test_verification_rejects_private_addresses_and_cross_origin_redirects(monkeypatch):
    """Network safety fails closed before private sockets or redirect hops."""
    import io
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="non-public"):
        independent_verification._public_http_url("https://example.com/jobs/1")

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))])
    class Redirect(io.BytesIO):
        status = 302
        headers = {"Location": "https://other.example/jobs/1"}
        def __enter__(self): return self
        def __exit__(self, *_): self.close()
    class RedirectConnection:
        def __init__(self, *_args, **_kwargs): pass
        def request(self, *_args, **_kwargs): pass
        def getresponse(self): return Redirect(b"")
    monkeypatch.setattr(independent_verification, "_PinnedHTTPSConnection", RedirectConnection)
    outcome, transferred = independent_verification._request("https://example.com/jobs/1")
    assert outcome["status"] == "verification_blocked"
    assert outcome["reason"] == "cross_origin_redirect" and transferred == 0


def test_opportunity_projection_reads_fresh_authoritative_ats_verification(tmp_path, monkeypatch):
    """Existing authoritative ATS evidence contributes without an HTTP fallback."""
    from datetime import datetime, timedelta, timezone

    monkeypatch.chdir(tmp_path)
    record, crawl = _dependencies(tmp_path)
    structured_employment.integrate()
    discovery_id = next(item["discovery_id"] for item in structured_employment.inspect(limit=100)["records"]
                        if item["id"] == record["id"])
    observation = _observation(record, "revision-one", "2026-12-24T12:02:00+00:00")
    intelligence.import_bundle(_bundle(tmp_path / "sidecar", crawl, [observation]))
    now = datetime.now(timezone.utc)
    with connect() as conn:
        conn.execute("""INSERT INTO discovery_verification_attempts
            (discovery_id,attempted_at,status,candidate_sources_json,authoritative_source_json,
             evidence_json,error_code,stale_after,verified_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (discovery_id, now.isoformat(), "verified_active", "[]",
            json.dumps({"provider": "greenhouse"}), "{}", None,
            (now + timedelta(days=7)).isoformat(), now.isoformat()))
        conn.commit()
    item = next(item for item in opportunities.review_queue(limit=100)["items"]
                if item["record_id"] == record["id"])
    assert item["verification_status"] == "confirmed_open"
    assert item["verification_fresh"] is True
    assert item["verification_sources"][0]["mechanism"] == "authoritative_ats"
    with connect() as conn:
        conn.execute("""INSERT INTO independent_verification_attempts
            (crawl_id,record_id,attempted_at,verified_at,source_url,status,mechanism,evidence_json,
             reason,response_status,bytes_read)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (crawl, record["id"], now.isoformat(), now.isoformat(),
            record["source"]["source_url"], "confirmed_closed", "bounded_same_origin_http_get",
            json.dumps({"reason": "explicit_closed_language"}), "explicit_closed_language", 200, 120))
        conn.commit()
    conflicted = next(item for item in opportunities.review_queue(limit=100)["items"]
                      if item["record_id"] == record["id"])
    assert conflicted["verification_status"] == "conflicting_evidence"
    assert conflicted["classification"] == "insufficient_evidence"
