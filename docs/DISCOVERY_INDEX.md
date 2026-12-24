# Discovery index

Job-Pipe retains opportunities independently of the canonical job and
application tracker. Greenhouse and Lever ingest indexes every valid normalized
row, including postings outside the active role preferences. Existing source
filters still decide which ATS postings enter the canonical review queue.
The same index receives manual imports and optional Gmail leads.

## Data model and lifecycle

- `discovered_jobs` provides the persistent discovery ID. A discovery can
  exist before there is a canonical job. `discovery_job_members` retains
  linked canonical IDs and the primary canonical link supplies live tracker
  status. Merges retain historical rows and publish visibility-scoped
  redirects. An additive high-water mark prevents purged IDs from being reused.
- `job_observations` keeps source type, source ID, provider/document ID,
  original URLs, first-seen and last-seen timestamps, source facts, filter
  outcome and revisions. Identical reobservations update last-seen time.
  The earliest visible discovery time can predate the first index observation.
- Public and inbox-inclusive projections and FTS5 statistics are independent.
  Authoritative observations take precedence. Source references and evidence
  remain inspectable. Missing fields are `null` in search and detail.
  Greenhouse update times are separate from posting dates. Lever creation
  times are converted from milliseconds to UTC. Compensation remains source
  text. Description sections retain employer requirements, and result pages
  include a deterministic requirements extraction.
- Fit snapshots on ATS observations carry the scorer's configuration digest.
  Fit filtering and ranking use the current local profile, weights and
  knowledge catalog. Eligibility is assessed on demand against verified
  applicant facts and can return `needs_review`. A discovery filter pass,
  eligibility assessment and fit score answer different questions.
- `open` means an employer observation aged 30 days or less. Older board
  evidence becomes `stale`. An explicit expiry date produces `expired` when
  reached. Explicit authoritative closure and unavailability are retained.
  Manual imports and Gmail-only leads remain `unverified`. An absent posting,
  a failed request and an inconclusive 404 leave previous evidence intact.
  Direct verification and its seven-day freshness window are described below.

## Identity

Provider plus external ID, and established posting URLs, are strong keys.
URL comparison strips standard UTM parameters and recognizes Greenhouse board
host and embed variants and Lever show/apply variants with the same posting ID.
Unknown URL paths, parameters and fragments keep their identity semantics.
An alternate board-wide application form is weak evidence. Different IDs from
the same ATS and distinct application histories prevent automatic merging.
Similar title and employer pairs are only suggestions. Suggestions inspect
bounded windows and retain at most 20 matches per observation. Email can match
an established posting URL, and recognized LinkedIn posting IDs can correlate
alerts. ATS confirmation may join a private-first lead through a private
redirect. Source references remain in the evidence history.

## Search and manual handoff

```fish
jobpipe discovery search '"python automation"' --json
jobpipe discovery search --title engineer --skill Python --remote-country US --posted-since 2025-01-01 --shortlist --min-fit 60 --json
jobpipe discovery search --application-status applied --sort-by recent --limit 20 --offset 20
jobpipe discovery show 1 --json
jobpipe discovery status --run-id 1 --json
jobpipe discovery sources --json
jobpipe discovery check
jobpipe discovery reindex
```

FTS5 accepts words, quoted phrases and SQLite FTS expressions. `--skill` is a
literal token phrase over title and description. Title and location filters
are case-insensitive substrings. Employer, primary role family, employment type,
and filter outcome match exact labels case-insensitively. Source matches a
visible source ID. Filters combine with AND. Remote-country filtering looks for
explicit country evidence in a remote posting's location metadata. Worldwide
or unspecified text requires review. Applicant eligibility uses a distinct
assessment. Observation dates are inclusive UTC dates, and posting freshness
excludes rows whose publication date is missing.

Relevance uses FTS BM25 and discovery ID. Recent uses last observation time and
discovery ID. Fit uses the canonical score descending and discovery ID ascending.
Limit and offset apply after filtering and ordering. Fit evaluates all matches
under one configuration snapshot, so narrow filters reduce its cost. Concurrent
updates can change results between pages. Source text and requirements are
untrusted evidence.

The shortlist includes open or unverified opportunities with usable links and
excludes stale, expired, closed, unavailable and already-actioned records,
including visible dead-link reports. Unverified leads request a human link
check. Lever, employer-hosted and manual links can appear alongside potential
Greenhouse candidates. The result carries the discovery ID, nullable canonical
job ID, application URL, live tracker status, fit reasons and field provenance.
A supervised Greenhouse label identifies a potential adapter route. Actual
execution still requires authoritative verification, package, readiness and
local approval. For an untracked manual lead, use the application link for
human review or import it locally to create a tracker ID.

