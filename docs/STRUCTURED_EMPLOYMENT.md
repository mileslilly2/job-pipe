# Structured employment integration (v0.6.2 contract; v0.6.4 recipient)

Job-Pipe reads Neon Crawler `neon-structured-records` v1 bundles offline. It
uses checked-in copies of the producer's envelope, employment and funding v1
schemas and does not require Neon Crawler at runtime. Checksums detect damaged
or altered bytes; they do not authenticate the publisher. The bundle, all
posting text and all evidence remain untrusted.

The acquisition and structured streams have separate cursor checkpoints.
Structured attempt and record IDs, extractor and schema versions, raw values,
selected and competing field evidence, and source references are staged as
immutable JSON. Conflicting payloads or cursor gaps fail the import transaction.
A missing acquisition or extraction attempt stays unresolved until the missing
slice arrives. The integration command checks the acquisition attempt's exact
crawl, document, URL, timestamp, content hash and retention state. Funding
records stay in staging; they do not enter employment discovery.

A valid individual employment observation with resolved references can enter
existing discovery projections without making a canonical job, application,
follow-up, or verified-open claim. A posting URL is evidence of a review page;
it is not automatically an application destination. The explicit review URL
allows unverified postings into the existing manual-review shortlist without
creating an application record. Explicit destination URLs
and email contacts in selected source text are reported as observed and
unverified, with their source evidence. Job-Pipe neither fetches those URLs nor
sends mail. An absent producer application URL remains unknown even when a
separate email or form is observed; destination status and URL availability are
reported independently. Publisher-reported availability and expiration evidence
are separate from current verified status. A future expiration date or HTTP success is not
proof that applications remain open. Existing discovery URL identities support
exact matches; pages with multiple structured occurrences do not use the shared
page URL as an identity. Similar titles are only duplicate suggestions.

## Local CLI

From an initialized workspace, using reviewed local artifacts:

```fish
jobpipe external-acquisition validate /tmp/acquisition-slice --json
jobpipe external-acquisition import /tmp/acquisition-slice --json
jobpipe structured-employment validate /tmp/structured-slice --json
jobpipe structured-employment import /tmp/structured-slice --json
jobpipe structured-employment integrate --json
jobpipe structured-employment inspect --json
jobpipe structured-employment stats --json
jobpipe structured-employment review CRAWL_ID RECORD_ID needs_validation "Source report reference" --json
jobpipe discovery search python --json
jobpipe discovery search --shortlist --json
jobpipe structured-employment assess 1 --json
```

Run all acquisition and structured slices in their independent cursor order.
Repeating an identical structured bundle returns its existing receipt. An
assessment uses the canonical scorer and eligibility services but treats
unverified outcomes as requiring review unless a hard restriction is established. The original canonical eligibility status and checks are retained separately; experience or seniority preferences alone are not represented as hard ineligibility.
It is not a submission authorization or a guarantee of applicant suitability.

## MCP and migration

`validate_structured_employment` reads a named directory from the fixed
`.jobpipe/external-acquisition/inbox` without writes. The read-only
`inspect_structured_employment` and `get_structured_employment_stats` tools
inspect staged evidence and source yield. `assess_structured_employment` requires
`--enable-applicant-profile-read`. `import_structured_employment` and
`integrate_structured_employment` require `--enable-local-writes`. The MCP server
does not migrate a database. Back up the intended workspace and run
`jobpipe init` locally before using the new tables. The shared role classifier now
recognizes Python engineer and Python developer titles as software engineering;
run `jobpipe discovery reindex` if existing discovery projections should reflect
that classification change. This rebuilds both FTS projections in the selected
workspace. No imported document or
application record is modified by schema installation itself; existing
initialization backfill behavior still applies.

## Known limits

The campaign producer reported 33 schema-valid employment records, of which
31 were manually confirmed and two had title/description mismatches. Schema
validity and the producer's `individual` assessment do not encode that manual
review. Consequently discovery entries must not be interpreted as those 31
confirmed records or as currently open. The source report names the Randstad
posting and Robert Half Pricing Specialist posting as needing further review.
The optional CLI `review` operation records a sourced, append-only manual content
review separately from the extracted schema status and availability. Identical
reviews replay without a new row; they never certify that a posting is open.
See [verification](VERIFICATION_V0.6.2.md) for measured campaign results,
regression checks and practical limitations.

## Intelligence sidecar sequencing

The structured v1 contract remains unchanged. Import acquisition first, import
the structured attempt and record streams next, then import the independent
intelligence v1 sidecar. Sidecar observations join by exact `record_id` and
must match all acquisition provenance fields. Each recipient has a separate
cursor and replay receipt. See [intelligence sidecar recipient](INTELLIGENCE_SIDECAR.md)
for its transaction, current projection, destination review, and commands.

The v0.4 producer campaign is retained locally under
`.jobpipe/integration-evidence/neon-crawler-v0.4.0/`; its bundle checksums and
producer report remain available for reproduction. No crawler database or
recipient database is included. Existing initialized databases need a local
`jobpipe init` after backup to install the additive v0.6.3/v0.6.4 tables. MCP never
migrates automatically.
