"""Canonical, additive SQLite schema definitions for all persisted subsystems.

The strings are kept together so initialization can validate and install the
existing tables without importing domain services or triggering backfills.
"""

SCHEMA = '\nCREATE TABLE IF NOT EXISTS jobs (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    provider TEXT NOT NULL DEFAULT \'manual\',\n    external_id TEXT NOT NULL DEFAULT \'\',\n    source_id TEXT,\n    source_url TEXT,\n    title TEXT,\n    company TEXT,\n    location TEXT,\n    remote INTEGER NOT NULL DEFAULT 0,\n    apply_url TEXT,\n    posted_at TEXT,\n    discovered_at TEXT NOT NULL,\n    fit_score INTEGER,\n    status TEXT NOT NULL DEFAULT \'new\',\n    remote_type TEXT,\n    employment_type TEXT,\n    salary_text TEXT,\n    description TEXT,\n    raw_text TEXT,\n    created_at TEXT NOT NULL,\n    updated_at TEXT NOT NULL,\n    UNIQUE(provider, external_id)\n);\n\n\nCREATE TABLE IF NOT EXISTS job_analysis (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    job_id INTEGER NOT NULL UNIQUE,\n    role_type TEXT,\n    seniority_level TEXT,\n    fit_score INTEGER,\n    risk_score INTEGER,\n    quality_score INTEGER,\n    recommendation TEXT,\n    skip_reason TEXT,\n    matched_keywords_json TEXT,\n    missing_keywords_json TEXT,\n    red_flags_json TEXT,\n    eligibility_flags_json TEXT,\n    notes TEXT,\n    created_at TEXT NOT NULL,\n    FOREIGN KEY(job_id) REFERENCES jobs(id)\n);\n\nCREATE TABLE IF NOT EXISTS job_classifications (\n    job_id INTEGER PRIMARY KEY,\n    primary_role_family TEXT NOT NULL,\n    secondary_role_families_json TEXT NOT NULL DEFAULT "[]",\n    seniority TEXT NOT NULL,\n    role_evidence_json TEXT NOT NULL DEFAULT "[]",\n    seniority_evidence_json TEXT NOT NULL DEFAULT "[]",\n    provenance TEXT NOT NULL DEFAULT "deterministic",\n    updated_at TEXT NOT NULL,\n    FOREIGN KEY(job_id) REFERENCES jobs(id)\n);\n\nCREATE TABLE IF NOT EXISTS application_packets (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    job_id INTEGER NOT NULL UNIQUE,\n    resume_path TEXT,\n    packet_path TEXT,\n    answers_path TEXT,\n    cover_note_path TEXT,\n    created_at TEXT NOT NULL,\n    FOREIGN KEY(job_id) REFERENCES jobs(id)\n);\n\nCREATE TABLE IF NOT EXISTS applications (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    job_id INTEGER NOT NULL UNIQUE,\n    status TEXT NOT NULL,\n    applied_at TEXT,\n    followup_at TEXT,\n    notes TEXT,\n    created_at TEXT NOT NULL,\n    updated_at TEXT NOT NULL,\n    FOREIGN KEY(job_id) REFERENCES jobs(id)\n);\n\nCREATE TABLE IF NOT EXISTS feedback (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    job_id INTEGER NOT NULL,\n    action TEXT NOT NULL,\n    reason_codes TEXT,\n    note TEXT,\n    created_at TEXT NOT NULL,\n    FOREIGN KEY(job_id) REFERENCES jobs(id)\n);\n\nCREATE TABLE IF NOT EXISTS ingest_runs (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    started_at TEXT NOT NULL,\n    completed_at TEXT,\n    profile TEXT NOT NULL,\n    goal TEXT,\n    profile_json TEXT NOT NULL,\n    status TEXT NOT NULL CHECK(status IN (\'running\', \'completed\', \'aborted\')),\n    error TEXT\n);\n\nCREATE TABLE IF NOT EXISTS source_run_stats (\n    run_id INTEGER NOT NULL REFERENCES ingest_runs(id),\n    source_id TEXT NOT NULL,\n    provider TEXT NOT NULL,\n    company TEXT NOT NULL,\n    source_json TEXT NOT NULL,\n    fetch_status TEXT NOT NULL,\n    error TEXT,\n    fetched INTEGER NOT NULL CHECK(fetched >= 0),\n    passed INTEGER NOT NULL CHECK(passed >= 0),\n    rejected INTEGER NOT NULL CHECK(rejected >= 0),\n    inserted INTEGER NOT NULL CHECK(inserted >= 0),\n    updated INTEGER NOT NULL CHECK(updated >= 0),\n    indexed INTEGER CHECK(indexed >= 0),\n    PRIMARY KEY (run_id, source_id),\n    CHECK(fetched = passed + rejected)\n);\nCREATE INDEX IF NOT EXISTS idx_ingest_runs_completed ON ingest_runs(status, completed_at, id);\nCREATE INDEX IF NOT EXISTS idx_source_run_stats_source ON source_run_stats(source_id, run_id);\n'

