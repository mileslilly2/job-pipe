"""Offline producer fixture checks for structured employment staging."""
import json
from pathlib import Path

import pytest

from jobpipe.core.persistence.database import connect, initialize_schema
from jobpipe.discovery import external_acquisition, structured_employment

FIXTURES = Path(__file__).parent / "fixtures"


def test_producer_fixture_preserves_records_and_resolves_acquisition(tmp_path, monkeypatch):
    """The real producer fixture replays without creating application records."""
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    structured = FIXTURES / "neon-structured-v1"
    acquisition = FIXTURES / "neon-structured-acquisition-v1"
    assert structured_employment.validate_bundle(structured)["counts"] == {"attempts": 12, "records": 8}
    assert not structured_employment.import_bundle(structured)["idempotent_replay"]
    assert structured_employment.integrate()["unresolved"] > 0
    external_acquisition.import_bundle(acquisition)
    result = structured_employment.integrate()
    assert result["integrated"] > 0
    assert result["unsupported"] > 0
    assert structured_employment.import_bundle(structured)["idempotent_replay"]
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM structured_records").fetchone()[0] == 8
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM discovery_public").fetchone()[0] > 0
        records = [json.loads(row[0]) for row in conn.execute("SELECT record_json FROM structured_records")]
        assert all("evidence" in record for record in records)


def test_checksum_failure_does_not_advance_checkpoint(tmp_path, monkeypatch):
    """Corrupted payloads fail before any receipt or cursor is committed."""
    import shutil
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "neon-structured-v1", bundle)
    with (bundle / "records.jsonl").open("ab") as handle:
        handle.write(b"bad\n")
    with pytest.raises(external_acquisition.ExternalAcquisitionError):
        structured_employment.import_bundle(bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM structured_cursors").fetchone()[0] == 0


def test_explicit_destination_remains_unverified():
    """An explicit URL in selected source text carries its evidence without verification."""
    text = "Apply: https://example.org/jobs/123"
    record = {"values": {"description": text}, "evidence": {"description": [
        {"selected": True, "kind": "observed", "normalized": text, "locator": "example"}]},
        "source": {"acquisition_id": "source-id"}}
    result = structured_employment._observed_destination(record)
    assert result["url"] == "https://example.org/jobs/123"
    assert result["status"] == "observed_unverified"
    record["evidence"]["description"][0]["kind"] = "inferred"
    assert structured_employment._observed_destination(record) is None


def _rewrite_structured(bundle, manifest, streams):
    """Rebuild producer-canonical checksums after controlled fixture mutations."""
    import hashlib
    for name, rows in streams.items():
        raw = b"".join((json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii") for row in rows)
        (bundle / f"{name}.jsonl").write_bytes(raw)
        manifest["files"][f"{name}.jsonl"].update(bytes=len(raw), count=len(rows), sha256=hashlib.sha256(raw).hexdigest())
    raw_manifest = (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
    (bundle / "manifest.json").write_bytes(raw_manifest)
    digests = {f"{name}.jsonl": manifest["files"][f"{name}.jsonl"]["sha256"] for name in streams}
    digests["manifest.json"] = hashlib.sha256(raw_manifest).hexdigest()
    (bundle / "checksums.sha256").write_text("".join(f"{digests[name]}  {name}\n" for name in sorted(digests)), encoding="ascii")


def test_independent_cursors_and_conflicting_identity_roll_back(tmp_path, monkeypatch):
    """One conflicting attempt cannot advance either structured checkpoint."""
    import shutil
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    initial = FIXTURES / "neon-structured-v1"
    structured_employment.import_bundle(initial)
    bundle = tmp_path / "next"
    shutil.copytree(initial, bundle)
    manifest = json.loads((bundle / "manifest.json").read_text())
    first = json.loads((bundle / "attempts.jsonl").read_text().splitlines()[0])
    first["cursor"] = 13
    first["data"]["classification"]["grade"] = "uncertain" if first["data"]["classification"]["grade"] != "uncertain" else "indicative"
    manifest["files"]["attempts.jsonl"].update(after=12, next_after=13)
    manifest["files"]["records.jsonl"].update(after=8, next_after=8)
    _rewrite_structured(bundle, manifest, {"attempts": [first], "records": []})
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="conflicting structured identity"):
        structured_employment.import_bundle(bundle)
    with connect(mode="ro") as conn:
        assert dict(conn.execute("SELECT stream,next_after FROM structured_cursors")) == {"attempts": 12, "records": 8}
        assert conn.execute("SELECT count(*) FROM structured_imports").fetchone()[0] == 1
    manifest["files"]["attempts.jsonl"]["next_after"] = 12
    _rewrite_structured(bundle, manifest, {"attempts": [], "records": []})
    assert not structured_employment.import_bundle(bundle)["idempotent_replay"]
    assert structured_employment.import_bundle(bundle)["idempotent_replay"]


def test_invalid_provenance_and_unsupported_schema_are_rejected(tmp_path):
    """Checksummed but inconsistent evidence and unknown schemas fail closed."""
    import shutil
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "neon-structured-v1", bundle)
    manifest = json.loads((bundle / "manifest.json").read_text())
    streams = {name: [json.loads(line) for line in (bundle / f"{name}.jsonl").read_text().splitlines()] for name in ("attempts", "records")}
    record = streams["records"][0]["data"]
    field = next(key for key, values in record["evidence"].items() if any(item["selected"] for item in values))
    next(item for item in record["evidence"][field] if item["selected"])["normalized"] = "conflicting evidence"
    _rewrite_structured(bundle, manifest, streams)
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="provenance"):
        structured_employment.validate_bundle(bundle)
    manifest["schema_version"] = 2
    _rewrite_structured(bundle, manifest, streams)
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="schema"):
        structured_employment.validate_bundle(bundle)


