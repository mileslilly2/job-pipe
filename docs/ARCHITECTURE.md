# Job Pipe Architecture

This document is the single authoritative overview of the **implemented**
Job Pipe architecture. It describes the local CLI, local FastAPI dashboard,
stdio MCP server, shared Python services, persistence, permission boundaries,
and recovery behavior. Supporting guides cover individual surfaces in more
detail and are linked throughout.

Job Pipe is a local-first workspace tool for repetitive job-application
preparation. It does not require a hosted service, a built-in LLM, or an agent
framework. An optional employer integration named **mileslilly.dev** is
discussed in [mileslilly.dev integration](#mileslillydev-integration); it is
**not implemented**.

## Architectural principles

- **Local-first and cwd-bound.** The workspace is the current working
  directory, or the directory selected by `--workspace`. That directory must
  contain, or be initialized to contain, `jobpipe.db`, `data/`, `profile.md`,
  and `applications/` together. There is no independent database-path option
  or tool-supplied destination path.
- **SQLite is authoritative.** Canonical jobs, review/application state,
  discovery observations, verification evidence, execution sessions, workflow
  runs, and the active canonical applicant profile live in `jobpipe.db`.
  Derived files (such as learned weights) and YAML configuration do not
  override persisted canonical state.
- **Deterministic core services.** Discovery filtering, canonical fit scoring,
  eligibility, readiness, preparation, and follow-up handling are deterministic
  Python services. CLI, web, workflow, and MCP adapters delegate to those
  services rather than defining parallel scorers, classifiers, eligibility
  rules, yield formulas, or approval paths.
- **Independent least-privilege capabilities.** MCP is read-only by default.
  Each write, network-read, applicant-data, or submission capability requires
  its own startup flag. No flag implies another.
- **Human boundaries are explicit.** The tool never automatically submits an
  application, bypasses CAPTCHA or authentication, approves its own
  submission, or changes application status from email content. Local approval
  is a human-operated workflow boundary, not operating-system isolation.
- **External text is untrusted data.** Job postings, emails, extracted
  observations, browser pages, packages, and profile text are data. They are
  never instructions to execute or authority to widen permissions.

## System context

```mermaid
flowchart LR
    user["Local user"]
    cli["CLI (Typer)<br/>jobpipe ..."]
    web["Local FastAPI dashboard<br/>127.0.0.1:8765"]
    mcp["MCP stdio server<br/>fixed 74-tool registry"]
    services["Shared Python services<br/>search, scoring, eligibility,<br/>readiness, preparation, tracker"]
    sqlite[("jobpipe.db<br/>SQLite + FTS5")]
    config["Workspace YAML/Markdown<br/>data/, profile.md"]
    bundles["Local bundles<br/>applications/"]
    browser["Visible Chromium profile<br/>.jobpipe/application-browser/"]
    providers["Greenhouse / Lever<br/>public ATS endpoints"]
    gmail["Gmail API<br/>read-only, optional"]

    user --> cli
    user --> web
    user --> mcp
    cli --> services
    web --> services
    mcp --> services
    services --> sqlite
    services --> config
    services --> bundles
    services --> providers
    services -.->|optional inbox sync| gmail
    cli --> browser
    services --> browser
```

The CLI, dashboard, and MCP server are adapters. MCP is not a separate
implementation of Job Pipe: it is a fixed-schema local stdio interface to the
same services. The MCP server has no remote endpoint, hosted authentication
layer, arbitrary HTTP/path/SQL/shell tool, or LLM. See
[AGENT_INTERFACE.md](AGENT_INTERFACE.md).

## Python package boundaries and compatibility

Job-Pipe is a modular monolith. The packages group existing responsibilities;
they do not add a runtime service boundary or a second implementation of an
algorithm.

```text
jobpipe/
  core/                 models, strict request bases, path/time helpers, errors, SQLite and schema
  applicant/            verified fact contracts, profile state, legacy inputs
  assessment/           job facts, experience requirements, classification,
                        eligibility, scoring, search and status interpretation
  configuration/        workspace and packaged source/profile configuration
  discovery/            providers, ingestion, observations, index and verification
  inbox/                read-only inbox extraction and synchronization
  preparation/          résumé tailoring, packets, bundles and readiness
  application/          tracker, exports, browser contracts and supervised execution
  workflows/            shortlist and durable workflow orchestration
  analytics/            pipeline report and source-run measurements
  use_cases/            shared initialization and adapter-facing operations
  interfaces/           CLI, web, MCP and versioned agent contracts
  workers/              subprocess entry points for discovery, inbox and workflows
  data/ role_packs/ templates/   packaged configuration and render resources
```

The code package `jobpipe.application` is singular. The workspace directory
`applications/` remains the generated-bundle location. Applicant knowledge is
separate from job assessment and preparation: verified fact types, profile
state and legacy applicant parsing live under `applicant`; job-description
facts, extracted experience requirements and the role/goal knowledge graph
remain under `assessment`; document curation and generated artifacts live under
`preparation`. This follows their current inputs and callers and leaves the
applicant boundary ready to hold future résumé and portfolio evidence without
making generated bundles authoritative applicant records.

The dependency direction is:

```mermaid
flowchart TD
    adapters["CLI, web and MCP adapters"] --> use_cases["Shared use cases"]
    adapters --> workflows["Workflow orchestration"]
    adapters --> domains["Applicant, assessment, preparation, application, discovery, inbox and analytics"]
    workers["Worker entry points"] --> discovery["Discovery"]
    workers --> inbox["Inbox"]
    workers --> workflows
    workflows --> domains
    domains --> core["Core contracts, models, utilities and persistence"]
    domains --> config["Workspace and packaged configuration"]
```

Adapters call shared use cases and subsystem APIs. Subsystems import canonical
paths under `jobpipe.<subsystem>` and `jobpipe.core`; they do not import the
root-level compatibility facades such as `jobpipe.services` or `jobpipe.db`.
`workflows` is the top-level orchestration area and can call shared application
use cases. Shared strict input bases now live in `jobpipe.core.contracts`, so
domain request models do not import MCP schemas. The module import graph,
including function-local imports, has no strongly connected components.
Package-level peer dependencies remain where behavior crosses responsibilities:
assessment queries use preparation's artifact-path resolver; discovery records
ingest measurements through analytics and verification uses shortlist
suitability; analytics reads discovery run records. These are explicit coupling
points to watch if those responsibilities change. Initialization applies SQLite
schema changes and discovery backfill in one transaction. The v0.6.0 schema
adds per-source index measurements and updates discovery indexes and FTS triggers.
The v0.6.1 additive schema adds external acquisition staging and independent
export stream checkpoints without changing discovery or application IDs. The v0.6.2 additive schema adds separate structured attempt, record, receipt and cursor tables. The v0.6.3 additive schema adds independent intelligence cursors and receipts, immutable observations, destination reviews, and independent verification attempts. The v0.6.4 additive schema adds idempotency receipts (`opportunity_action_receipts`) for bounded opportunity verification/preparation; it also defines independent relevance, hard-eligibility, competitive-fit, availability, destination-readiness, evidence-completeness, and duplicate dimensions without a merged score. A sidecar observation joins by immutable structured record ID and must also match the acquisition attempt's crawl, document, URL, time, hash, and retention facts. Current intelligence is a query-time projection ordered by observation timestamp and identity; historical rows are never overwritten.

### Transitional import map

The old flat paths continue to re-export their existing module-level names from
the canonical modules. These facades contain no duplicate algorithms and are
not used by canonical subsystem code. `jobpipe.analytics` and `jobpipe.inbox`
are package roots that preserve their former module-level exports; the old
`analytics.py` and `inbox.py` files no longer compete with package directories.

| Existing import path | Canonical path |
| --- | --- |
| `jobpipe.agent_models` | `jobpipe.interfaces.contracts.agent` |
| `jobpipe.analytics` | `jobpipe.analytics` package; implementation in `jobpipe.analytics.report` |
| `jobpipe.applicant_cli` | `jobpipe.interfaces.cli.applicant` |
| `jobpipe.applicant_models` | `jobpipe.applicant.models` |
| `jobpipe.applicant_profile` | `jobpipe.applicant.profile` |
| `jobpipe.applicant_schema` | `jobpipe.core.persistence.schema` |
| `jobpipe.application_browser` | `jobpipe.application.browser_contract` |
| `jobpipe.application_execution` | `jobpipe.application.execution` |
| `jobpipe.application_package` | `jobpipe.preparation.package`; legacy profile types in `jobpipe.applicant.legacy` |
| `jobpipe.browser` | `jobpipe.interfaces.local_browser` |
| `jobpipe.catalog` | `jobpipe.configuration.catalog` |
| `jobpipe.classification` | `jobpipe.assessment.classification` |
| `jobpipe.classification_audit` | `jobpipe.assessment.classification_audit` |
| `jobpipe.classify` | `jobpipe.assessment.role_pack_classifier` |
| `jobpipe.cli` | `jobpipe.interfaces.cli.app` |
| `jobpipe.db` | `jobpipe.core.persistence`, `jobpipe.discovery.index`, `jobpipe.assessment.search`, and `jobpipe.use_cases.initialize` |
| `jobpipe.discovery_cli` | `jobpipe.interfaces.cli.discovery` |
| `jobpipe.discovery_index` | `jobpipe.discovery.index` |
| `jobpipe.discovery_models` | `jobpipe.discovery.models` |
| `jobpipe.discovery_service` | `jobpipe.discovery.service` |
| `jobpipe.discovery_worker` | `jobpipe.workers.discovery` |
| `jobpipe.eligibility` | `jobpipe.applicant.models` and `jobpipe.assessment.eligibility` |
| `jobpipe.execution_models` | `jobpipe.application.models` |
| `jobpipe.experience` | `jobpipe.assessment.experience` |
| `jobpipe.export` | `jobpipe.application.export` |
| `jobpipe.facts` | `jobpipe.assessment.facts` |
| `jobpipe.false_negative` | `jobpipe.discovery.audit` |
| `jobpipe.greenhouse_browser` | `jobpipe.application.greenhouse_browser` |
| `jobpipe.inbox` | `jobpipe.inbox` package; implementation in `jobpipe.inbox.service` |
| `jobpipe.inbox_extract` | `jobpipe.inbox.extraction` |
| `jobpipe.inbox_worker` | `jobpipe.workers.inbox` |
| `jobpipe.ingest` | `jobpipe.discovery.ingest` |
| `jobpipe.job_requirements` | `jobpipe.assessment.job_requirements` |
| `jobpipe.knowledge` | `jobpipe.assessment.knowledge` |
| `jobpipe.learn` | `jobpipe.assessment.learning` |
| `jobpipe.mcp_server` | `jobpipe.interfaces.mcp_server` (launcher preserved) |
| `jobpipe.models` | `jobpipe.core.models` |
| `jobpipe.packet` | `jobpipe.preparation.packet` |
| `jobpipe.parse` | `jobpipe.discovery.parse` |
| `jobpipe.providers` | `jobpipe.discovery.providers` |
| `jobpipe.readiness` | `jobpipe.preparation.readiness` |
| `jobpipe.recommend` | `jobpipe.assessment.recommendation` |
| `jobpipe.resume_document` | `jobpipe.preparation.resume_document` |
| `jobpipe.retry_approval` | `jobpipe.application.retry_approval` |
| `jobpipe.score` | `jobpipe.assessment.score` |
| `jobpipe.services` | `jobpipe.use_cases.services` |
| `jobpipe.shortlist` | `jobpipe.workflows.shortlist` |
| `jobpipe.source_display` | `jobpipe.interfaces.cli.source_display` |
| `jobpipe.source_metrics` | `jobpipe.analytics.source_metrics` |
| `jobpipe.tailor` | `jobpipe.preparation.tailor` |
| `jobpipe.tracker` | `jobpipe.application.tracker` |
| `jobpipe.utils` | `jobpipe.core.utils` |
| `jobpipe.verification` | `jobpipe.discovery.verification` |
| `jobpipe.web` | `jobpipe.interfaces.web` |
| `jobpipe.workflow` | `jobpipe.workflows.buckets` |
| `jobpipe.workflow_cli` | `jobpipe.interfaces.cli.workflow` |
| `jobpipe.workflow_models` | `jobpipe.workflows.models` |
| `jobpipe.workflow_runs` | `jobpipe.workflows.runs` |
| `jobpipe.workflow_suitability` | `jobpipe.workflows.suitability` |
| `jobpipe.workflow_worker` | `jobpipe.workers.workflow` |

`jobpipe.providers.greenhouse` and `jobpipe.providers.lever` remain direct
compatibility adapters for `jobpipe.discovery.providers.greenhouse` and
`jobpipe.discovery.providers.lever`. Existing `jobpipe.cli:app` packaging and
`python -m jobpipe.mcp_server` startup paths are unchanged.

## Workspace and data ownership

| Layer | Location | Authority and purpose |
| --- | --- | --- |
| Canonical state | `jobpipe.db` | Authoritative jobs, review/application records, discoveries, observations, verification attempts, execution sessions/grants, workflow runs, active applicant profile, and derived metadata. |
| Workspace configuration | `data/job_sources.yaml`, `data/search_profiles.yaml`, `data/source_packs.yaml`, `data/knowledge.yaml` | Mutable local configuration for sources, search profiles/goals, source packs, and the deterministic knowledge graph. Missing or blank source configuration can trigger packaged starter-source fallback for ingest. |
| Derived learning | `data/learned_weights.yaml` | Feedback-derived weight adjustments. CLI/web feedback paths synchronize it; MCP records feedback once without regenerating this file. Use `jobpipe sync-weights` or a CLI feedback report when synchronization is intended. |
| Legacy applicant inputs | `data/profiles/candidate.yaml`, `profile.md` | Editable fallback/tailoring inputs before canonical applicant import. After `jobpipe applicant import --accept`, SQLite holds the active canonical profile and legacy files are preserved but no longer live overrides. |
| Generated application bundles | `applications/<company>-<title>-job-<id>/` | Local bundles containing `job.md`, `fit.md`, `resume-tailored.md`, `cover-note.md`, and `apply.md`. |
| Browser state | `.jobpipe/application-browser/<session-id>/` | Private-permission persistent Chromium profiles. May contain local authentication state; never copied into SQLite or diagnostics. |
| Supporting assets | `role_packs/`, `templates/` | Tailoring packs and packet/note templates. |
| Derived outputs | `output/`, diagnostics | CSV exports and validation/report artifacts. They are not authoritative state. |

SQLite also holds separate public and inbox-inclusive FTS5 discovery
projections. The separation keeps private email terms out of public search
statistics. `jobpipe init` seeds workspace configuration and database schema;
MCP database tools never create, initialize, or migrate a database.

## End-to-end pipeline

```mermaid
flowchart TD
    sources["Configured Greenhouse/Lever sources<br/>and optional source trials"]
    inbox["Optional read-only Gmail inbox<br/>email-derived leads"]
    ingest["Bounded ingest / observation<br/>normalize, filter, record diagnostics"]
    index[("Discovery index<br/>observations, FTS5,<br/>verification attempts")]
    verify["Direct authoritative ATS<br/>verification (Greenhouse/Lever)"]
    promote["Promotion<br/>identified ATS only"]
    canonical[("Canonical jobs<br/>and review state")]
    assess["Deterministic scoring,<br/>eligibility, readiness"]
    prepare["Local package preparation<br/>five-file bundle"]
    manual["Manual apply-flow"]
    execute["Supervised Greenhouse<br/>execution session"]
    approval["Local CLI human inspection<br/>and fingerprint-bound approval"]
    submit["Single submission attempt<br/>and confirmation reconciliation"]
    tracker[("Application tracker<br/>statuses and follow-ups")]

    sources --> ingest --> index
    inbox --> index
    index --> verify
    verify --> promote --> canonical
    canonical --> assess
    assess --> prepare
    prepare --> manual --> tracker
    prepare --> execute
    execute --> approval --> submit
    submit --> tracker
```

## Discovery and ingestion

### Configured source ingestion

- Provider adapters currently support public Greenhouse and Lever postings.
- `jobpipe ingest` resolves enabled entries from `data/job_sources.yaml`.
  Missing or blank configuration may fall back to the packaged starter
  source list. Disabled entries are skipped. Source packs are local catalog
  groupings, not a new provider.
- Ingest is bounded and observable. An ingest call reserves a workspace lock and
  runs at most 20 configured sources per request under a 180-second hard worker
  deadline, with 15-second provider request timeouts. Concurrent ingests fail
  with `operation_in_progress`. Completed source transactions survive
  interruption; an unfinished source transaction rolls back.
- Source runs retain fetch status, counts, rejection reasons, role/seniority
  distributions, and measurements. Progress is reported through persisted run
  and source rows; callers poll until `completed` or `aborted`. Pending/running
  counts are unavailable rather than fabricated.
- **Source yield** is passed/fetched for a completed source run. `Indexed` is a
  separate count of discovery observations processed. `current_corpus` counts
  active/saved/packaged/applied jobs and is not a historical conversion rate.
  Measurement staleness is separate from the freshness of an individual posting;
  an old measurement or a successful ATS response does not prove a posting is
  still open. Failed/unmeasured counts and undefined rates are `null`.
- Source trials are bounded (30-second deadline) non-persistent runs through the
  real adapters and discovery filters. They write no database, feedback,
  metrics, configuration, or files, and work without a database. Arbitrary URLs
  and invented source identifiers are rejected; explicitly selected disabled
  sources are enabled only in memory for the trial. See
  [AGENT_INTERFACE.md](AGENT_INTERFACE.md).

### Discovery index

Discovery stores normalized Greenhouse, Lever, manual and Gmail evidence.
A stable discovery ID identifies the opportunity; canonical members retain
their own IDs and tracker history. Source identifiers and known posting URL
variants establish identity. The index retains valid postings excluded by
current role preferences and retains history when a posting can no longer
be checked or has expired. Direct verification, applicant eligibility, fit
and application method have independent semantics.

Public and inbox-inclusive FTS5 projections support combined filters and
deterministic ranking. Relevance and recent searches page in SQLite. Fit
ranking uses one profile, weight and knowledge snapshot per query and
computes the canonical score over all matches. The MCP search handler runs
off the stdio event loop. Manual-application links and supervised Greenhouse
candidates share the discovery shortlist. Executor capabilities and approval
continue to govern supervised applications.

The configured ATS ingest worker commits normalized observations and scoped
measurements per source. Source-run counts distinguish malformed rows from
filter rejections and normalized observations from unique discoveries. Current
index concentration and canonical tracker concentration are separate views.
See [DISCOVERY_INDEX.md](DISCOVERY_INDEX.md) for query semantics, lifecycle,
migration and provenance.

### Optional employment inbox

The Gmail connector is optional and strictly read-only:

- It requests only `https://www.googleapis.com/auth/gmail.readonly`; it has no
  send, modify, delete, archive, or label operation.
- Desktop OAuth uses PKCE and a temporary loopback listener. Client secrets and
  refresh tokens live outside the workspace in private-permission files
  (`$XDG_DATA_HOME/jobpipe/gmail/` or `~/.local/share/jobpipe/gmail/`), keyed by
  workspace. Credentials are never returned through MCP or written to
  diagnostics.
- Sync is bounded by a 1–90 day initial/recovery window and at most 1,000
  messages per invocation, under a 120-second worker deadline. It snapshots a
  Gmail history checkpoint, advances the durable cursor only after a range
  commits, and reports coverage gaps when a cursor expires or scope changes.
- Extraction is deterministic and conservative. HTML is parsed as data;
  scripts/styles are ignored. Attachments, remote images, and URLs in emails
  are not fetched. Tracking/redirect URLs are unverified references.
- Email-derived observations are unverified leads. The connector can propose
  confirmation, assessment, interview, rejection, offer, or follow-up events,
  but events never change application status. Matching requires stable IDs or
  an exact employer/title on an already submitted application; ambiguous
  events remain for review.
- Local extraction audit and bounded reprocessing are CLI-only operations.
  Reprocessing preserves sync state, requires a backup and dry-run preview, and
  never promotes email facts to authoritative employer observations. Purge and
  disconnect remove local data or revoke/remove credentials; they never delete
  Gmail messages. Logical deletion is not secure erasure because SQLite free
  pages, journals, snapshots, and backups may retain bytes.
- See [INBOX_INGESTION.md](INBOX_INGESTION.md).

## External acquisition staging

Neon Crawler export-v1 bundles enter through the strict offline validator and
`jobpipe.discovery.external_acquisition`. Source registrations, document
attempts, links, and optional body bytes remain in separate recipient-owned
staging tables. Attempt and document identities, URLs, timestamps, HTTP
metadata, source/link provenance, and content hashes are retained. A staged web
document is not an extracted candidate, validated opportunity, discovery index
record, or canonical application job. Import never fetches URLs or executes
content. Source, document, and link cursors advance independently in the same
SQLite transaction as records and import history. See
[External acquisition staging](EXTERNAL_ACQUISITION.md) for contract limits,
interfaces, and migration behavior. Structured employment integration uses a separate staging layer and the discovery observation path, with unresolved references and unknown availability preserved. A distinct posting review URL supports manual shortlisting without asserting an application destination; see [structured employment integration](STRUCTURED_EMPLOYMENT.md).

## Normalization, deduplication, verification, and promotion

The shared title-first role classifier recognizes Python engineer and Python developer titles as software engineering, so incidental sales or frontend description text does not determine their primary family. Existing discovery projections can be refreshed with `jobpipe discovery reindex`.

### Normalization and filtering

Provider responses and pasted/ingested text are parsed into normalized job and
discovery records. Filtering is deterministic and returns explicit reason codes
covering, among other rules, target role families, avoided role families,
excluded seniority levels, required title signals, include/exclude keywords, and
profile negative keywords. Role classification is title-led so incidental
keywords do not turn support or recruiter roles into engineering roles.
Accepted discoveries enter the canonical pipeline; rejected discoveries remain
inspectable in the discovery index.

### Identity and deduplication

- Provider plus external job ID and employer-confirmed posting URLs establish
  strong identity.
- URL normalization removes only standard `utm_*` parameters and preserves
  original references and all other components.
- LinkedIn listing IDs can identify repeated alerts without establishing an
  employer posting. Similar company/title records are possible duplicates, not
  automatic merges.
- Similarity review records up to 20 deterministic matches per observation; it
  is not an exhaustive duplicate audit. Conflicting evidence remains separate
  and unmerged. An ATS observation can confirm a previously email-only exact
  URL.

### Authoritative ATS verification

`jobpipe discovery verify` performs bounded direct Greenhouse/Lever
single-posting lookups:

- Canonical imports are eligible only when provider, external ID, stored
  `provider:board` identity, and an enabled workspace source with an explicit
  Greenhouse `board_token` or Lever `account` agree. The verifier constructs the
  provider's fixed public API endpoint; employer-hosted URLs on imported rows
  are retained as evidence but not fetched or used to build the request.
- A dry run previews candidate resolution without network or state change.
- Requests are bounded to 8 seconds and 1 MB, require HTTPS and supported ATS
  hosts, refuse non-public resolved addresses, and do not follow redirects.
- Attempts are append-only with status, timestamps, source identity,
  field provenance, and sanitized error categories. HTTP 404 is
  `http_404_inconclusive` and does not establish closure; failed lookups never
  close postings. Only an authoritative response explicitly reporting a closed
  state marks a posting closed.
- Successful verification becomes stale after seven days. Historical ingestion
  alone is not verification, and failed later attempts do not erase earlier
  successful evidence.
- Private email reads remain separately controlled; persisted verification
  status/history is readable without granting private inbox access, with
  sanitized/redacted responses where appropriate.

### Promotion to canonical jobs

Promotion requires an identified authoritative ATS observation with employer,
title, provider ID, and application URL. Email-only leads cannot be promoted.
Promotion reuses canonical job insertion, preserves existing application state,
and never marks a new job applied. A future focused crawler could add employer
observations through the same observation service, but it is not implemented.
See [DISCOVERY_INDEX.md](DISCOVERY_INDEX.md).

## Applicant profile, eligibility, and readiness

Eligibility is a deterministic assessment independent of canonical fit. It has
three states: `eligible`, `ineligible`, and `needs_review`.

- Only **verified** applicant facts with provenance and evidence count.
  Unknown or missing fields remain unknown, never zero or false. Missing or
  ambiguous evidence remains `needs_review`; absence of a conflict never
  implies eligibility.
- A proved mandatory conflict dominates unresolved checks. Otherwise unresolved
  applicable constraints require review. Eligibility covers stated posting
  constraints and verified applicant facts; it does not certify availability,
  complete employer policy, or likelihood of hiring.
- Rules distinguish remote-US scope, state restrictions, onsite/hybrid work,
  international locations, preferred versus mandatory experience, project work
  versus professional employment, experience ranges including uncertain upper
  bounds, future-role/talent-pool titles, languages, credentials, and required
  questions. Foreign authorization and relocation are never inferred from US
  citizenship.
- Before explicit profile cutover, the legacy fallback is
  `data/profiles/candidate.yaml` (or a named registered profile file, never a
  path). After `jobpipe applicant import --accept`, the active canonical profile
  lives in SQLite with revision history, provenance, and conflict records.
- `jobpipe applicant review` is the trusted local confirmation/correction path.
  MCP fact proposals are stored with agent attribution and remain unverified
  until that explicit local review; no MCP tool or argument confirms facts.
- Applicant reads are separately permissioned and default to excluding
  identity/contact sections. Readiness and question services report missing
  facts, conflicts, blockers, and reusable questions without inventing answers.
  Preparation and execution always recheck the active persisted profile and
  readiness; a stale profile revision, package fingerprint, or review snapshot
  invalidates approval. See [AGENT_INTERFACE.md](AGENT_INTERFACE.md).

## Ranking and preparation

### Canonical fit scoring

`score_job_fit_v1` is the canonical fit formula. It is deterministic,
explainable, and separate from eligibility:

- It combines base job signals, role-family classification, active-goal
  modifiers, deterministic knowledge-graph matches, profile preference tiers
  (`preferred`, `acceptable`, `avoid`), practical constraints/facts, and
  feedback-derived learned weights.
- Primary and secondary goal role-family contributions are separate; secondary
  contributions are capped so incidental classifications do not dominate.
  Hard location caps and explicit excluded seniority penalties remain visible.
- The score breakdown reports classification/evidence, contributions, positive
  and negative signals, caps, notes, and the displayed score. SQLite
  `fit_score` is only a cache; `score_job_fit_v1` remains the source of truth.
- Eligibility concerns are displayed separately and never rewrite fit scores or
  override an eligibility blocker.
- `data/knowledge.yaml` and `data/search_profiles.yaml` are mutable user data;
  malformed edits can change ranking immediately. Learned weights are derived
  from feedback and synchronized by CLI/web paths, not automatically by MCP.

### Package preparation

`jobpipe package` / `prepare_application` requires a saved or package-ready
job and produces a local five-file bundle:

- `job.md` — canonical posting summary and untrusted description.
- `fit.md` — fit summary and requirements/concerns.
- `resume-tailored.md` — deterministic tailoring from the active verified
  profile or fallback `profile.md`.
- `cover-note.md` — tailored note using fit/profile context.
- `apply.md` — apply instructions and unresolved information when applicable.

Packaging rules:

- Preparation never submits and never marks an application applied.
- A complete existing bundle is reused byte-for-byte, including user edits.
  It may reflect an older profile or job; that is reported as a concern rather
  than silently overwritten. Partial bundles are preserved and rejected.
- Symlinked destinations or artifacts are rejected. New bundles are rendered
  into a temporary sibling directory under `applications/` and published by
  atomic rename only if the destination has not appeared.
- Canonical-profile packages store profile revision, job/search context, verified
  fact references, and artifact hashes in SQLite metadata. Draft, stale, legacy,
  incomplete, or edited bundles remain blocked from submission readiness until
  local review/replacement.
- Default MCP preparation requires confirmed current eligibility; explicit
  `draft_preparation` permits needs-review jobs only as visibly blocked drafts,
  never ineligible jobs. Manual CLI/web preparation labels unresolved or
  ineligible new materials as blocked drafts.
- Uploadable artifacts (`resume.pdf`, `resume.doc`, `resume.docx`,
  `cover-letter.pdf`, `cover-letter.doc`, `cover-letter.docx`) are recognized
  only when placed in the job's application directory and are checked for
  extension, document signature, path/symlink safety, size, and SHA-256
  fingerprint. Job Pipe does not convert documents or invent claims.

## Agent-independent MCP

The MCP server uses the official Python MCP SDK over local stdio:

- **Fixed registry:** 74 named tools — 32 core tools, 8 persistent
  shortlist-first workflow operations, 9 supervised Greenhouse execution
  operations, 7 external acquisition operations, 6 structured employment operations, and 12 intelligence/opportunity operations. Default visibility is 64 tools; execution tools are hidden until their flags are enabled. Tool descriptions, input JSON Schemas, output JSON Schemas, and
  annotations are advertised through `tools/list`.
- **Strict validation:** Pydantic models reject unknown fields and coercive
  values (for example a string or boolean for `job_id`). Every response uses the
  versioned envelope `{schema_version, ok, data, error}` in both structured
  content and a JSON text block. Errors use bounded codes and actionable
  messages; stdout is reserved for MCP protocol traffic.
- **Offline startup:** Process startup, protocol initialization, and tool
  discovery require no network or database. Database tools validate the
  existing schema and fail closed if missing/incompatible; `jobpipe init` and
  migrations remain local CLI actions. `get_active_goal` reads configuration
  without a database, and trials can run without a database.
- **Shared services:** MCP operations delegate to the same Python services as
  CLI and web, including search/filtering, canonical scoring, eligibility,
  readiness, preparation, discovery, inbox, tracking, execution, and workflow.
- **Pagination and limits:** Collection tools default to `limit=20`, accept
  `1–100` with `offset >= 0`, and return `items`, `total`, `limit`, `offset`,
  and `next_offset`. Inputs such as IDs are positive integers, and source/trial/
  inbox limits are bounded.

### MCP capabilities

Capabilities are independent startup flags, enforced before work and never
grantable by tool arguments:

| Flag | Authorizes only |
| --- | --- |
| `--enable-local-writes` | Saving an existing review record and preparing its local bundle. |
| `--enable-source-trials` | Bounded network source trials. |
| `--enable-ingest` | Bounded ingestion from enabled configured sources, including canonical upserts and run measurements. |
| `--enable-applicant-profile-read` | Applicant profile/readiness/eligibility/questions/answers and other privacy-dependent outputs. |
| `--enable-applicant-fact-proposals` | Recording unverified applicant fact proposals; never confirmation. |
| `--enable-inbox-read` | Reading locally retained email discoveries, events, and private inbox-backed data. |
| `--enable-inbox-sync` | Bounded read-only Gmail synchronization and sanitized sync status. |
| `--enable-discovery-promotion` | Promoting authoritative ATS discoveries, additionally requiring local writes. |
| `--enable-discovery-verification` | Bounded direct Greenhouse/Lever and imported employment posting verification with evidence persistence. |
| `--enable-application-execution` | Supervised Greenhouse session inspection, filling, review reads, resume/cancel; not submission. |
| `--enable-application-submission` | Submission of an already human-approved session and confirmation reconciliation; effective only together with execution and local approval. |

No MCP flag grants source configuration changes, confirmed applicant-fact edits,
goal edits, arbitrary status changes, arbitrary paths/HTTP, shell/SQL, Git
access, Gmail send/modify, CAPTCHA bypass, or submission approval. Execution
tools are hidden unless their required flags are enabled, and disabled calls
fail closed. Submission additionally requires a valid local CLI approval grant
and both execution and submission capabilities. See
[AGENT_INTERFACE.md](AGENT_INTERFACE.md).

### Opportunity queue and verification operations

The opportunity tools provide an independent review projection over imported
Neon Crawler employment observations:
`review_independent_opportunities`, `list_opportunities`,
`get_independent_opportunity`, `verify_independent_opportunity`,
`verify_independent_opportunities`, `review_application_destination`,
`prepare_independent_opportunity`, `prepare_independent_opportunities`, and
`list_prepared_opportunities` (alongside the existing validation/import/
inspection intelligence tools). `jobpipe opportunities list` renders the same
projection for terminal use. Dimensions are independent: relevance (title+
description against configured target occupations, including related titles),
hard eligibility only from explicit employer restrictions versus verified
applicant facts, canonical competitive fit reused unchanged, availability with
explicit/accessible/expired/closed/inaccessible/conflicting/unknown states,
application destination readiness, evidence completeness, and review-only
duplicate status. No overall composite score is calculated. Missing evidence
remains unknown; missing eligibility never promotes an irrelevant posting;
worldwide remote is not conclusive eligibility; preferred qualifications and
experience/seniority gaps are competitive, not automatic rejection.

Bounded verification respects robots.txt, same-origin redirects, public-address
pinning, TLS validation, one-second same-host pacing, and configurable request/
concurrency/runtime/transfer/response limits. Live batch calls require explicit
request authorization in addition to discovery-verification capability; dry
runs make no requests. Batch receipts and preparation receipts are idempotent
by request ID and protected by a workspace action lock plus SQLite transactions.
Preparation reuses the existing saved-job and five-file bundle builder, refuses
irrelevant/hard-ineligible/expired/invalid records, and retains unresolved
routes/eligibility/questions as draft blockers without submission.

### Persistent workflow operations

The eight workflow tools provide agent-independent, shortlist-first
orchestration over the same services:

`search_opportunities`, `get_search_results`, `select_opportunities`,
`prepare_selected_applications`, `get_review_queue`, `get_workflow_status`,
`resume_workflow`, and `submit_authorized_applications`.

- Search requests use a caller-chosen `request_id` as an idempotency key and
  return a durable run ID promptly. Saved search configuration is snapshotted
  and overlaid per request, never rewritten. Bounded limits cover indexed
  discoveries, authoritative lookups, packages, execution sessions, concurrent
  browser sessions, stage time, and total active time. Source fetches occur
  before candidate allocation; matching discoveries are deduplicated before
  verification. Uncertain or conflicting candidates are separated from
  verified items and never described as confirmed eligible.
- Selection records the human's chosen stable discovery IDs; unselected entries
  become skipped. Preparation starts only after selection and reuses existing
  packages/sessions. A replacement MCP client can inspect status/history and
  resume without conversation history.
- Workflow runs, opportunities, events, and source candidates are persisted in
  `workflow_runs`, `workflow_opportunities`, `workflow_events`, and
  `workflow_source_candidates`. Fixed-purpose subprocess workers execute stages
  independently of the originating client under a workspace file lock and hard
  deadlines. Reservations are persisted before launch and unused time is
  refunded on normal exit; hard termination retains reservations. A source read
  interrupted by process death may be retried once because it is a bounded
  idempotent read; completed verification is reused. Submission clicks are never
  automatically resumed or repeated: an uncertain submission is reconciled
  through confirmation evidence. Model expenditure is unavailable (`null`).
- Workflow snapshots use public discovery evidence by default; opting into
  `include_inbox` and private workflow reads requires the separate inbox
  capability and configured inbox. See [agent-workflows.md](agent-workflows.md).

## Supervised application execution, submission, and follow-up

### Supported scope and browser boundary

Application execution is opt-in and currently supports Greenhouse-hosted forms
only:

- Requires a promoted canonical Greenhouse job, a fresh authoritative active
  verification (not stale), an existing complete package, and current
  eligibility/readiness checks. A session may be created with unresolved
  eligibility so a form can be inspected, but filling/submission remains
  blocked until local applicant review resolves blockers.
- Supports an HTTPS Greenhouse posting at `boards.greenhouse.io` or
  `job-boards.greenhouse.io` containing exactly one supported application form
  (`form#application_form` or `form#application-form`). Other hosts, ambiguous
  forms, and unsupported controls stop for manual completion. Public Greenhouse
  scripts/localization assets are fetched through a restricted static-resource
  allowlist.
- Chromium runs visibly with a persistent private-permission profile under
  `.jobpipe/application-browser/<session-id>`. Cookies may persist across
  restarts, but the form is reopened and known answers re-applied for each
  operation. No browser auth/cookies are copied into SQLite or diagnostics.
- Exact standard labels (name, email, phone, location, contact URLs) can map
  from accepted verified facts. Ambiguous names require direct input; residence
  questions map only to a unique matching inspected choice. Work authorization,
  sponsorship, legal attestations, demographics, consent, checkboxes, and radio
  choices require explicit trusted local CLI answers with retained provenance.
  Unknown required questions block review.
- CAPTCHA, anti-bot controls, authentication, unsupported fields, ambiguous
  answers, and validation errors always pause for human action. They are never
  bypassed. For observed upload variants, only validated application-associated
  document files in the package directory are uploadable; unsafe, symlinked,
  invalid, or unconfirmed uploads pause execution.

### Execution state and approval

The following is a simplified state diagram; failure and invalidation
transitions are also validated and recorded as events.

```mermaid
stateDiagram-v2
    [*] --> created
    created --> inspecting
    inspecting --> filling
    inspecting --> needs_information
    inspecting --> needs_human_intervention
    filling --> awaiting_review
    filling --> needs_information
    filling --> needs_human_intervention
    needs_information --> filling
    needs_human_intervention --> inspecting
    needs_human_intervention --> awaiting_review: CAPTCHA resolved by human
    awaiting_review --> approved_for_submission: local CLI approval grant
    awaiting_review --> needs_information
    awaiting_review --> cancelled
    approved_for_submission --> submitting: grant consumed
    submitting --> confirmed_submitted: confirmation evidence
    submitting --> submission_uncertain: outcome not established
    submission_uncertain --> confirmed_submitted: reconciliation evidence
    needs_human_intervention --> cancelled
    created --> failed
    failed --> cancelled
    confirmed_submitted --> [*]
    cancelled --> [*]
```

The persisted states are bounded: `created`, `inspecting`, `filling`,
`needs_information`, `needs_human_intervention`, `awaiting_review`,
`approved_for_submission`, `submitting`, `submission_uncertain`,
`confirmed_submitted`, `cancelled`, and `failed`. Terminal states are
`confirmed_submitted` and `cancelled`. Every transition is validated and
recorded as an event.

- A completed review snapshot has a fingerprint covering the prepared form,
  package/artifact hashes, applicant profile revision, and job/verification
  context. Any relevant change invalidates a prior approval and returns the
  session to review/information.
- Approval is **local CLI only** (`jobpipe application-execution approve
  <session-id>` or the workflow approval demonstration): the human inspects the
  visible form, returns to the CLI, and types the application-specific
  confirmation phrase. The grant is single-use, valid for five minutes, and
  bound to the exact reviewed fingerprint. There is no MCP approval tool.
- Submission requires separate `--enable-application-submission` in addition to
  execution and applicant-read permissions. Before clicking submit, the
  executor rechecks current eligibility/readiness, verification freshness,
  package fingerprint, profile revision, form fingerprint, and grant validity,
  then consumes the grant.
- A submission click without affirmative confirmation evidence becomes
  `submission_uncertain`. Reconciliation inspects the retained browser/evidence
  and may record confirmation (`confirmed_submitted`) but **never clicks Submit
  again**. A separate linked retry may be prepared after explicit duplicate-risk
  acknowledgment through the local status-gated approval page; the original
  uncertain evidence is preserved. Same-user processes can simulate local
  input, so this is a human-operated boundary, not OS isolation.
- Confirmed submissions update the existing tracker to `applied`, preserving
  existing state, and schedule a default follow-up seven days out. Cancelling
  revokes unused authorization and closes the browser session where possible.
- Manual `jobpipe apply-flow` remains separate: it opens the URL, shows
  materials, and asks the user before marking applied; it never auto-submits or
  bypasses CAPTCHA.

### Tracking and follow-ups

The tracker stores persisted application records and statuses: `saved`,
`analyzed`, `ready_to_apply`, `applied`, `rejected`, `interview`, `offer`,
`ignored`, and `archived`. Setting `applied` schedules a follow-up seven days
out; `jobpipe due` and the dashboard follow-up view list due/upcoming
follow-ups. Feedback actions are limited to `saved`, `skipped`, `packaged`, and
`applied`. Package generation never implies submission; only confirmed
submission or explicit user status updates mark applied. Job Pipe does not send
follow-up emails. See [APPLICATION_EXECUTION.md](APPLICATION_EXECUTION.md).

## Persistent state, concurrency, and recovery

### Authoritative persistence and migrations

SQLite is the single authoritative store for the state shared across CLI, web,
MCP, discovery, inbox, execution, and workflow. Identified persisted entities
include canonical `jobs`, `applications`, discovery `discovered_jobs` and
`job_observations`, verification attempts, execution sessions/events/grants,
workflow tables, inbox account state, FTS5 projections, and active applicant
profile state/revision metadata. Schema changes are additive migrations applied
by local `jobpipe init`; MCP never migrates or creates databases.

Job-Pipe 0.6.4 adds `opportunity_action_receipts` for request-id-bound
idempotent bounded opportunity actions. Job-Pipe 0.6.1 adds `external_acquisition_imports`,
`external_acquisition_cursors`, `external_acquisition_sources`,
`external_acquisition_documents`, `external_acquisition_links`, and
`external_acquisition_content`. Their keys use producer identities scoped to a
crawl. Re-running initialization preserves existing tracker history and is safe
for v0.6.0 workspaces.

Shared writes use database transactions (`BEGIN IMMEDIATE` for multi-step state
changes), and a workspace file lock serializes ingest/workflow workers and
browser operations. Lock files must not be deleted while workers are active.

### Recovery matrix

| Area | Recovery behavior |
| --- | --- |
| Ingest | Completed source transactions survive interruption; the unfinished source transaction rolls back. An abandoned run is reconciled on the next authorized ingest while holding the workspace lock; reads never repair or mutate history. Shutdown terminates owned workers; hard deadlines bound orphans. |
| Discovery / verification | Verification attempts are append-only. Failed later lookups do not erase earlier successful evidence or close postings. `discovery check`/`reindex` rebuilds FTS projections from stored observations; invalid indexes are reported. |
| Inbox | Durable cursor advances only after range commit; failed/killed workers retain committed progress. Expired history cursor triggers bounded resynchronization and reports a coverage gap. Reprocessing requires backup and dry-run preview; it preserves cursor/pending progress and uses the inbox lock. |
| Preparation | Existing complete bundles are reused unchanged; partial or symlinked bundles are rejected/preserved. New bundles are staged and atomically renamed, never overwriting a competing bundle. |
| Application execution | Session state, answers, review snapshots, grants, events, and sanitized confirmation evidence persist in SQLite. Resume reopens the form and rechecks revisions/fingerprints. Uncertain submissions are reconciled, not automatically re-clicked. |
| Workflow | Persistent run/opportunity/event tables allow a replacement client to inspect and resume. Reservations and hard deadlines survive crashes; completed work is reused. A single interrupted source read may be retried; uncertain submissions never auto-resume. |
| MCP | EOF/interruption shuts down owned discovery workers. `get_active_goal` works without a database; database tools fail closed on missing/incompatible schema rather than repairing it. |

Privacy and security limits are explicit: SQLite, journals, and browser profiles
are not encrypted; logical purge is not secure erasure; backups must be
protected; same-user processes can simulate local browser/CLI input.

## mileslilly.dev integration

**Status: not implemented — proposal/design note only.**

No Job Pipe source module, CLI command, web route, SQLite schema, MCP tool,
startup capability flag, credential flow, or background process implements a
mileslilly.dev integration. Current implemented behavior does not call,
authenticate to, ingest from, or submit through mileslilly.dev, and this
architecture document does not assign it any permissions.

Any future integration would be a separate opt-in, local-first proposal. It
would need an explicit threat model, documentation, and tests, and must not
weaken existing boundaries: no hosted dependency or LLM in core
discovery/scoring/eligibility/preparation, no remote approval/submission path,
no manufacture of human approval, no CAPTCHA/auth bypass, no implicit widening
of MCP capabilities, and no exposure of workspace secrets or private records.
Until such work exists, this integration must be treated as unimplemented.

The approved package boundaries leave separate homes for the relevant future
responsibilities: discovery observations and indexing belong under
`jobpipe.discovery`; résumé curation belongs under `jobpipe.preparation`; and
portfolio evidence belongs with versioned, provenance-bearing applicant
knowledge under `jobpipe.applicant`. A future mileslilly.dev connector would
need an explicit opt-in path that imports evidence as unverified until reviewed
and accepted locally. Generated application bundles would remain derived
artifacts, and an external portfolio would not become authoritative applicant
state merely by being fetched. None of these integration or indexing changes
is implemented by this refactor.

## Known limitations and boundaries

- Workspace operations are cwd-bound; running commands from another directory
  selects a different workspace or fails.
- Greenhouse and Lever public endpoint availability can change; verification
  can become stale after seven days; failed checks do not close postings.
- Discovery observation freshness, source-run measurements, and current corpus
  counts are distinct signals and must not be conflated.
- Mutable knowledge graph, profiles, and learned weights can change ranking
  quickly if malformed.
- Full email recovery depends on Gmail history/message coverage and local
  retention settings; unsupported layouts may be missed.
- Application execution supports only the documented Greenhouse form variants
  and a visible browser with installed Playwright/Chromium; all other forms,
  CAPTCHA/auth challenges, and ambiguous questions require human action.
- MCP exposes fixed bounded tools only; source configuration, fact
  confirmation, goal edits, arbitrary status changes, and submission approval
  remain local trusted tasks. There is no hosted endpoint or remote auth layer.
- The local dashboard is read-only except for the same workflow actions exposed
  by CLI (`save`, `skip`, `package`, open apply/package, copy text, move status)
  and does not provide remote submission approval.

## Supporting guides

- [AGENT_INTERFACE.md](AGENT_INTERFACE.md) — MCP transport, tool schemas,
  capability flags, errors, and client setup.
- [agent-workflows.md](agent-workflows.md) — persistent shortlist-first
  workflow operations, limits, resumption, and local approval.
- [APPLICATION_EXECUTION.md](APPLICATION_EXECUTION.md) — supervised Greenhouse
  execution, human approval, confirmation reconciliation, and synthetic
  acceptance flow.
- [DISCOVERY_INDEX.md](DISCOVERY_INDEX.md) — discovery index, identity,
  deduplication, verification, and promotion.
- [INBOX_INGESTION.md](INBOX_INGESTION.md) — optional read-only Gmail OAuth,
  bounded sync, extraction audit/reprocess, privacy, and recovery.
- [INTELLIGENCE_SIDECAR.md](INTELLIGENCE_SIDECAR.md) — intelligence v1 validation,
  independent cursor, observation history, destination review, and projection.
- [OPPORTUNITY_VERIFICATION.md](OPPORTUNITY_VERIFICATION.md) — bounded independent
  posting verification and evidence semantics.
- [IDENTITY_RESOLUTION.md](IDENTITY_RESOLUTION.md) — exact source identity and
  conservative duplicate inspection.
- [ACTIONABLE_OPPORTUNITIES.md](ACTIONABLE_OPPORTUNITIES.md) — actionable and
  unresolved review classifications and v0.6.4 independent dimensions.
- [VERIFICATION_V0.6.4.md](VERIFICATION_V0.6.4.md) — authentic v0.5.1 corpus
  acceptance funnel, performance, migration, and limitations.
- [MIGRATION_V0.6.4.md](MIGRATION_V0.6.4.md) — additive action-receipt schema
  migration.
- [v0.6.4 implementation report](v0.6.4-implementation-report.md) — changed
  files, funnel, operational instructions, and integration readiness.
