# External acquisition staging (Job-Pipe 0.6.1)

Job-Pipe consumes Neon Crawler's producer-owned [export v1 contract](../../neon-crawler/docs/export-v1.md) as a portable artifact. It does not import or call the producer package. `jobpipe/discovery/external-acquisition-export-v1.schema.json` is the recipient's checked-in copy of the producer schema; Neon Crawler remains the contract owner.

## Recipient data boundary

The imported representation is an acquisition attempt, not an employment candidate. Job-Pipe stores source registrations, document attempts, link observations, optional retained content, import history, and three independent stream checkpoints in `external_acquisition_*` tables. These tables do not allocate discovery IDs or write `discovered_jobs`, `job_observations`, `jobs`, applications, applicant facts, follow-ups, or historical evidence. The separate structured-employment recipient now stages extracted candidates in a distinct layer; see [structured employment integration](STRUCTURED_EMPLOYMENT.md).

Attempt IDs and document IDs are preserved as opaque producer identities. Source IDs are scoped by crawl. The original, normalized, and final URLs, parent URL, crawl depth, discovery and retrieval times, HTTP status, content metadata, redirects, response cache metadata, seed provenance, link provenance, fetch state, processing state, and explicit retained-content references remain in the original JSON record. Bodies are stored as bytes by their SHA-256 content identity and never executed or fetched again.

## Validation and limits

The validator requires exactly `manifest.json`, four named JSONL streams, and `checksums.sha256`. It rejects symlinks, non-regular members, unexpected files, unsupported schema versions, unknown/missing schema fields, malformed UTF-8/JSON, record IDs outside the producer's stable-ID rules, duplicate IDs within a stream, inconsistent crawl identities, invalid base64, mismatched content lengths/hashes, checksum or inventory mismatch, and cursor regression. Integrity does not prove producer authenticity: v1 has no signature.

Resource limits follow the producer's export envelope: at most 512 MiB per stream, 1 GiB per bundle, 10,000 records per stream, and 24 MiB per JSONL line. Streams are read line by line; content decoding is bounded by the line limit. Imported content remains untrusted data. No URL is automatically fetched.

## CLI

Run from an initialized Job-Pipe workspace:

```fish
jobpipe external-acquisition validate /tmp/export
jobpipe external-acquisition import /tmp/export --json
jobpipe external-acquisition history --json
jobpipe external-acquisition documents 4b7c10222c1a448c98c842df17b6aedd --json
jobpipe external-acquisition provenance 4b7c10222c1a448c98c842df17b6aedd --json
jobpipe external-acquisition show 4b7c10222c1a448c98c842df17b6aedd d677ce7dd17abfdff66bbd97d488491c422d5c29c99dbb109f7f3d30205fd6a5 --json
jobpipe external-acquisition cursors --json
jobpipe external-acquisition stats --json
```

Validation is read-only. Import validates the full bundle before entering one SQLite `BEGIN IMMEDIATE` transaction. Conflicts, persistence failures, or cursor failures roll back records, history, and checkpoints together. An identical bundle digest is an idempotent replay. Each crawl keeps independent source, document, and link cursors; a new slice must begin at the recipient's current cursor for that stream. Content has no cursor in producer v1.

## MCP

Read-only tools expose statistics, history, cursors, bounded document listing, seed/link provenance, and one-attempt inspection. The state-changing `import_external_acquisition_bundle` tool is hidden behind `--enable-local-writes` and reads only a single directory under `.jobpipe/external-acquisition/inbox/`, selected by a bounded bundle name. Copy a reviewed export there before invoking the tool. No client-provided filesystem path, SQL, or URL is accepted.

## Migration and recovery

Run `jobpipe init` in the intended workspace. It creates the additive staging tables and leaves prior v0.6.0 records intact. MCP never initializes or migrates the database. Back up `jobpipe.db` before local initialization as for other schema changes. Interrupted transactions leave neither staged rows nor advanced cursors; repeating the unchanged completed bundle reports an idempotent replay.

## Compatibility and deferred work

Schema v1 is strict. Producer package versions may change without a schema change. A future incompatible contract needs an explicit recipient implementation and fixture. Acquisition staging itself does not extract job postings, validate open opportunities, or create application records. Structured employment integration is a separate opt-in operation. It preserves the existing Greenhouse, Lever, Gmail, and manual pathways.