## Measurements and upgrade

`discovery status` and MCP `get_discovery_status` distinguish three populations.
The canonical corpus describes current tracker records. The index corpus counts
visible unique discoveries, employers, attribution by source, employer share
and availability at the reported time. Opportunities can contribute to more than
one source. An ingest run measures configured ATS responses at source commit
time. Its raw fetched count includes malformed rows. Normalized count includes
filter passes and preference rejections. Unique counts deduplicate within the
measured scope, duplicate postings are normalized minus unique, newly indexed
counts measure first public indexing, and eligibility counts cover normalized
observations with the ingest profile and applicant snapshot. The legacy run
`rejected` total includes malformed rows, while `preference_rejected` counts
well-formed records that failed the filters. Legacy runs and
failed sources have unavailable new metrics. Source freshness describes the
last successful measurement and uses a seven-day threshold. Index availability
uses posting evidence. Gmail synchronization retains its separate checkpoints
and message statistics.

Run `jobpipe init` in an existing workspace to install the additive schema and
refresh projections. The migration adds an ID high-water mark, run measurement
storage, indexes for URL and source lookup, and payload-aware FTS triggers. Migration preserves canonical IDs, application records,
notes, follow-ups, verification attempts and observation timestamps. Strong
identity reconciliation preserves canonical members and redirects; ambiguous
records stay separate. A failed migration rolls back the schema and projection
changes together. Repeating initialization is idempotent. Older observations
that were never stored cannot be recovered. Newly introduced run metrics are
available for new runs. `discovery check` validates FTS consistency and
`discovery reindex` rebuilds both search tables from retained evidence.

## Promotion

Explicit promotion requires an identified authoritative ATS observation, with
employer, title, provider ID and a usable application URL. It reuses canonical
insertion and preserves existing tracker state. Manual imports have their own
explicit local tracker path. Email-only discoveries require authoritative ATS
evidence before promotion.

```fish
jobpipe discovery promote 1 --json
```

## Direct ATS verification

`jobpipe discovery verify` supports direct Greenhouse and Lever posting URLs and
trusted canonical imports from those providers. For canonical imports, the
provider, external job ID, stored `provider:board` source identity, and an
enabled workspace source with an explicit Greenhouse `board_token` or Lever
`account` must agree. The employer-hosted URL on an imported row is retained as
evidence but is never fetched or used to construct the verification request;
the verifier builds only the provider's fixed public API endpoint. Historical
ingestion alone does not count as verification. A dry run shows whether this
association resolves without making a request or changing state.
The verifier queries the provider's public single-posting endpoint, stores an
append-only attempt with status, timestamps, source identity and extracted-field
provenance, records `last_attempted_at` separately from the successful
authoritative `verified_at`, and marks successful posting responses stale after
seven days.
Provider/network failures are recorded as `verification_error` with sanitized
categories such as `request_timeout`, `dns_resolution_error`, or
`tls_error`. HTTP 404 is recorded as `http_404_inconclusive`; it does not
establish closure. Unsupported or opaque intermediary links remain
`unresolved`. A posting is marked closed only when the authoritative response
explicitly reports a closed state. Attempts are append-only, so failed later
checks do not erase earlier successful evidence.

The verifier bounds a request to eight seconds and one megabyte, refuses
non-HTTPS or non-supported ATS hosts and non-public resolved addresses, and
does not follow redirects. It does not scrape LinkedIn or resolve email
tracking links. Candidate source and authoritative employer/board association
are separate concepts. Job-Pipe returns verification evidence separately from
email observations; it does not overwrite applicant facts or application
records. External verification through MCP requires
`--enable-discovery-verification`; persisted verification status/history is
readable without granting private inbox access.

The verified shortlist evaluates the authoritative description with the
existing eligibility assessor, canonical scorer and application-readiness
service. It preserves required and preferred qualifications separately;
missing requirements remain employer uncertainties and cannot imply an
eligibility pass. Readiness uses the existing service after explicit canonical
promotion. Before promotion, the result is blocked and recommends
`promote_discovery`. Ordering uses readiness, canonical fit score and discovery
ID; it adds no separate ranking formula. Applicant-dependent MCP evaluation
requires `--enable-applicant-profile-read`, independently of the verification
capability. Private inbox reads remain separately controlled.

## Reproducing the benchmark

```fish
./.venv/bin/python3 -m scripts.benchmark_discovery 1000 10000
```

The benchmark uses a fresh disposable SQLite workspace per size and supplies
synthetic normalized postings to the configured ingest path. It times the
initial ingest and a repeat of the same board response, then reports medians
of three broad FTS relevance and fit-ranked queries. Network time is excluded.