APPLICANT_SCHEMA = "\nCREATE TABLE IF NOT EXISTS applicant_profiles (\n    id TEXT PRIMARY KEY,\n    revision INTEGER NOT NULL DEFAULT 0,\n    active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0, 1)),\n    updated_at TEXT NOT NULL\n);\nCREATE TABLE IF NOT EXISTS applicant_fact_revisions (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    profile_id TEXT NOT NULL REFERENCES applicant_profiles(id),\n    fact_key TEXT NOT NULL,\n    value_json TEXT NOT NULL,\n    verification_status TEXT NOT NULL CHECK(verification_status IN ('verified','self_reported','imported_unverified','inferred','unknown')),\n    source_type TEXT NOT NULL,\n    source_reference TEXT,\n    evidence TEXT NOT NULL,\n    confirmed_at TEXT,\n    modified_at TEXT NOT NULL,\n    previous_revision_id INTEGER REFERENCES applicant_fact_revisions(id),\n    review_state TEXT NOT NULL CHECK(review_state IN ('pending','accepted','confirmed','rejected')),\n    reviewed_at TEXT,\n    reviewer TEXT\n);\nCREATE INDEX IF NOT EXISTS idx_applicant_proposals ON applicant_fact_revisions(profile_id, review_state, fact_key, id);\nCREATE TABLE IF NOT EXISTS applicant_facts (\n    profile_id TEXT NOT NULL REFERENCES applicant_profiles(id),\n    fact_key TEXT NOT NULL,\n    current_revision_id INTEGER NOT NULL REFERENCES applicant_fact_revisions(id),\n    PRIMARY KEY(profile_id, fact_key)\n);\nCREATE TABLE IF NOT EXISTS application_package_provenance (\n    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),\n    profile_revision INTEGER NOT NULL,\n    context_fingerprint TEXT NOT NULL,\n    mode TEXT NOT NULL,\n    fact_references_json TEXT NOT NULL,\n    artifact_hashes_json TEXT NOT NULL,\n    created_at TEXT NOT NULL\n);\n"