def test_exact_posting_identity_reuses_existing_discovery(tmp_path, monkeypatch):
    """Exact URL observations attach to the prior discovery without tracker writes."""
    from collections import Counter
    from jobpipe.discovery.index import add_observation

    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    bundle = FIXTURES / "neon-structured-v1"
    records = [json.loads(line)["data"] for line in (bundle / "records.jsonl").read_text().splitlines()]
    employment = [r for r in records if r["extractor"]["schema"] == "employment" and r["assessment"] == "individual"]
    occurrences = Counter(r["source"]["acquisition_id"] for r in employment)
    record = next(r for r in employment if occurrences[r["source"]["acquisition_id"]] == 1)
    facts = {"source_url": record["source"]["source_url"], "title": record["values"]["title"], "company": record["values"]["employer"]}
    with connect() as conn:
        prior, _ = add_observation(conn, facts, source_type="canonical_import", source_id="manual:test", document_id="existing")
    external_acquisition.import_bundle(FIXTURES / "neon-structured-acquisition-v1")
    structured_employment.import_bundle(bundle)
    structured_employment.integrate()
    with connect(mode="ro") as conn:
        linked = conn.execute("SELECT discovery_id FROM structured_records WHERE id=?", (record["id"],)).fetchone()[0]
        assert linked == prior
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 0


def test_content_review_is_distinct_from_schema_and_availability(tmp_path, monkeypatch):
    """A sourced content review is append-only and replay safe."""
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    structured_employment.import_bundle(FIXTURES / "neon-structured-v1")
    page = structured_employment.inspect(limit=100)
    item = next(row for row in page["records"] if row["record"]["extractor"]["schema"] == "employment")
    args = (item["crawl_id"], item["id"], "confirmed_individual", "fixture review")
    assert not structured_employment.record_review(*args)["idempotent_replay"]
    assert structured_employment.record_review(*args)["idempotent_replay"]
    structured_employment.record_review(item["crawl_id"], item["id"], "needs_validation", "correction")
    reviewed = structured_employment.inspect(record_id=item["id"])["records"][0]
    assert reviewed["content_review"]["status"] == "needs_validation"
    assert reviewed["record"]["validation"] == item["record"]["validation"]
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM structured_reviews").fetchone()[0] == 2


