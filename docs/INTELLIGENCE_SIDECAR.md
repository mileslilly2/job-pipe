# Intelligence sidecar recipient v1

Job-Pipe consumes Neon Crawler's `neon-document-intelligence-export` schema v1
as an independent input. Its local JSON Schema is a copy of the producer-owned
contract. Normal import and inspection do not import, start, or call Neon
Crawler. Checksums prove byte integrity, not publisher authenticity.

## Import walkthrough

1. `validate` admits exactly `manifest.json`, `observations.jsonl`, and
   `checksums.sha256`, rejects symlinks, and applies 16 KiB metadata, 64 MiB
   stream, 1 MiB line, and producer row-count limits.
2. The recipient validates contract and version, canonical JSON, JSON Schema,
   crawl identity, strictly increasing cursor positions, stream byte count and
   digest, and the exact checksum inventory. A future schema version fails
   closed.
3. `import` obtains an immediate SQLite write transaction. Exact bundle replay
   returns its existing receipt; otherwise `after` must equal the independent
   intelligence cursor for that crawl (or zero for a new crawl).
4. Each `record_id` must resolve to an immutable structured record. The
   observation's acquisition ID, document ID, URL, acquisition timestamp,
   content hash, and retention state must equal the structured record and the
   staged acquisition attempt. Missing dependencies and conflicts roll back
   observations, receipt, and cursor together.
5. The observation JSON is inserted append-only. Its primary identity is the
   producer observation ID scoped by crawl. A repeated ID with changed bytes
   is a conflict. Funding rows can be preserved, but opportunity queries select
   only structured employment records.
6. The receipt and `next_after` cursor commit with the rows. Cursor advancement
   uses the producer's exclusive checkpoint, not row count; sparse cursor
   values are valid.
7. Inspection returns history and a separately paged current projection (both
   use the requested 1–500 row limit and offset). The current projection picks
   greatest `observed_at`, then greatest observation ID as a deterministic
   tie-break. Source-document identity and extractor ID/version remain fields
   on every row, so document changes and analyzer revisions remain
   distinguishable.

## Evidence and destination semantics

Every input observation retains analyzer identity/version, document identity,
timestamp, alternatives, temporal and geographic evidence, availability,
consistency, quality, diagnostics, and producer field provenance in immutable
JSON. Imported producer availability is a source-document observation, not a
current Job-Pipe verification.

Candidate routes preserve their producer type and evidence. `posting_review_url`
and `general_careers_page` never become application destinations. A route with
`functionality_verified: false` remains observed and unverified. Local
`destination-review` appends a human classification against an exact
observation and candidate index; it does not contact the URL. The review is
not carried forward to a new analyzer observation because the new observation
may change candidate ordering or content.

The v1 producer enum does not have a dedicated authentication-gateway type.
Such evidence is retained as an `unknown` candidate with its original label
and evidence; a local human review can classify it as requiring
authentication. All alternatives remain inspectable, including posting review
URLs and general careers pages, which are never promoted to `application_url`.

## CLI and MCP

```fish
jobpipe intelligence validate /path/to/intelligence-slice
jobpipe intelligence import /path/to/intelligence-slice
jobpipe intelligence inspect --crawl-id CRAWL_ID --limit 100
jobpipe intelligence opportunities --limit 100
jobpipe intelligence destination-review CRAWL_ID RECORD_ID OBSERVATION_ID 0 verified_application_route "Employer form is for this posting"
jobpipe intelligence prepare CRAWL_ID RECORD_ID
jobpipe opportunities list --exclude-irrelevant --min-fit 40
jobpipe opportunities inspect CRAWL_ID RECORD_ID --json
jobpipe opportunities verify-batch --dry-run --limit 10 --json
jobpipe opportunities prepare CRAWL_ID RECORD_ID --json
jobpipe opportunities prepare-batch --target CRAWL_ID:RECORD_ID --request-id batch-001 --json
jobpipe opportunities packages --json
```

`jobpipe opportunities list` is the operator-facing ranked queue; it exposes
independent relevance/eligibility/fit/availability/destination/completeness/
duplicate dimensions, filters/sorting, concise terminal columns and `--json`.
`jobpipe intelligence opportunities` remains available for compatibility and
accepts the same filter/sort options (JSON by default; `--no-json` prints the
terminal view).

MCP validation and inspection are read-only and use only a bundle basename
within `.jobpipe/intelligence/inbox/`. Import and destination review require
`--enable-local-writes`. Posting verification additionally requires
`--enable-discovery-verification`. No tool submits an application or sends
email. MCP `review_independent_opportunities` and `list_opportunities` expose the
bounded read-only opportunity queue with source-host yield summaries and require
`--enable-applicant-profile-read` because they include canonical fit and
eligibility. `get_independent_opportunity` inspects supporting evidence/history;
`verify_independent_opportunities` runs bounded authorized batch checks;
`prepare_independent_opportunity`/`prepare_independent_opportunities` create or
reuse canonical saved jobs and deterministic draft/ready bundles; and
`list_prepared_opportunities` reviews packages/blockers. All require their
separate capability gates and applicant-profile read where applicable; none
approves or submits. Unresolved application routes remain unknown and missing
facts/questions remain explicit blockers.

The acquisition and structured recipients remain independent. Run
`jobpipe init` locally after backing up the intended workspace before using the
new tables (v0.6.4 adds `opportunity_action_receipts`). MCP never creates or migrates a database. The v1 sidecar needs no
change to the v1 acquisition or structured schemas.

## Durable campaign evidence

The v0.4.0 integration evidence is retained under
`.jobpipe/integration-evidence/neon-crawler-v0.4.0/`. It contains the ten
acquisition/structured export slices, final 344-row intelligence sidecar, and
producer acceptance report. Bundle checksum files are preserved. Producer and
recipient SQLite databases, profiles, and crawler runtime state are not copied.
Retained acquisition content follows the producer's `retained` and no-store
policy. To remove campaign evidence, delete that one directory after its
verification report is no longer needed; this does not alter database history.