DISCOVERY_SCHEMA = "\nCREATE TABLE IF NOT EXISTS discovered_jobs (\n id INTEGER PRIMARY KEY, canonical_job_id INTEGER UNIQUE REFERENCES jobs(id), created_at TEXT NOT NULL\n);\nCREATE TABLE IF NOT EXISTS discovery_job_members (\n job_id INTEGER PRIMARY KEY REFERENCES jobs(id), discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id)\n);\nCREATE INDEX IF NOT EXISTS idx_discovery_members ON discovery_job_members(discovery_id);\nCREATE TABLE IF NOT EXISTS discovery_link_reports (\n id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),\n url TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('open','dead','unknown')),\n note TEXT NOT NULL, reported_at TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0\n);\nCREATE TABLE IF NOT EXISTS job_observations (\n id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),\n source_type TEXT NOT NULL, source_id TEXT NOT NULL, document_id TEXT NOT NULL,\n source_url TEXT, observed_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,\n fingerprint TEXT NOT NULL, facts_json TEXT NOT NULL, outcome TEXT, reasons_json TEXT,\n private INTEGER NOT NULL DEFAULT 0, authoritative INTEGER NOT NULL DEFAULT 0,\n UNIQUE(source_type,source_id,document_id,fingerprint)\n);\nCREATE INDEX IF NOT EXISTS idx_observation_job ON job_observations(discovery_id,private);\nCREATE TABLE IF NOT EXISTS discovery_identities (\n kind TEXT NOT NULL, value TEXT NOT NULL, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),\n PRIMARY KEY(kind,value)\n);\nCREATE TABLE IF NOT EXISTS discovery_identity_conflicts (\n kind TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(kind,value)\n);\nCREATE TABLE IF NOT EXISTS discovery_redirects (\n old_id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id), private INTEGER NOT NULL DEFAULT 0\n);\nCREATE TABLE IF NOT EXISTS discovery_duplicates (\n left_id INTEGER NOT NULL, right_id INTEGER NOT NULL, evidence TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0,\n PRIMARY KEY(left_id,right_id)\n);\nCREATE TABLE IF NOT EXISTS discovery_public (\n discovery_id INTEGER PRIMARY KEY, title TEXT, company TEXT, description TEXT, metadata TEXT, payload TEXT NOT NULL\n);\nCREATE TABLE IF NOT EXISTS discovery_private (\n discovery_id INTEGER PRIMARY KEY, title TEXT, company TEXT, description TEXT, metadata TEXT, payload TEXT NOT NULL\n);\nCREATE INDEX IF NOT EXISTS idx_discovery_public_company ON discovery_public(lower(company));\nCREATE INDEX IF NOT EXISTS idx_discovery_private_company ON discovery_private(lower(company));\nCREATE VIRTUAL TABLE IF NOT EXISTS discovery_public_fts USING fts5(title,company,description,metadata,content='discovery_public',content_rowid='discovery_id');\nCREATE VIRTUAL TABLE IF NOT EXISTS discovery_private_fts USING fts5(title,company,description,metadata,content='discovery_private',content_rowid='discovery_id');\nCREATE TRIGGER IF NOT EXISTS discovery_public_ai AFTER INSERT ON discovery_public BEGIN\n INSERT INTO discovery_public_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;\nCREATE TRIGGER IF NOT EXISTS discovery_public_ad AFTER DELETE ON discovery_public BEGIN\n INSERT INTO discovery_public_fts(discovery_public_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata); END;\nCREATE TRIGGER IF NOT EXISTS discovery_public_au AFTER UPDATE ON discovery_public BEGIN\n INSERT INTO discovery_public_fts(discovery_public_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata);\n INSERT INTO discovery_public_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;\nCREATE TRIGGER IF NOT EXISTS discovery_private_ai AFTER INSERT ON discovery_private BEGIN\n INSERT INTO discovery_private_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;\nCREATE TRIGGER IF NOT EXISTS discovery_private_ad AFTER DELETE ON discovery_private BEGIN\n INSERT INTO discovery_private_fts(discovery_private_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata); END;\nCREATE TRIGGER IF NOT EXISTS discovery_private_au AFTER UPDATE ON discovery_private BEGIN\n INSERT INTO discovery_private_fts(discovery_private_fts,rowid,title,company,description,metadata) VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata);\n INSERT INTO discovery_private_fts(rowid,title,company,description,metadata) VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata); END;\nCREATE TABLE IF NOT EXISTS inbox_account (\n id INTEGER PRIMARY KEY CHECK(id=1), account_ref TEXT, history_id TEXT, last_success TEXT,\n status TEXT NOT NULL DEFAULT 'disconnected', error TEXT, query TEXT, labels_json TEXT,\n pending_json TEXT, counts_json TEXT, scope_hash TEXT\n);\nCREATE TABLE IF NOT EXISTS inbox_messages (\n account_ref TEXT NOT NULL, message_id TEXT NOT NULL, thread_id TEXT, received_at TEXT,\n sender TEXT, subject TEXT, classification TEXT, evidence_json TEXT, suppressed INTEGER NOT NULL DEFAULT 0,\n PRIMARY KEY(account_ref,message_id)\n);\nCREATE TABLE IF NOT EXISTS inbox_events (\n id INTEGER PRIMARY KEY, account_ref TEXT NOT NULL, message_id TEXT NOT NULL,\n event_type TEXT NOT NULL, candidate_job_id INTEGER REFERENCES jobs(id),\n evidence_json TEXT NOT NULL, confidence TEXT NOT NULL, received_at TEXT,\n review_status TEXT NOT NULL DEFAULT 'pending', UNIQUE(account_ref,message_id,event_type)\n);\nCREATE TABLE IF NOT EXISTS discovery_verification_attempts (\n id INTEGER PRIMARY KEY, discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),\n attempted_at TEXT NOT NULL, status TEXT NOT NULL, candidate_sources_json TEXT NOT NULL,\n authoritative_source_json TEXT, evidence_json TEXT NOT NULL, error_code TEXT,\n stale_after TEXT NOT NULL, verified_at TEXT\n);\nCREATE INDEX IF NOT EXISTS idx_verification_latest ON discovery_verification_attempts(discovery_id,id DESC);\n"