def test_later_authoritative_posting_reuses_structured_discovery(tmp_path, monkeypatch):
    """A missing application destination does not hide the observed posting URL."""
    from jobpipe.discovery.index import add_observation

    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    facts = {"source_url": "https://example.org/jobs/123", "title": "Engineer", "company": "Example", "application_destination_unknown": True}
    with connect() as conn:
        first, _ = add_observation(conn, facts, source_type="external_structured", source_id="neon:test", document_id="one")
        later, _ = add_observation(conn, {**facts, "provider": "greenhouse", "external_id": "123"}, source_type="canonical_import", source_id="provider:test", document_id="two")
        assert later == first
        assert conn.execute("SELECT source_url FROM job_observations WHERE document_id='one'").fetchone()[0] == facts["source_url"]


def test_shared_source_url_does_not_identify_individual_positions(tmp_path, monkeypatch):
    """Later provider observations do not collapse records from a multi-job page."""
    from jobpipe.discovery.index import add_observation

    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    common = {"source_url": "https://example.org/jobs/list", "company": "Example", "posting_url_identity_safe": False}
    with connect() as conn:
        first, _ = add_observation(conn, {**common, "title": "Analyst"}, source_type="external_structured", source_id="neon:test", document_id="one", use_url_identity=False)
        second, _ = add_observation(conn, {**common, "title": "Engineer"}, source_type="external_structured", source_id="neon:test", document_id="two", use_url_identity=False)
        later, _ = add_observation(conn, {"source_url": common["source_url"], "company": "Example", "title": "Engineer", "provider": "greenhouse", "external_id": "123"}, source_type="canonical_import", source_id="provider:test", document_id="three")
        assert len({first, second, later}) == 3


def test_acquisition_reference_conflict_rolls_back_import(tmp_path, monkeypatch):
    """A checksummed record with conflicting acquisition metadata never commits."""
    import shutil
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    external_acquisition.import_bundle(FIXTURES / "neon-structured-acquisition-v1")
    bundle = tmp_path / "bundle"
    shutil.copytree(FIXTURES / "neon-structured-v1", bundle)
    manifest = json.loads((bundle / "manifest.json").read_text())
    streams = {name: [json.loads(line) for line in (bundle / f"{name}.jsonl").read_text().splitlines()] for name in ("attempts", "records")}
    record = streams["records"][0]["data"]
    attempt = next(row["data"] for row in streams["attempts"] if row["data"]["id"] == record["extraction_id"])
    record["source"]["source_url"] = "https://example.org/conflicting"
    attempt["source"]["source_url"] = "https://example.org/conflicting"
    _rewrite_structured(bundle, manifest, streams)
    assert structured_employment.validate_bundle(bundle)["valid"]
    with pytest.raises(external_acquisition.ExternalAcquisitionError, match="acquisition reference conflicts"):
        structured_employment.import_bundle(bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM structured_records").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM structured_cursors").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM external_acquisition_documents").fetchone()[0] > 0


def test_existing_fit_assessment_keeps_unverified_posting_provisional(initialized_workspace):
    """The canonical scorer can assess indexed data without asserting open status."""
    external_acquisition.import_bundle(FIXTURES / "neon-structured-acquisition-v1")
    structured_employment.import_bundle(FIXTURES / "neon-structured-v1")
    structured_employment.integrate()
    with connect(mode="ro") as conn:
        did = conn.execute("SELECT discovery_id FROM structured_records WHERE discovery_id IS NOT NULL LIMIT 1").fetchone()[0]
    result = structured_employment.assess(did)
    assert result["fit"]["method"] == "canonical_jobpipe_scorer"
    assert 0 <= result["fit"]["score"] <= 100
    assert result["verification_required"] is True
    assert result["eligibility"]["status"] in {"needs_review", "ineligible"}


