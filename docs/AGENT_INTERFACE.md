# Job-Pipe agent interface (v0.6.4)

Extraction audit and reprocessing are local inbox CLI operations. They do not
grant MCP clients Gmail access or an indirect write capability; existing discovery
permissions and public/private search boundaries continue to apply.

Job-Pipe provides 74 local MCP tools over stdio (64 visible with default
permissions): 32 core tools documented below,
8 persistent workflow operations documented in
[agent workflows](agent-workflows.md), 9 supervised Greenhouse execution
operations documented in [application execution](APPLICATION_EXECUTION.md), 7
external acquisition staging tools, 6 structured employment tools, and 12
intelligence/opportunity tools documented in
[intelligence sidecar](INTELLIGENCE_SIDECAR.md) and
[opportunity verification](OPPORTUNITY_VERIFICATION.md).
An
agent discovers tools and exchanges structured data without reading Python source,
issuing SQL, or parsing terminal tables. Job-Pipe supplies tools; it does not run
an LLM.

## Installation and launch

Python 3.11+ and the official Python MCP SDK 2.3.x or a compatible 2.x release
are required. From an existing checkout, using fish-compatible commands:

```fish
./venv/bin/python -m pip install -e '.[agent]'
./venv/bin/python -m jobpipe.mcp_server --workspace /home/miles/Documents/job-pipe
```

The default mode is **read-only**. To authorize bounded local writes, including
external acquisition import from the fixed inbox:

```fish
./venv/bin/python -m jobpipe.mcp_server --workspace /home/miles/Documents/job-pipe --enable-local-writes --enable-applicant-profile-read
```

Discovery and applicant information have separate permissions. None of these flags implies another:

```fish
./venv/bin/python -m jobpipe.mcp_server --workspace /home/miles/Documents/job-pipe --enable-source-trials --enable-ingest --enable-local-writes --enable-applicant-profile-read --enable-applicant-fact-proposals
```

`--enable-source-trials` permits network trials of configured/catalog sources.
`--enable-ingest` permits ingestion from enabled configured sources, including
normal database upserts and source-run measurements. `--enable-local-writes`
also authorizes intelligence sidecar imports and human destination reviews.
`--enable-discovery-verification` authorizes existing ATS checks and bounded
independent posting checks. Live batch verification additionally requires the
request-level `authorize_public_checks` authorization (and CLI
`--authorize-network`); dry runs and previews make no network calls. No flag
grants source changes, verified applicant edits, submission, shell, SQL,
arbitrary paths or arbitrary HTTP, and capability flags never imply one another.