APPLICATION_EXECUTION_SCHEMA = "\nCREATE TABLE IF NOT EXISTS application_execution_sessions (\n    id TEXT PRIMARY KEY,\n    job_id INTEGER NOT NULL REFERENCES jobs(id),\n    discovery_id INTEGER NOT NULL REFERENCES discovered_jobs(id),\n    verification_status TEXT NOT NULL,\n    applicant_revision INTEGER NOT NULL,\n    package_fingerprint TEXT NOT NULL,\n    target_url TEXT NOT NULL,\n    adapter TEXT NOT NULL,\n    state TEXT NOT NULL CHECK(state IN ('created','inspecting','filling','needs_information','needs_human_intervention','awaiting_review','approved_for_submission','submitting','submission_uncertain','confirmed_submitted','cancelled','failed')),\n    last_action TEXT NOT NULL,\n    form_json TEXT NOT NULL DEFAULT '{}',\n    answers_json TEXT NOT NULL DEFAULT '{}',\n    outstanding_json TEXT NOT NULL DEFAULT '[]',\n    intervention_json TEXT NOT NULL DEFAULT '[]',\n    review_snapshot_json TEXT,\n    review_fingerprint TEXT,\n    confirmation_json TEXT,\n    created_at TEXT NOT NULL,\n    updated_at TEXT NOT NULL,\n    confirmed_at TEXT,\n    UNIQUE(job_id, id)\n);\nCREATE INDEX IF NOT EXISTS idx_execution_sessions_job ON application_execution_sessions(job_id, created_at DESC);\nCREATE TABLE IF NOT EXISTS application_execution_events (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    session_id TEXT NOT NULL REFERENCES application_execution_sessions(id),\n    event_type TEXT NOT NULL,\n    state TEXT NOT NULL,\n    detail_json TEXT NOT NULL,\n    created_at TEXT NOT NULL\n);\nCREATE TABLE IF NOT EXISTS application_submission_grants (\n    id TEXT PRIMARY KEY,\n    session_id TEXT NOT NULL REFERENCES application_execution_sessions(id),\n    review_fingerprint TEXT NOT NULL,\n    expires_at TEXT NOT NULL,\n    consumed_at TEXT,\n    created_at TEXT NOT NULL\n);\nCREATE UNIQUE INDEX IF NOT EXISTS idx_execution_one_live_grant ON application_submission_grants(session_id) WHERE consumed_at IS NULL;\n"