def test_new_extractor_version_appends_observation_history(tmp_path, monkeypatch):
    """Reprocessing creates new producer identities without erasing prior records."""
    import shutil
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
    initial = FIXTURES / "neon-structured-v1"
    structured_employment.import_bundle(initial)
    bundle = tmp_path / "next"
    shutil.copytree(initial, bundle)
    manifest = json.loads((bundle / "manifest.json").read_text())
    records = [json.loads(line) for line in (bundle / "records.jsonl").read_text().splitlines()]
    attempts = [json.loads(line) for line in (bundle / "attempts.jsonl").read_text().splitlines()]
    record = records[0]
    attempt = next(row for row in attempts if row["data"]["id"] == record["data"]["extraction_id"])
    attempt["cursor"] = 13
    record["cursor"] = 9
    for data in (attempt["data"], record["data"]):
        data["extractor"]["version"] = "1.0.1"
    data = attempt["data"]
    extractor, source = data["extractor"], data["source"]
    new_id = structured_employment._identity("extraction-v1", source["acquisition_id"], extractor["id"], extractor["version"], extractor["schema"], extractor["schema_version"], data["config_hash"], data["revision"])
    attempt["data"]["id"] = new_id
    record["data"]["extraction_id"] = new_id
    record["data"]["id"] = structured_employment._identity("structured-record-v1", new_id, record["data"]["locator"])
    manifest["files"]["attempts.jsonl"].update(after=12, next_after=13)
    manifest["files"]["records.jsonl"].update(after=8, next_after=9)
    _rewrite_structured(bundle, manifest, {"attempts": [attempt], "records": [record]})
    assert structured_employment.import_bundle(bundle)["inserted"] == {"attempts": 1, "records": 1}
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM structured_records").fetchone()[0] == 9
        assert conn.execute("SELECT count(*) FROM structured_attempts").fetchone()[0] == 13


def test_experience_shortfall_is_not_mislabeled_hard_ineligibility(monkeypatch):
    """Competitive shortfalls remain reviewable while preserving canonical evidence."""
    from types import SimpleNamespace
    import jobpipe.assessment.context as context
    import jobpipe.assessment.eligibility as eligibility
    import jobpipe.assessment.learning as learning
    import jobpipe.assessment.score as score
    import jobpipe.discovery.index as index

    monkeypatch.setattr(index, "get_discovery", lambda *a, **k: {"title": "Engineer", "company": "Example"})
    monkeypatch.setattr(context, "selected_profile", lambda: object())
    monkeypatch.setattr(eligibility, "load_applicant", lambda: (object(), {}))
    monkeypatch.setattr(eligibility, "assess_eligibility", lambda *a: SimpleNamespace(model_dump=lambda: {
        "status": "ineligible", "checks": {"experience": {"status": "ineligible", "concerns": ["Below experience threshold"]}},
        "recommended_next_action": "Exclude"}))
    monkeypatch.setattr(learning, "load_learned_weights", lambda: {})
    monkeypatch.setattr(score, "score_job_fit_v1", lambda *a, **k: (55, []))
    result = structured_employment.assess(1)
    assert result["eligibility"]["canonical_status"] == "ineligible"
    assert result["eligibility"]["status"] == "needs_review"
    assert result["eligibility"]["hard_exclusion_checks"] == []


def test_verified_work_authorization_conflict_remains_ineligible(monkeypatch):
    """An explicit work-authorization exclusion remains a hard restriction."""
    from types import SimpleNamespace
    import jobpipe.assessment.context as context
    import jobpipe.assessment.eligibility as eligibility
    import jobpipe.assessment.learning as learning
    import jobpipe.assessment.score as score
    import jobpipe.discovery.index as index

    monkeypatch.setattr(index, "get_discovery", lambda *a, **k: {"title": "Engineer", "company": "Example"})
    monkeypatch.setattr(context, "selected_profile", lambda: object())
    monkeypatch.setattr(eligibility, "load_applicant", lambda: (object(), {}))
    monkeypatch.setattr(eligibility, "assess_eligibility", lambda *a: SimpleNamespace(model_dump=lambda: {
        "status": "ineligible", "checks": {"work_authorization": {"status": "ineligible", "concerns": ["Verified conflict"]}},
        "recommended_next_action": "Exclude"}))
    monkeypatch.setattr(learning, "load_learned_weights", lambda: {})
    monkeypatch.setattr(score, "score_job_fit_v1", lambda *a, **k: (55, []))
    result = structured_employment.assess(1)
    assert result["eligibility"]["status"] == "ineligible"
    assert result["eligibility"]["hard_exclusion_checks"] == ["work_authorization"]