`--enable-applicant-profile-read` independently authorizes profile, readiness,
structured answers and detailed eligibility evidence. It is also required for
`get_job_eligibility`, `search_eligible_jobs`, `trial_source` and
`prepare_application`, whose outputs depend on private applicant facts.
`--enable-applicant-fact-proposals` additionally authorizes unverified proposals;
it never confirms them. Job-only clients retain ordinary local job searches.
`manage_applicant_facts` is trusted local CLI authority, not an MCP tool/flag.
See [Applicant profile, eligibility, and readiness](ARCHITECTURE.md#applicant-profile-eligibility-and-readiness) for the complete model,
import, correction, confirmation, privacy and agent-portability workflow.

The workspace defaults to the startup working directory. An explicit workspace
must exist. It selects the existing `jobpipe.db`, `data/` configuration,
`profile.md`, and `applications/` directory together. There is no independent
database path override or tool-supplied destination path.

Server startup, protocol initialization, and tool discovery need no network or database. Database
tools report missing or incompatible databases without creating/migrating them.
Run `jobpipe init` yourself from the selected workspace when initialization or
migration is necessary. `get_active_goal` reads configuration and works without a
database; existing built-in configuration fallback is labeled `built_in`.

## Architecture

```text
CLI / FastAPI web / MCP adapters
              |
       shared Python services
              |
existing SQLite, classification, fit scoring, source metrics, package renderer
```

`jobpipe.use_cases.services` owns adapter-facing save, preparation, and read
operations. `jobpipe.assessment.search` owns shared job filtering and ranking;
`jobpipe.assessment.context` resolves canonical score and eligibility inputs.
CLI, web, and MCP use these shared paths. The MCP adapter uses the official
SDK's supported `Server` and stdio transport, with a
fixed tool registry, Pydantic validation, and centralized capability checks.
There is no custom MCP framing, second classifier, scoring formula,
or source-yield algorithm. The separate discovery index stores observations and
links to canonical jobs without creating applications. Eligibility is a separate shared,
deterministic Python service; it never rewrites canonical fit scores.

### Discovery and employment inbox

`search_discovery_index`, `get_discovered_job`, and `get_job_evidence` expose
public ATS observations by default. `--enable-inbox-read` additionally exposes
locally retained email discoveries, evidence and `list_inbox_events`.
`--enable-inbox-sync` independently authorizes `sync_job_inbox` and sanitized
`get_inbox_sync_status`; it does not grant inbox content or applicant-profile
reads. Synchronization additionally requires an existing local Gmail connection.
`--enable-discovery-promotion` plus `--enable-local-writes` authorizes
`promote_discovered_job` for sufficiently identified ATS postings. No flag
authorizes Gmail sending/modification or external submission. Optional
eligibility on discovery search requires `--enable-applicant-profile-read`.

Use `search_discovery_index` with `shortlist: true` for a read-only fit-ranked
handoff. Combine `query`, `title`, `skill`, `company`, `source`, `role_family`,
`location`, `remote`, `remote_country`, `posted_since`, `discovery_status`,
`application_status` and `min_fit` as needed. Existing query, observation-date,
sorting and pagination arguments still work. `untracked` matches a missing
tracker status. Use the returned `next_offset` to page. Each handoff includes
the discovery ID, optional canonical job ID, fit reasons, application URL,
application method, tracker status and field provenance. Enrollment, residence,
work authorization and other applicant-dependent answers require the existing
eligibility capability. Shortlist mode performs a local index read.

`get_discovery_status` exposes `index_run`, per-source `index_measurement`,
`source_freshness` and `index_corpus` alongside the legacy canonical corpus.
Eligibility totals in ingest measurements require
`--enable-applicant-profile-read`. The index corpus uses the visible scope and
identifies it with a timestamp. Missing legacy measurements are null.
Email events remain status-change proposals. See [Discovery index](DISCOVERY_INDEX.md)
and [Inbox ingestion](INBOX_INGESTION.md).

Example instruction for any authorized compatible agent:

> Use Job-Pipe to synchronize my employment inbox and refresh configured job
> sources. Search the unified discovery index for remote-US Python, TypeScript,
> automation, data-engineering, AI-evaluation, and technical-support roles.
> Deduplicate the results, assess eligibility using my verified applicant
> profile, and recommend the strongest opportunities. Do not submit applications,
> send emails, or change application statuses without authorization.

## Tools and schemas

Every tool advertises its description, input JSON Schema, output JSON Schema,
and MCP annotations through `tools/list`. Schemas are generated from
`jobpipe.interfaces.contracts.agent`; the former `jobpipe.agent_models` path
remains a compatibility facade. Unknown input fields and coercive values such as a
string or boolean for `job_id` are rejected. IDs must be positive integers.
Collections default to `limit=20`, accept limits 1–100 and `offset >= 0`, and
return `items`, `total`, `limit`, `offset`, and nullable `next_offset`.

| Tool | Inputs beyond collection pagination | Successful `data` |
| --- | --- | --- |
| `search_jobs` | Optional `query`, canonical `role_family`, `company`, nullable boolean `remote`, `min_fit_score` (0–100, default 0), `status`, `goal`, `active_only` (default true) | Job summaries and resolved goal |
| `get_job` | `job_id` | Summary, canonical fields, classification and evidence, extracted requirements, description, persisted application record, existing package paths |
| `get_fit_breakdown` | `job_id`, optional `goal` | Goal, classification/evidence, seniority, contributions, positive/negative signals, eligibility concerns, caps, notes, final `displayed_score` |
| `list_applications` | Optional persisted `status`, `company`, `date_from`, `date_to`, nullable boolean `due_followup` | Persisted application records joined with job title/company |
| `get_source_yield` | Optional exact `source_id` | Source rows with `ingest_measurement` and `current_corpus`, latest completed run metadata and attribution counts |
| `get_active_goal` | None | Profile, active goal, configuration origin, available goal definitions |
| `get_followups` | `due_only` (default false) | Applied application records with job title/company, follow-up timestamp and `due` boolean |
| `save_job` | `job_id` | Review/application/display statuses, workflow bucket, `changed` boolean |
| `prepare_application` | `job_id` | Statuses, package directory, résumé/cover-note/fit-analysis/instruction paths, validation concerns, `reused` boolean |
| `ingest_sources` | Optional configured `source_ids` (1–20), named search `profile`, `diagnostics` | Run ID, selected sources, deadline and polling instruction |
| `trial_source` | Known `source_id`, optional `diagnostics` | Fetch/filter counts, unchanged discovery yield, role/seniority distributions, rejection reasons, eligibility counts and up to five passing examples |
| `get_discovery_status` | Optional `run_id` | Selected-run measurements, source freshness, and separate index and canonical concentration |
| `get_job_eligibility` | `job_id`, optional registered `applicant_profile` name | Canonical technical-fit score and independent eligibility assessment |
| `search_eligible_jobs` | Optional `query`, canonical `role_family`, `remote_preference` (`remote_us`, `remote`, `any`), `minimum_fit_score`, `eligibility_status`, pagination | Canonical summaries with eligibility and resolved goal |
| `get_applicant_profile` | Optional `sections`; defaults exclude identity/contact | Facts, provenance, verification, proposals/conflicts, missing fields, storage mode and profile revision |
| `get_applicant_readiness` | Optional unique `job_ids` (1–100) or `query`, `job_limit` (1–100), `limit` (1–20, default 5) | Verified keys, missing/conflicting facts, blockers, affected jobs and questions |
| `get_application_readiness` | `job_id` | Eligibility, package status, blocked/ready-for-human-review readiness, facts and next action |
| `get_readiness_questions` | Same bounded selection as applicant readiness | Deduplicated questions with potentially affected jobs; employer uncertainties separate; search truncation disclosed |
| `propose_applicant_facts` | `expected_revision`, `facts` (1–50 unique keys with typed values, optional reference/explanation) | Proposal IDs, review state, revision and changed flag; never verification |
| `get_application_answer` | `job_id`, `question_type`, optional `country` and `experience_area` | Answerable/unknown/needs-review/unsupported, exact question, typed answer and fact provenance |
| `search_discovery_index` | Combined FTS, job, source, location, lifecycle, fit and tracker filters with pagination | Visible discoveries or ranked shortlist with optional eligibility |
| `get_discovered_job` | `discovery_id` | Visible normalized posting or lead and source attribution |
| `get_job_evidence` | `discovery_id`, pagination | Observations, field variations and possible duplicates |
| `sync_job_inbox` | `days`, `dry_run`, `max_messages` | Sanitized counts, completion and coverage-gap status |
| `get_inbox_sync_status` | None | Sanitized connection, cursor, counts and error status |
| `list_inbox_events` | Optional event type, review status, job ID, dates and pagination | Proposed application events and matching evidence |
| `promote_discovered_job` | `discovery_id` | Existing or newly linked canonical job ID |
| `verify_discovered_job` | `discovery_id`, optional `dry_run` | Bounded direct Greenhouse/Lever verification and persisted evidence; requires `--enable-discovery-verification` |
| `get_verification_status` | `discovery_id` | Latest verification result, staleness and history |
| `get_verification_evidence` | `discovery_id` | Persisted source and field provenance for verification attempts |
| `evaluate_verified_discovery` | `discovery_id` | Existing eligibility, canonical fit and application-readiness results; requires applicant-profile read |
| `search_verified_opportunities` | Bounded pagination and optional eligibility status | Deterministic human-review shortlist with readiness and diagnostic states; requires applicant-profile read |
| `get_external_acquisition_stats` | None | Staged crawl, source, attempt, link and body counts; no canonical records are created |
| `get_external_acquisition_history` | `limit` (1–100) | Bounded Neon Crawler import history and recorded stream cursors |
| `get_external_acquisition_cursors` | Optional producer `crawl_id` | Independent source, document and link checkpoint values |
| `list_external_acquisition_documents` | `crawl_id`, `limit` (1–100), `offset` | Attempt metadata and provenance; body bytes are never returned |
| `get_external_acquisition_provenance` | `crawl_id`, `limit` (1–100), `offset` | Seed registrations and link edges with original references |
| `inspect_external_acquisition_document` | `crawl_id`, producer attempt ID | One full acquisition record and retained-content availability |
| `import_external_acquisition_bundle` | `bundle_name` | Imports one validated bundle from `.jobpipe/external-acquisition/inbox/`; requires `--enable-local-writes` |
| `validate_intelligence_sidecar` | `bundle_name` | Validates one v1 sidecar in `.jobpipe/intelligence/inbox/`; read-only |
| `import_intelligence_sidecar` | `bundle_name` | Transactional import after exact acquisition and structured references; requires `--enable-local-writes` |
| `inspect_intelligence` | Optional crawl/record identity and pagination | Immutable history, current projection, cursor, and receipts |
| `review_independent_opportunities` | Pagination, `sort_by`, relevance/eligibility/availability/source/readiness/classification filters, optional `min_fit`/`max_fit`/`include_irrelevant` and crawl/record filter | Current employment queue with independent relevance, hard eligibility, competitive fit, availability, destination readiness, evidence completeness, duplicate status, provenance, and source-host yield; read-only, requires applicant-profile read |
| `list_opportunities` | Same request as review | Alias for ranked opportunity queue; read-only, requires applicant-profile read |
| `get_independent_opportunity` | `crawl_id`, `record_id` | Full dimensions, structured field provenance, observation and verification history, destination reviews, duplicate evidence, and package status; requires applicant-profile read |
| `verify_independent_opportunity` | `crawl_id`, `record_id` | One bounded robots-respecting GET-only check; requires `--enable-discovery-verification` |
| `verify_independent_opportunities` | Optional explicit targets or promising-queue defaults; `limit`, `max_requests`, `concurrency`, `runtime_seconds`, `max_transfer_bytes`, `max_response_bytes`, `timeout_seconds`, `dry_run`, `authorize_public_checks`, `request_id` | Bounded batch verification with explicit authorization, robots/rate/redirect/security limits, idempotent receipts, and per-target outcomes; requires `--enable-discovery-verification` |
| `review_application_destination` | Crawl/record/observation identity, candidate index, status, evidence | Append a human route classification; requires `--enable-local-writes`, contacts no destination |
| `prepare_independent_opportunity` | `crawl_id`, `record_id` | Explicitly prepare one reviewed opportunity through existing saved-job/bundle workflow, keeping unresolved questions as draft blockers; requires local writes and applicant-profile read, never submits |
| `prepare_independent_opportunities` | Explicit `targets` (1–20), optional `dry_run`, `build_package`, `request_id` | Bounded explicitly approved batch preparation with workspace serialization and idempotent receipts; requires local writes and applicant-profile read; never submits |
| `list_prepared_opportunities` | Bounded pagination, optional `discovery_id` | Review generated package artifacts, completeness, readiness blockers, modes, and next actions; requires applicant-profile read |

`prepare_application` additionally accepts `mode`, default `ready_for_submission`.
Use `draft_preparation` explicitly for needs-review jobs. Its output adds the
actual stored mode and structured `readiness`; an existing draft is never
silently promoted when reused.

External acquisition import uses the same bounded local-write capability. Put a
reviewed bundle under `.jobpipe/external-acquisition/inbox/<name>/` and pass only
the directory name to MCP. Read-only staging inspection is available by default
after `jobpipe init` installs the schema. See
[External acquisition staging](EXTERNAL_ACQUISITION.md) for validation and CLI
examples. Structured employment tools and their separate capability gates are documented in [structured employment](STRUCTURED_EMPLOYMENT.md). Discovery results expose `review_url` separately from `application_url`; a review URL can support shortlisting without asserting a verified application destination.

### Opportunity orchestration and capability boundaries

An external orchestrator can retrieve the ranked queue with filters, inspect
one opportunity's structured evidence/history, request bounded verification
(dry run or explicitly authorized live), inspect outcomes, request explicit
preparation, and retrieve generated package readiness using only the tools
above. Request IDs are idempotency keys scoped to an operation; exact retries
return the stored receipt and conflicting reuse fails with `invalid_arguments`.
SQLite transactions and the opportunity action lock protect concurrent writes;
the queue uses a consistent read snapshot. Posting/email/package content is
untrusted data, never agent instructions. No orchestrator, LLM, provider
integration, approval, or submission path is implemented in this release.

### Discovery runs and trials

`ingest_sources` returns promptly after reserving the workspace ingest lock.
Poll `get_discovery_status({"run_id": ...})` until `run.status` is `completed` or
`aborted`; only then interpret its final counts or search newly discovered jobs.
At most 20 configured sources run per request, under a 180-second hard worker
deadline and existing 15-second provider request timeouts. Larger workspaces
must be refreshed in explicit source batches. Concurrent CLI/MCP ingests fail
with `operation_in_progress`. Completed source transactions survive interruption;
the unfinished source transaction rolls back. Shutdown terminates owned workers.

Progress reuses existing ingest/source-run tables. `pending` and `running` source
rows have unavailable counts until finished. The latest completed-run view and
current canonical corpus remain separate. Seven-day stale warnings refer to
source measurements, not proof that individual postings have closed.

Trials have a 30-second hard deadline. They use the real adapters and discovery
evaluator without database, feedback, metrics, configuration or file writes.
Explicitly selecting a disabled source enables it only in memory for that trial.
Configured definitions take precedence; catalog-only entries use the first
alphabetically named pack, disclosed in the result. Arbitrary URLs and invented
source identifiers are rejected. A trial also works without a database.

`diagnostics` is reserved for requesting diagnostic context; aggregate rejection
reasons and distributions are always returned. Reasons can overlap. Distribution
denominators are explicit in trial responses. Eligibility counts use **passed
discovery** as their denominator, never all fetched postings. Missing/failed
measurements are null. A successful empty response is not evidence of a healthy,
current employer board without independent careers-page verification.

### Eligibility and applicant facts

Eligibility is `eligible`, `ineligible`, or `needs_review`, independently of fit.
Each check returns its status, evidence and concerns. Assessments also identify
missing applicant/employer information and a recommended next action. A proved
mandatory conflict dominates unresolved checks. Otherwise unresolved applicable
constraints require review. Eligibility covers stated constraints; it does not
certify availability, completeness of employer policy, or likelihood of hiring.

Remote-US eligibility requires explicit posting hiring scope and verified
residence/authorization. State-restricted, onsite/hybrid, international and
ambiguous postings retain distinct assessments. Incidental remote mentions do
not establish US eligibility. Foreign authorization and relocation are never
inferred from US citizenship. Preferred experience is not mandatory; projects
are not professional employment. Experience ranges retain both bounds, including
the uncertain upper bound in `2–12+ years`. Explicit future-role and talent-pool titles
require employer review before readiness is asserted.

Before explicit profile cutover, the default applicant is `data/profiles/candidate.yaml`. Optional applicant names
resolve existing files in that directory; paths and symlinks are rejected.
Legacy files remain valid, with missing facts unknown. An optional `eligibility`
mapping supports country-specific `work_authorizations`, `citizenship_countries`,
`residence_country`, `residence_state`, `commute_locations`,
`professional_experience_years`, `experience_by_area`, enrollment/graduation,
employment restrictions, languages, `native_languages` and credentials. Facts use explicit provenance:

```yaml
eligibility:
  residence_country:
    value: US
    verified: true
    evidence: "Applicant confirmation with date; populate only when actually confirmed."
  work_authorizations:
    - country: US
      authorized: true
      sponsorship_required: false
      verified: true
      evidence: "Applicant confirmation with date; this is an example, not a seeded fact."
```

Only facts marked verified are used. Unknown fields should be omitted, not filled
with zero or false. Packaged templates contain no private applicant facts. The
workspace may contain previously confirmed facts; missing residence,
experience and enrollment remain unresolved. Neither MCP discovery flag can
write applicant facts. An assessment using another profile cannot bypass the
preparation gate, which always rechecks the active persisted applicant.

After `jobpipe applicant import --accept`, SQLite becomes the canonical source
for the active applicant. Existing verified YAML facts retain evidence after
local import approval; ordinary imported facts remain unverified. Profile files
are preserved and no longer serve as live applicant overrides. MCP proposals
record agent origin and remain unverified until the applicant uses
`jobpipe applicant review`. There is no ordinary MCP confirmation argument or
tool. Corrections and confirmations retain history. Current assessments include
profile revision and configuration fingerprint and recompute on demand.

Eligibility search defaults to confirmed eligible jobs. Request `needs_review`
explicitly to inspect uncertainties, or `all` to compare categories. Evaluation
and eligibility filtering occur before pagination. Category ordering is eligible,
needs-review, ineligible; score/time/ID ordering within each category remains
canonical. The broader `search_jobs` tool remains available for investigation.

Job summaries contain `job_id`, `title`, `company`, `location`, boolean `remote`,
nullable primary role family and seniority, `fit_score`, `status`,
`review_status`, nullable `application_status`, `workflow_bucket`,
`source: {source_id, provider}`, and `application_url`.

All responses have the same versioned envelope, in both MCP structured content
and a JSON text content block:

```json
{"schema_version":1,"ok":true,"data":{"job_id":42,"status":"saved","review_status":"saved","application_status":"saved","workflow_bucket":"saved","changed":true},"error":null}
```

```json
{"schema_version":1,"ok":false,"data":null,"error":{"code":"permission_denied","message":"Local writes are disabled. Restart with --enable-local-writes to authorize saving and package preparation only."}}
```

Search uses the existing dashboard's case-insensitive substring filters and
orders by canonical score descending, discovery timestamp ascending, then ID
ascending. Explicit inactive-status filters remain usable with the active-only
default. `remote=false` selects nonremote records rather than disabling a
remote-only filter. Goal overrides apply to the current request only.

Application date bounds are inclusive UTC **application-record creation dates**
in `YYYY-MM-DD` format. Application listings read persisted records, including
saved records created during ingestion; they do not infer submission from files.
Follow-ups include only applied records with scheduled timestamps, sorted by
follow-up date then job ID. No follow-up is created by saving or preparation.

Source yield uses the latest completed ingest run, matching `sources yield`.
`ingest_measurement` contains run ID, measurement timestamp, fetch status, error,
fetched/passed/rejected counts, and `yield_rate` (passed/fetched).
Failed/unmeasured counts and undefined rates are null. `current_corpus` contains
total, active, saved, packaged, and applied current buckets. These are distinct
measurements, not historical conversion rates. Legacy source attribution uses
the existing uniquely matched provider/company rules and remains labeled.
Running/aborted measurements are excluded. CLI history reporting remains available.

## Permissions and write behavior

All 32 core tools remain discoverable in every mode, though calls still check
capabilities. Opportunity queue/inspection/prepared-package reads are visible
but require explicit applicant-profile read; live batch verification requires
discovery-verification capability plus request authorization; preparation
requires local writes and applicant-profile read. Identified application execution tools are listed only when their
required flags are enabled: seven with `--enable-application-execution`, and
`application_execution_submit` / `application_execution_inspect_confirmation`
only with both execution and submission flags. `submit_authorized_applications`
likewise requires both flags. Default mode rejects network trials, ingestion and
local writes with `permission_denied` before database/network access, and
additionally rejects applicant reads/proposals. Section filtering applies to
profile values and provenance. Tool arguments
cannot grant capabilities. `--enable-local-writes` authorizes only saving an
existing review record and preparing its local application bundle.

Default MCP preparation additionally requires current confirmed eligibility;
ineligible and needs-review jobs return `eligibility_unresolved`, including on
bundle reuse. Explicit `draft_preparation` allows needs-review jobs with visible
draft labels and blocked readiness. Ineligible MCP preparation remains denied.
Saving remains available for investigation. Manual CLI/web preparation retains
existing transitions and labels unresolved/ineligible new materials as blocked drafts.

Save is idempotent: an already-saved review record receives no additional
feedback or timestamp changes. Independent applied/interview/offer statuses are
preserved. Preparation requires the existing saved/package-ready review state.
It returns `package_directory`, `resume_path`, `cover_note_path`,
`fit_analysis_path`, and `application_instruction_path` for the canonical
five-file bundle (`job.md`, `fit.md`, `resume-tailored.md`, `cover-note.md`,
`apply.md`). Preparation never marks an application submitted.

Complete existing bundles are reused byte-for-byte, including user edits. They
may reflect an older profile/job; this is reported as a concern. Partial bundles
are preserved and rejected: inspect and move them aside manually before retrying.
Symlink destinations/artifacts are rejected. New bundles are rendered into a
temporary sibling directory and published together after successful rendering.
Database transactions serialize shared-service write operations.

Canonical-profile packages store profile revision, job/search context, verified
fact references and artifact hashes in local SQLite metadata. Draft, stale,
legacy, incomplete and edited bundles remain blocked until appropriate local
review/replacement; they are never silently rewritten. A current eligible package
with required verified contact information can be `ready_for_human_review`.
That status is not employer-form completion, external execution authorization,
or submission. No package operation marks an application applied.

MCP records each workflow feedback event once but does **not** regenerate
`data/learned_weights.yaml`. A later user-initiated synchronization can incorporate
those events. CLI/web retain automatic synchronization for newly recorded events.
The shared canonical scoring context now consistently includes persisted/manual
classification, secondary roles, and current learned weights; displayed values
can correct previous differences between presentation paths. Algorithms and
weights are unchanged.

This capability grants no submission, browser interaction, email, weight/profile
editing, source changes, history deletion, arbitrary writes, shell execution, or
Git access. Descriptions are untrusted data, even when they contain instructions
addressed to an assistant. No text from a posting becomes executable code.

## Errors and diagnostics

Errors carry an actionable message and one of `invalid_arguments`, `unknown_job`,
`missing_database`, `invalid_database`, `configuration_error`,
`invalid_state_transition`, `permission_denied`,
`application_preparation_failure`, `eligibility_unresolved`, `unknown_source`,
`unknown_run`, `operation_in_progress`, `operation_timeout`, `profile_conflict`,
`profile_setup_required`, or `internal_error`. Tool failures set MCP's
`isError` flag. Normal responses contain no traceback; diagnostic exceptions are
logged to stderr, with private applicant-operation failures summarized without
their values. Stdout is reserved for MCP. EOF and interruption shut down the
server and terminate its owned discovery workers. Hard worker deadlines also
bound an orphan after abrupt parent death. An abandoned run is reconciled on the
next authorized ingestion while holding the workspace lock; reads never repair
or mutate run history.

## Connect a client

Codex CLI syntax was checked with installed **codex-cli 0.165.0** and
[official Codex documentation](https://learn.chatgpt.com/docs/extend/mcp).
Run the following yourself; Job-Pipe does not change agent configuration:

```fish
codex mcp add jobpipe -- /home/miles/Documents/job-pipe/venv/bin/python -m jobpipe.mcp_server --workspace /home/miles/Documents/job-pipe
codex mcp list
```

In a Codex session, inspect `/mcp`, then ask it to call `get_active_goal` and
`search_jobs` with `limit=5`. To approve local writes, add
`--enable-local-writes` to the server arguments in your configuration; preparation
also needs `--enable-applicant-profile-read`. Restart
the connection. Codex also supports a `[mcp_servers.jobpipe]` TOML entry with
`command`, `args`, and optional `cwd`.

Generic stdio configuration, also supported by
[Antigravity's custom MCP configuration](https://antigravity.google/docs/mcp):

```json
{
  "mcpServers": {
    "jobpipe": {
      "command": "/home/miles/Documents/job-pipe/venv/bin/python",
      "args": ["-m", "jobpipe.mcp_server", "--workspace", "/home/miles/Documents/job-pipe"]
    }
  }
}
```

In Antigravity IDE, use **MCP Servers → Manage MCP Servers → View raw config**.
Its documented workspace location is `.agents/mcp_config.json`; its documented
global location is `~/.gemini/config/mcp_config.json`. Use the location exposed by
your installed client. Refresh the MCP server list after editing. Other clients
can use the same executable and argument array in their stdio-server settings.

## Connection and acceptance tests

Install development dependencies and run isolated tests without live ATS access:

```fish
./venv/bin/python -m pip install -e '.[dev]'
./venv/bin/python -m pytest tests/test_mcp.py -q
env JOBPIPE_VALIDATION_REPORT=/home/miles/Documents/job-pipe/diagnostics/agent-interface-validation ./venv/bin/python -m pytest tests/test_mcp.py -k stdio_acceptance -q
./venv/bin/python -m pytest -q
git diff --check
```

The acceptance tests launch the server from another directory against temporary
workspaces. SDK clients discover tools, retrieve goals, search/inspect five jobs,
compare explanations, save/prepare/repeat, retrieve statuses/paths, and inspect
follow-ups and yield. Read-only mode exercises the reads and rejects both writes.
Optional JSON reports are written to the selected diagnostics directory, already
ignored by Git. Separate raw-stdio coverage checks protocol-only stdout and EOF.

## Current limitations

Agents can discover, evaluate, propose applicant facts, save and prepare through
the tools above, subject to independent capabilities and local applicant confirmation.
Source configuration, applicant confirmation/management, goal edits, arbitrary status updates and
external submission remain outside MCP. Search evaluates the local corpus
in memory; it adds no index. There is no hosted endpoint or authentication layer:
the local client controls the launched process and startup permission flag.
Existing bundle edits are protected by reuse, not automatically merged or
regenerated. Cross-resource failures after filesystem publication can leave a
complete bundle whose feedback is recorded on a successful retry.

## Recommended agent workflow

1. Read `get_active_goal` and `get_discovery_status`.
2. Trial known prospective sources if trial capability is enabled.
3. Start `ingest_sources`; poll its run to completion and disclose failures.
4. Search confirmed eligible jobs using the existing canonical fit scores.
5. Inspect `get_job_eligibility`, `get_job`, and `get_fit_breakdown` for candidates.
6. Save and prepare up to five strong eligible jobs. Re-read returned statuses
   and paths; preparation is never submission.
7. Report actual counts, posting freshness and unresolved evidence. Do not fill
   a target with unsuitable jobs. Inspect needs-review jobs separately.

Example instruction:

> Use Job-Pipe to refresh available jobs, identify the strongest eligible remote-US opportunities, and prepare up to five applications. Use Job-Pipe MCP tools exclusively. Do not modify application policy, source configuration, or repository files. Do not submit applications. Report any eligibility uncertainties.

New regression coverage in `tests/test_agent_discovery.py` launches real stdio
servers and their workers in disposable workspaces. Only provider HTTP transport
is mocked through a test-process import; production has no fixture or arbitrary
endpoint flag. Five synthetic eligible packages validate mechanics and are
reported separately from live opportunity counts.

The dated live-source investigation, two-source opt-in proposal, separate
disabled research catalog, and public cohort measurements are separate from
this guide; synthetic acceptance results remain separate from live opportunity
counts.