WORKFLOW_SCHEMA = "\nCREATE TABLE IF NOT EXISTS workflow_runs (\n id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, request_json TEXT NOT NULL,\n progress_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL\n);\nCREATE TABLE IF NOT EXISTS workflow_opportunities (\n run_id TEXT NOT NULL REFERENCES workflow_runs(id), discovery_id INTEGER NOT NULL,\n evaluation_json TEXT, preparation_evaluation_json TEXT, selection TEXT, selected_at TEXT, selection_source TEXT,\n preparation_scope TEXT, job_id INTEGER, package_directory TEXT, session_id TEXT,\n preparation_state TEXT NOT NULL DEFAULT 'pending', error_json TEXT,\n PRIMARY KEY(run_id,discovery_id)\n);\nCREATE TABLE IF NOT EXISTS workflow_events (\n id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id),\n event_type TEXT NOT NULL, detail_json TEXT NOT NULL, created_at TEXT NOT NULL\n);\nCREATE TABLE IF NOT EXISTS workflow_source_candidates (\n run_id TEXT NOT NULL REFERENCES workflow_runs(id), candidate_key TEXT NOT NULL,\n source_ids_json TEXT NOT NULL, payload_json TEXT NOT NULL, preflight_json TEXT NOT NULL,\n discovery_id INTEGER, PRIMARY KEY(run_id,candidate_key)\n);\nCREATE INDEX IF NOT EXISTS idx_workflow_source_candidates_run ON workflow_source_candidates(run_id,discovery_id);\n"

SCHEMA = SCHEMA + APPLICANT_SCHEMA + DISCOVERY_SCHEMA

# Run measurements are additive. Absence of a row denotes a legacy or unfinished
# measurement, so older fetched/passed counters never masquerade as new metrics.
OPPORTUNITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovery_id_sequence (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    last_id INTEGER NOT NULL
);
INSERT INTO discovery_id_sequence(singleton,last_id)
    SELECT 1, max(value) FROM (
        SELECT coalesce(max(id),0) AS value FROM discovered_jobs
        UNION ALL SELECT coalesce(max(old_id),0) FROM discovery_redirects
    ) WHERE true
    ON CONFLICT(singleton) DO UPDATE SET last_id=max(last_id, excluded.last_id);
CREATE TRIGGER IF NOT EXISTS discovery_id_high_water AFTER INSERT ON discovered_jobs
BEGIN
    UPDATE discovery_id_sequence SET last_id=max(last_id, new.id) WHERE singleton=1;
END;
CREATE TABLE IF NOT EXISTS discovery_run_index_stats (
    run_id INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    measured_at TEXT NOT NULL,
    normalized INTEGER NOT NULL,
    malformed INTEGER NOT NULL,
    eligible INTEGER,
    discoveries_json TEXT NOT NULL,
    new_discoveries_json TEXT NOT NULL,
    PRIMARY KEY(run_id, source_id),
    FOREIGN KEY(run_id, source_id) REFERENCES source_run_stats(run_id, source_id)
);
CREATE INDEX IF NOT EXISTS idx_observations_source_discovery
    ON job_observations(source_id, discovery_id, private);
CREATE INDEX IF NOT EXISTS idx_observations_posting_url
    ON job_observations(source_url, discovery_id) WHERE source_url IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_discovery_identity_owner
    ON discovery_identities(discovery_id, kind, value);
CREATE INDEX IF NOT EXISTS idx_discovery_link_report_lookup
    ON discovery_link_reports(discovery_id, url, id DESC);
CREATE INDEX IF NOT EXISTS idx_discovery_public_recent
    ON discovery_public(json_extract(payload,'$.last_observed') DESC, discovery_id);
CREATE INDEX IF NOT EXISTS idx_discovery_private_recent
    ON discovery_private(json_extract(payload,'$.last_observed') DESC, discovery_id);
"""
# Replace the legacy update triggers atomically. Reobserving an unchanged
# posting often touches only its JSON timestamps. FTS segments need no rewrite.
for _projection in ("discovery_public", "discovery_private"):
    OPPORTUNITY_SCHEMA += f"""
DROP TRIGGER IF EXISTS {_projection}_au;
CREATE TRIGGER {_projection}_au AFTER UPDATE ON {_projection}
WHEN old.title IS NOT new.title OR old.company IS NOT new.company
    OR old.description IS NOT new.description OR old.metadata IS NOT new.metadata