def test_v061_migration_preserves_existing_tracker_and_followup(tmp_path, monkeypatch):
    """The additive structured migration keeps prior tracker history unchanged."""
    from jobpipe.core.persistence.schema import SCHEMA, APPLICATION_EXECUTION_SCHEMA, WORKFLOW_SCHEMA, EXTERNAL_ACQUISITION_SCHEMA

    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        conn.executescript(SCHEMA + APPLICATION_EXECUTION_SCHEMA + WORKFLOW_SCHEMA + EXTERNAL_ACQUISITION_SCHEMA)
        conn.execute("INSERT INTO jobs(provider,external_id,title,company,discovered_at,created_at,updated_at) VALUES('manual','existing','Engineer','Example','2026-01-01','2026-01-01','2026-01-01')")
        job_id = conn.execute("SELECT id FROM jobs WHERE external_id='existing'").fetchone()[0]
        conn.execute("INSERT INTO applications(job_id,status,notes,followup_at,created_at,updated_at) VALUES(?,'applied','Keep this note','2026-02-01','2026-01-01','2026-01-01')", (job_id,))
        conn.commit()
    with connect() as conn:
        initialize_schema(conn)
        row = conn.execute("SELECT status,notes,followup_at FROM applications WHERE job_id=?", (job_id,)).fetchone()
        assert tuple(row) == ("applied", "Keep this note", "2026-02-01")
        assert conn.execute("SELECT count(*) FROM structured_records").fetchone()[0] == 0


def test_similar_titles_are_flagged_without_merging(tmp_path, monkeypatch):
    """An employer and title alone do not establish a shared posting identity."""
    from jobpipe.discovery.index import add_observation
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
        first, _ = add_observation(conn, {"title": "Engineer", "company": "Example", "source_url": "https://example.org/jobs/1"}, source_type="external_structured", source_id="neon:test", document_id="one")
        second, _ = add_observation(conn, {"title": "Engineer", "company": "Example", "source_url": "https://example.org/jobs/2"}, source_type="external_structured", source_id="neon:test", document_id="two")
        assert first != second
        duplicate = conn.execute("SELECT evidence FROM discovery_duplicates WHERE left_id=? AND right_id=?", tuple(sorted((first, second)))).fetchone()
        assert duplicate and "unconfirmed" in duplicate[0]


def test_python_engineer_titles_override_incidental_description_roles():
    """Python engineering titles remain searchable even with sales or UI prose."""
    from jobpipe.assessment.classification import classify_job
    for title, text in (("Python Engineer", "Work on frontend interfaces."),
                        ("Agentic Python Engineer", "Build sales agents."),
                        ("Python Developer", "Support marketing and sales.")):
        result = classify_job({"title": title, "description": text})
        assert result.primary_role_family == "software_engineering"


def test_observed_application_email_is_not_a_url():
    """Explicit email directions retain source evidence without a fabricated URL."""
    text = "To apply, email your resume to careers@example.org with the role in the subject."
    record = {"values": {"description": text}, "evidence": {"description": [
        {"selected": True, "kind": "observed", "normalized": text, "locator": "example"}]},
        "source": {"acquisition_id": "source-id"}}
    result = structured_employment._observed_destination(record)
    assert result["email"] == "careers@example.org"
    assert result["kind"] == "email" and "url" not in result
    assert result["status"] == "observed_unverified"


