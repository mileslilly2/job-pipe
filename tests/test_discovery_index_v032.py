from jobpipe import db
from jobpipe.discovery_index import add_observation, get_discovery, get_evidence, promote, reindex, search


def test_backfill_and_private_fts_isolation(initialized_workspace):
    job = db.insert_job({"provider": "greenhouse", "external_id": "7", "title": "Python Engineer", "company": "Example", "apply_url": "https://example.invalid/jobs/7"})
    row = search(query="Python")["items"][0]
    assert row["canonical_job_id"] == job
    with db.connect(mode="rw") as conn:
        ident, _ = add_observation(conn, {"provider": "greenhouse", "external_id": "7", "title": "Python Engineer", "company": "Example", "description": "Authoritative description", "apply_url": "https://example.invalid/jobs/7"}, source_type="greenhouse", source_id="greenhouse:example", document_id="7", authoritative=True, outcome="rejected", reasons=["senior"], canonical_job_id=job)
        add_observation(conn, {"title": "Python Engineer", "company": "Example", "description": "secretuniqueword", "apply_url": "https://example.invalid/jobs/7?utm_source=email"}, source_type="gmail", source_id="gmail:alert", document_id="message:0", private=True)
    assert search(query="secretuniqueword")["total"] == 0
    assert search(query="secretuniqueword", include_private=True)["total"] == 1
    assert get_discovery(ident, include_private=True)["description"] == "Authoritative description"
    assert get_discovery(ident)["filter_outcome"] == "rejected"
    assert len(get_evidence(ident)["items"]) == 2
    assert len(get_evidence(ident, include_private=True)["items"]) == 3
    assert promote(ident)["job_id"] == job
    assert reindex() == {"status": "ok"}
    assert search(query='"Python Engineer"')["total"] == 1


def test_rejected_indexed_without_application(initialized_workspace):
    with db.connect(mode="rw") as conn:
        ident, created = add_observation(conn, {"provider": "lever", "external_id": "xyz", "title": "Senior Python Engineer", "company": "Example", "apply_url": "https://example.invalid/xyz"}, source_type="lever", source_id="lever:example", document_id="xyz", authoritative=True, outcome="rejected", reasons=["seniority"])
        assert created
        _, created = add_observation(conn, {"provider": "lever", "external_id": "xyz", "title": "Senior Python Engineer", "company": "Example", "apply_url": "https://example.invalid/xyz"}, source_type="lever", source_id="lever:example", document_id="xyz", authoritative=True, outcome="rejected", reasons=["seniority"])
        assert not created
    assert search(query="Python", filter_outcome="rejected")["total"] == 1
    assert db.fetch_one("SELECT count(*) FROM applications")[0] == 0
    assert promote(ident)["created"]
    assert db.fetch_one("SELECT status FROM applications")[0] == "saved"


def test_promotion_rejects_non_http_application_link(initialized_workspace):
    import pytest
    from jobpipe.services import ServiceError
    with db.connect(mode="rw") as conn:
        ident, _ = add_observation(conn, {"provider": "lever", "external_id": "x", "title": "Developer", "company": "Acme", "apply_url": "javascript:alert(1)"}, source_type="lever", source_id="lever:acme", document_id="x", authoritative=True)
    with pytest.raises(ServiceError, match="application URL"):
        promote(ident)
    assert db.fetch_one("SELECT count(*) FROM applications")[0] == 0


def test_email_first_merges_only_when_ats_confirms_url(initialized_workspace):
    with db.connect(mode="rw") as conn:
        email_id, _ = add_observation(conn, {"title": "Python Engineer", "source_url": "https://example.invalid/jobs/7?utm_source=email"}, source_type="gmail", source_id="gmail:alert", document_id="mail:0", private=True, observed_at="2020-01-01T00:00:00+00:00")
    job = db.insert_job({"provider": "greenhouse", "external_id": "7", "title": "Python Engineer", "company": "Acme", "apply_url": "https://example.invalid/jobs/7", "discovered_at": "2021-01-01T00:00:00+00:00"})
    with db.connect(mode="rw") as conn:
        ats_id, _ = add_observation(conn, {"provider": "greenhouse", "external_id": "7", "title": "Python Engineer", "company": "Acme", "apply_url": "https://example.invalid/jobs/7"}, source_type="greenhouse", source_id="greenhouse:acme", document_id="7", authoritative=True, canonical_job_id=job)
    assert ats_id != email_id
    assert search(include_private=True)["total"] == 1
    assert get_discovery(email_id, include_private=True)["discovery_id"] == ats_id
    assert get_discovery(ats_id, include_private=True)["first_discovered"] == "2020-01-01T00:00:00+00:00"
    assert len(get_evidence(ats_id, include_private=True)["items"]) == 3


def test_conflicting_verified_url_does_not_merge_distinct_ats_jobs(initialized_workspace):
    with db.connect(mode="rw") as conn:
        first, _ = add_observation(conn, {"provider": "greenhouse", "external_id": "1", "title": "Engineer", "company": "Acme", "apply_url": "https://example.invalid/jobs"}, source_type="greenhouse", source_id="greenhouse:acme", document_id="1", authoritative=True)
        second, _ = add_observation(conn, {"provider": "greenhouse", "external_id": "2", "title": "Engineer", "company": "Beta", "apply_url": "https://example.invalid/jobs"}, source_type="greenhouse", source_id="greenhouse:beta", document_id="2", authoritative=True)
    assert first != second
    assert search()["total"] == 2
    assert get_evidence(first)["possible_duplicates"][0]["discovery_id"] == second