BEGIN
    INSERT INTO {_projection}_fts({_projection}_fts,rowid,title,company,description,metadata)
        VALUES('delete',old.discovery_id,old.title,old.company,old.description,old.metadata);
    INSERT INTO {_projection}_fts(rowid,title,company,description,metadata)
        VALUES(new.discovery_id,new.title,new.company,new.description,new.metadata);
END;
"""
SCHEMA += OPPORTUNITY_SCHEMA

# External acquisition is a staging layer, separate from extracted candidates
# and canonical discovery/application tables. Producer IDs remain opaque and are
# scoped by crawl; source/document/link checkpoints are independent by stream.
EXTERNAL_ACQUISITION_SCHEMA = """
CREATE TABLE IF NOT EXISTS external_acquisition_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT, crawl_id TEXT NOT NULL,
    bundle_sha256 TEXT NOT NULL UNIQUE, producer_version TEXT NOT NULL,
    imported_at TEXT NOT NULL, source_count INTEGER NOT NULL,
    document_count INTEGER NOT NULL, link_count INTEGER NOT NULL,
    content_count INTEGER NOT NULL, cursors_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS external_acquisition_cursors (
    crawl_id TEXT NOT NULL, stream TEXT NOT NULL CHECK(stream IN ('sources','documents','links')),
    next_after INTEGER NOT NULL CHECK(next_after >= 0), updated_at TEXT NOT NULL,
    PRIMARY KEY(crawl_id, stream)
);
-- Raw producer JSON preserves fields Job-Pipe does not yet interpret.
CREATE TABLE IF NOT EXISTS external_acquisition_sources (
    crawl_id TEXT NOT NULL, id TEXT NOT NULL, record_json TEXT NOT NULL,
    PRIMARY KEY(crawl_id,id)
);
CREATE TABLE IF NOT EXISTS external_acquisition_documents (
    crawl_id TEXT NOT NULL, id TEXT NOT NULL, document_id TEXT NOT NULL,
    content_hash TEXT, record_json TEXT NOT NULL, PRIMARY KEY(crawl_id,id)
);
CREATE INDEX IF NOT EXISTS idx_external_documents_identity
    ON external_acquisition_documents(crawl_id,document_id);
CREATE TABLE IF NOT EXISTS external_acquisition_links (
    crawl_id TEXT NOT NULL, id TEXT NOT NULL, parent_id TEXT NOT NULL,
    record_json TEXT NOT NULL, PRIMARY KEY(crawl_id,id)
);
CREATE TABLE IF NOT EXISTS external_acquisition_content (
    crawl_id TEXT NOT NULL, id TEXT NOT NULL, content_length INTEGER NOT NULL,
    body BLOB NOT NULL, PRIMARY KEY(crawl_id,id)
);
"""

STRUCTURED_EMPLOYMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS structured_imports (
 id INTEGER PRIMARY KEY, bundle_sha256 TEXT NOT NULL UNIQUE, crawl_id TEXT NOT NULL,
 imported_at TEXT NOT NULL, manifest_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS structured_cursors (
 crawl_id TEXT NOT NULL, stream TEXT NOT NULL, next_after INTEGER NOT NULL,
 updated_at TEXT NOT NULL, PRIMARY KEY(crawl_id,stream)
);
CREATE TABLE IF NOT EXISTS structured_attempts (
 crawl_id TEXT NOT NULL, id TEXT NOT NULL, record_json TEXT NOT NULL,
 PRIMARY KEY(crawl_id,id)
);
CREATE TABLE IF NOT EXISTS structured_reviews (
 id INTEGER PRIMARY KEY, crawl_id TEXT NOT NULL, record_id TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('confirmed_individual','needs_validation')),
 note TEXT NOT NULL, reviewed_at TEXT NOT NULL,
 FOREIGN KEY(crawl_id,record_id) REFERENCES structured_records(crawl_id,id)
);
CREATE INDEX IF NOT EXISTS idx_structured_reviews_record ON structured_reviews(crawl_id,record_id,id);
CREATE TABLE IF NOT EXISTS structured_records (
 crawl_id TEXT NOT NULL, id TEXT NOT NULL, extraction_id TEXT NOT NULL,
 record_json TEXT NOT NULL, discovery_id INTEGER REFERENCES discovered_jobs(id),
 resolution TEXT NOT NULL, PRIMARY KEY(crawl_id,id)
);
CREATE INDEX IF NOT EXISTS idx_structured_record_source ON structured_records(
 json_extract(record_json,'$.source.source_url'), json_extract(record_json,'$.extractor.schema')
);
CREATE INDEX IF NOT EXISTS idx_structured_record_extraction ON structured_records(crawl_id,extraction_id);
"""