def test_unverified_application_url_does_not_merge_distinct_postings(tmp_path, monkeypatch):
    """A shared unverified form is evidence, never a strong posting identity."""
    from jobpipe.discovery.index import add_observation
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
        one, _ = add_observation(conn, {"title": "Analyst", "company": "Example", "source_url": "https://example.org/jobs/1", "apply_url": "https://example.org/form/shared"}, source_type="external_structured", source_id="neon:test", document_id="one")
        two, _ = add_observation(conn, {"title": "Engineer", "company": "Example", "source_url": "https://example.org/jobs/2", "apply_url": "https://example.org/form/shared"}, source_type="external_structured", source_id="neon:test", document_id="two")
        assert one != two
        assert conn.execute("SELECT 1 FROM discovery_identities WHERE kind='posting_url' AND value='https://example.org/form/shared'").fetchone() is None


@pytest.mark.parametrize(("label", "expected"), [("Remote, Worldwide", True), ("TELECOMMUTE", True), ("Remote / Hybrid", None), ("Not remote", None), ("Not fully remote", None), ("Remote not available", None), ("onsite", False)])
def test_remote_evidence_does_not_turn_ambiguous_text_into_a_pass(label, expected):
    """Negated or mixed workplace language is not an explicit remote claim."""
    record = {"values": {"remote_work": label}, "evidence": {"remote_work": [
        {"selected": True, "kind": "observed", "warning": None}]}}
    assert structured_employment._remote_flag(record) is expected


def test_newer_unknown_remote_evidence_does_not_inherit_old_true(tmp_path, monkeypatch):
    """A later ambiguous observation keeps earlier remote evidence historical."""
    from jobpipe.discovery.index import add_observation
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)
        common = {"source_url": "https://example.org/jobs/123", "title": "Engineer", "company": "Example"}
        first, _ = add_observation(conn, {**common, "remote": True}, source_type="external_structured", source_id="neon:test", document_id="one")
        second, _ = add_observation(conn, {**common, "remote_type": "Remote / Hybrid", "remote_evidence_unknown": True}, source_type="external_structured", source_id="neon:test", document_id="two")
        assert first == second
        payload = json.loads(conn.execute("SELECT payload FROM discovery_public WHERE discovery_id=?", (first,)).fetchone()[0])
        assert payload["remote"] is None


def test_observed_contact_does_not_convert_posting_url_into_application_url():
    """An observed contact and an unknown producer URL remain distinct facts."""
    from jobpipe.discovery.index import best_application_url
    facts = {"source_url": "https://example.org/jobs/123", "application_url_unknown": True,
             "application_destination_unknown": False, "application_destination_status": "observed_unverified"}
    assert best_application_url(facts) is None
    assert best_application_url({"source_url": facts["source_url"]}) == facts["source_url"]


def test_unknown_independent_destination_preserves_existing_application_url(initialized_workspace):
    """Explicit unknown routes do not replace a matched canonical application destination."""
    from jobpipe.discovery.index import insert_job
    with connect() as conn:
        existing = insert_job({"provider": "manual", "external_id": "existing-role",
            "source_url": "https://example.org/jobs/123", "apply_url": "https://apply.example.org/role/123",
            "title": "Engineer", "company": "Example", "status": "saved"}, connection=conn)
        imported = insert_job({"provider": "manual", "external_id": "neon:campaign:record",
            "source_url": "https://example.org/jobs/123", "apply_url": "",
            "application_url_unknown": True, "title": "Engineer", "company": "Example",
            "status": "saved"}, connection=conn)
        assert imported == existing
        assert conn.execute("SELECT apply_url FROM jobs WHERE id=?", (existing,)).fetchone()[0] == "https://apply.example.org/role/123"


def test_shortlist_uses_review_url_without_inventing_application_url(initialized_workspace):
    """A posting-only observation can enter manual review without becoming an application."""
    from jobpipe.discovery.index import add_observation, search
    with connect() as conn:
        candidate, _ = add_observation(conn, {"company": "Example", "title": "Engineer",
            "source_url": "https://example.org/jobs/1", "review_url": "https://example.org/jobs/1",
            "application_url_unknown": True, "application_destination_unknown": True},
            source_type="external_structured", source_id="neon:test", document_id="one")
    result = search(company="Example", shortlist=True, limit=100)
    found = next(row for row in result["items"] if row["discovery_id"] == candidate)
    assert found["review_url"] == "https://example.org/jobs/1"
    assert found.get("application_url") is None
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 0
