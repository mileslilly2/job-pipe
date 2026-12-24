"""Shared query-time interpretation of persisted posting availability."""

# Keep date transitions in SQLite so filtering, detail, and corpus counts agree
# even when no ingest has run since the posting was observed.
STATUS_SQL = """CASE
    WHEN json_extract(p.payload,'$.discovery_status') IN ('closed','unavailable','expired')
        THEN json_extract(p.payload,'$.discovery_status')
    WHEN julianday(json_extract(p.payload,'$.expires_at')) <= julianday('now') THEN 'expired'
    WHEN json_extract(p.payload,'$.discovery_status') IN ('open','stale')
        THEN CASE
            WHEN julianday(json_extract(p.payload,'$.verified_last_observed')) IS NULL THEN 'unverified'
            WHEN julianday(json_extract(p.payload,'$.verified_last_observed')) < julianday('now','-30 days') THEN 'stale'
            ELSE 'open' END
    ELSE json_extract(p.payload,'$.discovery_status') END"""