# v0.6.3 intelligence rows are append-only and keyed by producer identities;
# cursor positions are exclusive checkpoints, while byte counts elsewhere use
# raw bytes. Foreign keys bind observations to the existing structured stream.
INTELLIGENCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS intelligence_imports (
 id INTEGER PRIMARY KEY, bundle_sha256 TEXT NOT NULL UNIQUE, crawl_id TEXT NOT NULL,
 imported_at TEXT NOT NULL, manifest_json TEXT NOT NULL, observation_count INTEGER NOT NULL,
 cursor_after INTEGER NOT NULL, cursor_next_after INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS intelligence_cursors (
 crawl_id TEXT PRIMARY KEY, next_after INTEGER NOT NULL CHECK(next_after >= 0), updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intelligence_observations (
 crawl_id TEXT NOT NULL, id TEXT NOT NULL, record_id TEXT NOT NULL,
 observed_at TEXT NOT NULL, source_document_id TEXT NOT NULL,
 analyzer_id TEXT NOT NULL, analyzer_version TEXT NOT NULL,
 record_json TEXT NOT NULL,
 PRIMARY KEY(crawl_id,id),
 FOREIGN KEY(crawl_id,record_id) REFERENCES structured_records(crawl_id,id)
);
CREATE INDEX IF NOT EXISTS idx_intelligence_record_current
 ON intelligence_observations(crawl_id,record_id,observed_at DESC,id DESC);
CREATE TABLE IF NOT EXISTS independent_verification_attempts (
 id INTEGER PRIMARY KEY, crawl_id TEXT NOT NULL, record_id TEXT NOT NULL,
 attempted_at TEXT NOT NULL, verified_at TEXT, source_url TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('confirmed_open','confirmed_closed','expired','removed_or_unavailable','accessible_unknown','verification_blocked','conflicting_evidence')),
 mechanism TEXT NOT NULL, evidence_json TEXT NOT NULL, reason TEXT,
 response_status INTEGER, bytes_read INTEGER NOT NULL CHECK(bytes_read >= 0),
 FOREIGN KEY(crawl_id,record_id) REFERENCES structured_records(crawl_id,id)
);
CREATE INDEX IF NOT EXISTS idx_independent_verification_latest
 ON independent_verification_attempts(crawl_id,record_id,id DESC);
CREATE TABLE IF NOT EXISTS intelligence_destination_reviews (
 id INTEGER PRIMARY KEY, crawl_id TEXT NOT NULL, record_id TEXT NOT NULL,
 observation_id TEXT NOT NULL, candidate_index INTEGER NOT NULL CHECK(candidate_index >= 0),
 status TEXT NOT NULL CHECK(status IN ('verified_application_route','requires_authentication','requires_human_review','invalid','unavailable')),
 evidence TEXT NOT NULL, reviewed_at TEXT NOT NULL,
 FOREIGN KEY(crawl_id,observation_id) REFERENCES intelligence_observations(crawl_id,id),
 UNIQUE(crawl_id,record_id,observation_id,candidate_index,id)
);
CREATE INDEX IF NOT EXISTS idx_intelligence_destination_review_latest
 ON intelligence_destination_reviews(crawl_id,record_id,observation_id,candidate_index,id DESC);
"""
# v0.6.4 orchestrator idempotency receipts for bounded opportunity actions.
OPPORTUNITY_ACTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunity_action_receipts (
    operation TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(operation, request_id)
);
"""