def test_only_authoritative_observation_can_establish_closure(initialized_workspace):
    with db.connect(mode="rw") as conn:
        ident, _ = add_observation(conn, {"provider": "lever", "external_id": "x", "title": "Developer", "company": "Acme", "apply_url": "https://example.invalid/x"}, source_type="lever", source_id="lever:acme", document_id="x", authoritative=True)
        add_observation(conn, {"source_url": "https://example.invalid/x", "availability": "closed"}, source_type="gmail", source_id="gmail:alert", document_id="mail", private=True)
    assert get_discovery(ident, include_private=True)["discovery_status"] == "open"
    with db.connect(mode="rw") as conn:
        add_observation(conn, {"provider": "lever", "external_id": "x", "title": "Developer", "company": "Acme", "apply_url": "https://example.invalid/x", "availability": "closed"}, source_type="lever", source_id="lever:acme", document_id="x", authoritative=True)
    assert search(discovery_status="closed")["total"] == 1


def test_fts_tracks_canonical_updates_and_idempotent_backfill(initialized_workspace):
    job = db.insert_job({"title": "Olduniquetitle Developer", "company": "Acme"})
    assert search(query="Olduniquetitle")["total"] == 1
    db.update_job(job, {"title": "Newuniquetitle Developer"})
    assert search(query="Olduniquetitle")["total"] == 0
    assert search(query="Newuniquetitle")["total"] == 1
    observations = db.fetch_one("SELECT count(*) FROM job_observations")[0]
    db.init_database()
    assert db.fetch_one("SELECT count(*) FROM job_observations")[0] == observations
    assert search(query="Newuniquetitle")["total"] == 1


def test_reobserved_older_version_becomes_current(initialized_workspace):
    with db.connect(mode="rw") as conn:
        common = {"provider": "lever", "external_id": "123", "company": "Acme", "apply_url": "https://example.invalid/123"}
        ident, _ = add_observation(conn, common | {"title": "Original Developer"}, source_type="lever", source_id="lever:acme", document_id="123", authoritative=True)
        add_observation(conn, common | {"title": "Renamed Developer"}, source_type="lever", source_id="lever:acme", document_id="123", authoritative=True)
        add_observation(conn, common | {"title": "Original Developer"}, source_type="lever", source_id="lever:acme", document_id="123", authoritative=True)
    assert get_discovery(ident)["title"] == "Original Developer"
    assert len(get_evidence(ident)["items"]) == 2


def test_manual_canonical_classification_remains_authoritative(initialized_workspace):
    from jobpipe.classification import Classification
    from jobpipe import services
    job = db.insert_job({"title": "Python Automation Engineer", "company": "Acme"})
    db.upsert_classification(job, Classification("technical_support", (), "junior", (), ()), provenance="manual")
    result = search(role_family="technical_support", sort_by="fit")
    assert result["total"] == 1
    assert result["items"][0]["classification_provenance"] == "manual"
    assert result["items"][0]["fit_score"] == services.job_score(db.get_job(job))[0]


def test_repeated_linkedin_alerts_share_a_posting_identity(initialized_workspace):
    from jobpipe.inbox import purge
    with db.connect(mode="rw") as conn:
        conn.execute("INSERT INTO inbox_account(id,account_ref,status) VALUES(1,'synthetic','connected')")
        conn.executemany("INSERT INTO inbox_messages(account_ref,message_id,classification) VALUES('synthetic',?,'job_alert')", [("message-1",), ("message-2",)])
        first, _ = add_observation(conn, {"title": "Python Engineer", "source_url": "https://www.linkedin.com/jobs/view/123456?utm_source=first"}, source_type="gmail", source_id="gmail:linkedin.com", document_id="synthetic:message-1:0", private=True)
        second, _ = add_observation(conn, {"title": "Python Engineer", "source_url": "https://www.linkedin.com/jobs/view/123456?utm_source=second"}, source_type="gmail", source_id="gmail:linkedin.com", document_id="synthetic:message-2:0", private=True)
    assert first == second
    assert search(include_private=True)["total"] == 1
    assert len(get_evidence(first, include_private=True)["items"]) == 2
    purge("message-1")
    assert db.fetch_one("SELECT count(*) FROM discovery_identities WHERE kind='alert_posting'")[0] == 1
    purge("message-2")
    assert db.fetch_one("SELECT count(*) FROM discovery_identities WHERE kind='alert_posting'")[0] == 0
    assert search(include_private=True)["total"] == 0


def test_same_ats_identity_keeps_changed_urls_as_observations(initialized_workspace):
    with db.connect(mode="rw") as conn:
        first, _ = add_observation(conn, {"provider": "lever", "external_id": "x", "title": "Backend Engineer", "company": "Acme", "apply_url": "https://example.invalid/first"}, source_type="lever", source_id="lever:acme", document_id="x", authoritative=True)
        second, _ = add_observation(conn, {"provider": "lever", "external_id": "x", "title": "Junior Backend Engineer", "company": "Acme", "apply_url": "https://example.invalid/second"}, source_type="lever", source_id="lever:acme", document_id="x", authoritative=True)
    assert first == second
    evidence = get_evidence(first)
    assert len(evidence["items"]) == 2
    assert {item["source_url"] for item in evidence["items"]} == {"https://example.invalid/first", "https://example.invalid/second"}
    assert any(conflict["field"] == "title" for conflict in evidence["conflicts"])
