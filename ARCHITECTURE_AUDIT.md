# Repository Architecture Audit: job-pipe

**Protocol:** Software Architecture Lab, Repository Audit Protocol v0.1.0

**Evidence labels used throughout:** **Observed** = directly supported by source, configuration, tests, or documentation. **Inferred** = interpretation of implementation or design intent. **Hypothesis** = claim requiring runtime or experimental verification. **Unknown** = insufficient available evidence.

---

## 0. Audit metadata

| Field | Value |
|---|---|
| Repository name | **job-pipe** (`jobpipe` Python package) |
| Repository path | Operator host: `/home/miles/Documents/job-pipe`. Inspected copy: `/tmp/orchestrator-ws-hp0t9jq_`. |
| Application version | **`0.3.2.1`** declared in `pyproject.toml:7` and `jobpipe/__init__.py:3`. Generated `jobpipe.egg-info/PKG-INFO:3` says `0.3.2`; docs include a v0.5.0 report and the recorded branch is v0.5.1. Release identity is therefore inconsistent. |
| Current Git commit | `aed2720fe31c14175ea3ab2540c198aea59f71bd` — **orchestrator-supplied**. No Git metadata exists in the workspace, so it was not independently verified. |
| Working-tree status | **17 uncommitted path(s)** as observed at discovery on 2026-12-19 — **orchestrator-supplied**. Diffs are unavailable because `.git` was intentionally excluded. |
| Audit date | 2026-12-19 |
| Model identifier | `opencode-go/subq-savant-1.4-free` |
| Protocol version | Repository Audit Protocol v0.1.0 |
| Primary programming languages | Python (63 Python files under `jobpipe/`, including providers), HTML/Jinja2 templates, YAML configuration, Markdown documentation, inline CSS. No JavaScript/TypeScript source files were observed in the inventory. |
| Repository size | **Unknown exactly.** No shell, `du`, or `wc` is available. Qualitative: medium-sized Python monorepo. Observed file counts: 63 Python files in `jobpipe/`, 44 test modules plus `tests/conftest.py`, 13 Markdown files under `docs/`, 12 templates, and multiple YAML data files. Several modules are large: `jobpipe/cli.py` (1,624 lines), `jobpipe/workflow_runs.py` (1,154), `jobpipe/greenhouse_browser.py` (1,103), `jobpipe/application_execution.py` (905), `jobpipe/inbox.py` (840), `jobpipe/discovery_index.py` (743), `jobpipe/eligibility.py` (726), `jobpipe/db.py` (708), and `jobpipe/score.py` (676). |
| Inspection scope | Read-only inspection of the current working directory only: source, tests, documentation, configuration, templates, workspace data, and selected diagnostics. No code execution, imports, compilation, dependency installation, network requests, Git operations, or file writes. |
| Limitations | Static inspection only; no tests were run; no database was opened; no live Greenhouse, Lever, Gmail, or browser behavior was exercised; no Git diff or history was available; some generated, binary, or personal workspace artifacts were deliberately not read. Runtime behavior and actual test status are therefore partly **Unknown**. |
| Excluded areas | Task-mandated exclusions: **`.jobpipe/*`**, **`*.db`**, **`*.sqlite3`**, **`output/*`**. Also not accessed: credentials, environment files, keys, virtual environments, or Git metadata. Not exhaustively read: contents of `applications/` bundles, `.playwright-cli/` logs, binary `.docx` files, most large diagnostics JSON, and every line of every test/template. |

No secrets, credential files, unrelated repositories, or Git metadata were accessed. Personal workspace values are not reproduced in this report.

---

## 1. System purpose and architectural boundaries

**Purpose (Observed).** Job Pipe is a local-first CLI, local FastAPI dashboard, and stdio MCP server for repetitive job-application preparation. It ingests job postings and optional employment-inbox leads, keeps a searchable discovery index, scores canonical fit deterministically, assesses eligibility from verified applicant facts, tracks review/application status, generates local application bundles, and supports narrowly scoped supervised Greenhouse execution without a hosted service or built-in LLM (`README.md:3`, `README.md:11-21`, `docs/ARCHITECTURE.md:9-13`).

**Intended consumers (Observed/Inferred).**

- An individual job seeker operating a local workspace.
- Local CLI users and local browser-dashboard users.
- MCP-compatible agents or clients that need bounded, typed access to the same services (`docs/ARCHITECTURE.md:74-78`, `docs/AGENT_INTERFACE.md:7-13`).
- Developers extending a deterministic local Python application.

**Core responsibilities (Observed).**

- Ingest public Greenhouse and Lever postings; optionally synchronize a read-only Gmail inbox.
- Maintain a discovery index separate from canonical jobs.
- Verify postings against authoritative ATS sources and promote identified postings.
- Classify, score, and explain fit deterministically.
- Assess eligibility and readiness separately from fit using only verified applicant facts.
- Generate reusable local application packages.
- Track application status and follow-ups.
- Support supervised Greenhouse execution with human approval and confirmation reconciliation.
- Expose the same operations through CLI, web, and MCP adapters where appropriate.

**Explicit exclusions and boundaries (Observed).**

- No hosted service, remote endpoint, built-in LLM, or agent framework in core discovery/scoring/eligibility/preparation (`docs/ARCHITECTURE.md:9-13`, `docs/ARCHITECTURE.md:74-78`).
- No MCP authority for source configuration changes, confirmed applicant-fact edits, goal edits, arbitrary status changes, arbitrary paths/HTTP, shell/SQL, Gmail send/modify, CAPTCHA bypass, or submission approval (`AGENTS.md:101`, `docs/ARCHITECTURE.md:407-413`).
- Submission is Greenhouse-only and requires a separate local CLI human approval grant (`docs/ARCHITECTURE.md:527-543`).
- The mileslilly.dev integration is explicitly **not implemented** (`docs/ARCHITECTURE.md:594-610`).

**External dependencies (Observed).**

- Public Greenhouse and Lever ATS endpoints.
- Optional read-only Gmail API with Google OAuth.
- Optional Playwright/Chromium for browser execution.
- Local OS browser, clipboard, and file-opening helpers.
- SQLite with FTS5.

---

## 2. Repository structure

| Path | Kind | Role / contents | Evidence |
|---|---|---|---|
| `jobpipe/` | Source package | 63 Python files: CLI, web, MCP, services, scoring, eligibility, readiness, discovery, inbox, execution, workflow, providers, DB, templates, packaged data and role packs. | File inventory; `pyproject.toml:36-51` |
| `jobpipe/providers/` | Source subpackage | Greenhouse and Lever fetch/normalization adapters. | `jobpipe/providers/__init__.py:14-17` |
| `jobpipe/data/` | Packaged data | Starter sources, search profiles, source packs, knowledge graph, candidate profile. | `pyproject.toml:42-51` |
| `jobpipe/templates/` | Packaged templates | Markdown/Jinja packet/note templates and web HTML templates. | `pyproject.toml:42-51` |
| `jobpipe/role_packs/` | Packaged data | Role-specific tailoring packs. | `pyproject.toml:42-51` |
| `tests/` | Test suite | 44 `test_*.py` modules plus `tests/conftest.py`; synthetic fixtures for HTML, classification gold data, and source batches. | File inventory; `tests/conftest.py:11-33` |
| `docs/` | Documentation | 13 Markdown guides/reports plus JSON/YAML source research artifacts. Includes `ARCHITECTURE.md`, agent interface, workflow, execution, discovery, inbox, applicant profile, audit, and implementation reports. | File inventory; `docs/ARCHITECTURE.md:1-7` |
| `data/` | Workspace configuration | Runtime copies of source/search/source-pack/knowledge YAML, learned weights, legacy candidate profile. | `AGENTS.md:108-119`; file inventory |
| `role_packs/`, `templates/` | Workspace configuration | Runtime copies of packaged tailoring packs and templates. | `AGENTS.md:16-26` |
| `applications/` | Generated artifacts | Seven application bundle directories plus two stray root-level resume DOCX files. Contents were not read. | File inventory |
| `diagnostics/` | Generated artifacts | Validation reports and JSON from multiple historical milestones. Ignored by Git. | `.gitignore:8`; `diagnostics/agent-interface-validation/REPORT.md:1-16` |
| `jobpipe.egg-info/` | Generated packaging metadata | Stale editable-install metadata: version `0.3.2`, old `SOURCES.txt` missing newer modules such as `application_execution.py` and `workflow_runs.py`. | `jobpipe.egg-info/PKG-INFO:1-5`; `jobpipe.egg-info/SOURCES.txt` |
| `.playwright-cli/` | Generated browser logs | Two console/page log files. Not inspected. | File inventory |
| Root files | Configuration/workspace | `.gitignore`, `AGENTS.md`, `README.md`, `profile.md`, `pyproject.toml`. | File inventory |

**Generated versus source (Observed/Inferred).** `jobpipe.db`, `.jobpipe/`, `output/`, and lock files are explicitly ignored (`.gitignore:1-10`, `.gitignore:34-35`). `diagnostics/` is also ignored (`.gitignore:8`) but is present in the copy, so it is a local artifact rather than necessarily committed source. `applications/`, `.playwright-cli/`, and `jobpipe.egg-info/` are not listed in `.gitignore`; whether they are tracked is **Unknown** without Git metadata. The generated bundles include both job-ID-suffixed and unsuffixed directory names, suggesting historical artifacts from different package-layout generations.

---

## 3. Entry points and execution lifecycle

### Public entry points

| Surface | Entry point | Evidence |
|---|---|---|
| Console script | `jobpipe = jobpipe.cli:app` | `pyproject.toml:33-34`; `jobpipe.egg-info/entry_points.txt:1-2` |
| CLI application | Typer `app`; sub-apps for `applicant`, `discovery`, `discoveries`, `inbox`, `application-execution`, `workflow` | `jobpipe/cli.py:60-70` |
| Direct CLI execution | `python -m jobpipe.cli` via `if __name__ == "__main__": app()` | `jobpipe/cli.py:1623-1624` |
| Web dashboard | `jobpipe web` → `run_web_server`; FastAPI app factory `create_app` | `jobpipe/cli.py:1272-1277`; `jobpipe/web.py:86-87`, `jobpipe/web.py:287-292` |
| MCP server | `python -m jobpipe.mcp_server --workspace ...`; `create_server` builds the fixed registry | `jobpipe/mcp_server.py:54-59`, `jobpipe/mcp_server.py:297-343` |
| Ingest worker | `python -m jobpipe.discovery_worker ingest <run-id> <lock-fd>` | `jobpipe/discovery_worker.py:11-31` |
| Inbox worker | `python -m jobpipe.inbox_worker` | `jobpipe/inbox_worker.py:9-23` |
| Workflow worker | `python -m jobpipe.workflow_worker <run-id> <task> <fd> <seconds> <sessions>` | `jobpipe/workflow_worker.py:9-21` |
| Diagnostic script | `diagnostics/source-yield-validation/validate.py` | File inventory; not a production entry point |

### Initialization

- `jobpipe init` calls `_ensure_workspace`, which creates workspace directories, initializes/migrates SQLite, and seeds missing packaged assets (`jobpipe/cli.py:128-143`, `jobpipe/cli.py:554-557`).
- `db.init_database` executes the base schema, applicant schema, discovery schema, execution schema, and workflow schema; then applies ad hoc additive migrations and backfills discovery membership (`jobpipe/db.py:202-217`).
- Many non-`init` CLI commands also call `_ensure_workspace`, so they can create directories, migrate the database, and reconcile discovery state as a side effect (`jobpipe/cli.py:128-143`; examples `jobpipe/cli.py:560-565`, `jobpipe/cli.py:722-755`, `jobpipe/cli.py:1176-1180`).
- MCP startup does **not** open a database: `main` validates only that `--workspace` is a directory, changes into it, and application modules are imported inside `create_server` (`jobpipe/mcp_server.py:61-69`, `jobpipe/mcp_server.py:312-314`). Database tools call `services.validate_database` later (`jobpipe/mcp_server.py:171-172`).

### Execution lifecycle

- **CLI:** one-shot Typer command, sometimes interactive (`review`, `batch-review`, `apply-flow`, `application-execution answer/approve`) (`jobpipe/cli.py:951-1009`, `jobpipe/cli.py:469-551`, `jobpipe/cli.py:880-921`).
- **Web:** `uvicorn.run(create_app(), host, port)` blocks until shutdown (`jobpipe/web.py:287-292`). No authentication layer or CSRF middleware is present.
- **MCP:** async stdio server; `call_tool` validates capabilities, validates arguments with Pydantic JSON mode, dispatches to shared services, and returns the versioned envelope (`jobpipe/mcp_server.py:149-291`). On shutdown it stops discovery and inbox workers (`jobpipe/mcp_server.py:329-338`).
- **Ingest:** parent acquires a workspace file lock, creates a persisted run, launches a child that inherits the lock, and a daemon watcher enforces the 180-second deadline (`jobpipe/discovery_service.py:165-197`, `jobpipe/discovery_service.py:200-230`).
- **Workflow:** parent reserves active time under `.jobpipe/workflow.lock`, launches a detached worker with the inherited lock FD, and returns promptly (`jobpipe/workflow_runs.py:69-83`, `jobpipe/workflow_runs.py:101-120`). The worker sets `SIGALRM` and exits hard on deadline (`jobpipe/workflow_worker.py:11-17`).
- **Inbox sync:** MCP/CLI launches `inbox_worker`, communicates with a 120-second timeout, and kills it on timeout (`jobpipe/inbox.py:571-601`).

### Shutdown and recovery

- MCP shutdown stops owned discovery and inbox workers (`jobpipe/mcp_server.py:334-338`).
- Ingest reconciliation aborts abandoned `running` runs on the next authorized ingest while holding the lock (`jobpipe/discovery_service.py:207-211`).
- Workflow reservations survive hard termination; unused time is refunded only on ordinary exit (`jobpipe/workflow_runs.py:1151-1154`).
- Inbox sync persists `pending_json` and advances the durable history cursor only when a range completes (`jobpipe/inbox.py:758-768`).
- Application execution persists sessions, events, grants, review snapshots, and confirmation evidence; uncertain submissions are reconciled rather than retried (`jobpipe/application_execution.py:631-720`, `jobpipe/application_execution.py:859-882`).

---

## 4. Data flows and intermediate representations

### Representative end-to-end trace

1. **Source configuration → provider fetch.** `data/job_sources.yaml` entries are loaded as `JobSource` models; Greenhouse/Lever adapters fetch public board data and normalize it to `DiscoveredJob` (`jobpipe/ingest.py:185-225`; `jobpipe/models.py:152-176`; `jobpipe/providers/greenhouse.py:20-94`; `jobpipe/providers/lever.py:20-112`).
2. **Filtering.** `evaluate_discovered_job` applies target role families, avoided families, excluded seniority, profile negative keywords, title signals, include/positive keyword requirements, and exclusion keywords. It returns a `FilterDecision` with reason codes (`jobpipe/ingest.py:305-354`).
3. **Canonical persistence.** Accepted jobs pass through `db.insert_job`, which upserts `jobs` by `(provider, external_id)`, preserves existing review status, ensures an `applications` row, persists classification, and adds a discovery observation (`jobpipe/db.py:300-398`).
4. **Discovery indexing.** `discovery_index.add_observation` resolves strong identities, merges only when safe, records observations and projections, and refreshes the public/private FTS views (`jobpipe/discovery_index.py:227-347`, `jobpipe/discovery_index.py:434-502`).
5. **Search / shortlist.** FTS search or full shortlist projection reads discovery payloads, computes canonical fit, eligibility, link evidence, duplicates, and queue membership (`jobpipe/discovery_index.py:557-640`; `jobpipe/shortlist.py:130-236`).
6. **Verification.** A bounded direct ATS lookup validates provider identity and records append-only evidence; explicit provider closure is distinguished from HTTP 404, timeout, and other failures (`jobpipe/verification.py:70-138`, `jobpipe/verification.py:307-411`, `jobpipe/verification.py:414-455`).
7. **Promotion.** Only an identified authoritative ATS observation can create/link a canonical job (`jobpipe/discovery_index.py:718-743`).
8. **Assessment.** Canonical classification and fit scoring run; eligibility separately evaluates stated constraints against verified applicant facts; readiness combines eligibility, package state, and missing facts (`jobpipe/classification.py:26-59`, `jobpipe/score.py:297-453`, `jobpipe/eligibility.py:316-726`, `jobpipe/readiness.py:49-74`).
9. **Preparation.** `prepare_application` requires saved/package-ready state, checks eligibility, builds or reuses a five-file bundle, records feedback once, and stores package provenance when the canonical applicant profile is active (`jobpipe/services.py:291-343`; `jobpipe/application_package.py:144-196`; `jobpipe/applicant_schema.py:33-41`).
10. **Execution.** A session is created for a promoted, freshly verified Greenhouse job with an existing package. Form inspection/fill produces a review snapshot and fingerprint. A local CLI grant is single-use, five-minute, and fingerprint-bound. Submission consumes the grant before clicking and records confirmation or uncertainty (`jobpipe/application_execution.py:179-207`, `jobpipe/application_execution.py:456-585`, `jobpipe/application_execution.py:588-720`).
11. **Tracker.** Confirmed submission updates the existing application to `applied` and schedules a follow-up if absent (`jobpipe/application_execution.py:871-882`).
12. **Inbox branch.** Gmail sync extracts bounded text, writes private observations and proposed events, refreshes private projections, and never changes application status (`jobpipe/inbox.py:632-776`; `jobpipe/inbox_extract.py:336-378`).
13. **MCP envelope.** Every MCP response is validated as `{schema_version, ok, data, error}` and returned as structured content plus a JSON text block (`jobpipe/agent_models.py:107-119`; `jobpipe/mcp_server.py:266-291`).

### Persistence schemas

| Layer | Main tables / structures | Evidence |
|---|---|---|
| Canonical jobs and tracker | `jobs`, `job_analysis`, `job_classifications`, `application_packets`, `applications`, `feedback`, `ingest_runs`, `source_run_stats` | `jobpipe/db.py:19-140` |
| Discovery / inbox | `discovered_jobs`, `discovery_job_members`, `discovery_link_reports`, `job_observations`, `discovery_identities`, `discovery_identity_conflicts`, `discovery_redirects`, `discovery_duplicates`, `discovery_public`, `discovery_private`, public/private FTS tables, `inbox_account`, `inbox_messages`, `inbox_events`, `discovery_verification_attempts` | `jobpipe/discovery_index.py:15-98` |
| Applicant knowledge | `applicant_profiles`, `applicant_fact_revisions`, `applicant_facts`, `application_package_provenance` | `jobpipe/applicant_schema.py:3-41` |
| Application execution | `application_execution_sessions`, `application_execution_events`, `application_submission_grants` | `jobpipe/db.py:146-188` |
| Workflow | `workflow_runs`, `workflow_opportunities`, `workflow_events`, `workflow_source_candidates` | `jobpipe/workflow_runs.py:20-42` |

### Intermediate representations and provenance

- **Provider posting:** `DiscoveredJob` carries provider identity, company/title/location, remote hints, apply/source URLs, description, posted timestamp, and employment/remote type (`jobpipe/models.py:164-176`).
- **Canonical job:** normalized `jobs` row plus persisted classification and application record (`jobpipe/db.py:20-43`, `jobpipe/db.py:65-98`).
- **Discovery observation:** source type/id, document id, URL, observed/last-seen timestamps, fingerprint, arbitrary facts JSON, filter outcome/reasons, `private`, and `authoritative` (`jobpipe/discovery_index.py:28-35`).
- **Projection:** per-discovery payload assembled from observations in authority/recency priority order, with per-field provenance, classification, availability, missing fields, sources, and filter reasons (`jobpipe/discovery_index.py:434-502`).
- **Verification attempt:** candidate sources, authoritative source, sanitized evidence, error code, timestamps, stale-after, and separate verified time (`jobpipe/discovery_index.py:91-97`, `jobpipe/verification.py:414-455`).
- **Applicant fact:** immutable revision with typed JSON value, verification status, source type/reference, evidence, previous revision, review state, reviewer, and timestamps; current pointer lives in `applicant_facts` (`jobpipe/applicant_schema.py:10-32`; `jobpipe/applicant_profile.py:76-85`).
- **Execution record:** session state, form/answers/outstanding/interventions JSON, review snapshot/fingerprint, confirmation JSON, events, and grants (`jobpipe/db.py:146-188`).
- **Workflow record:** immutable request snapshot plus mutable progress JSON, per-opportunity evaluation/preparation/selection state, events, and source-candidate staging (`jobpipe/workflow_runs.py:20-42`).

### Units and invariants

- Fit, risk, and quality are integer point scales, nominally 0–100; higher fit is better, higher risk is worse (`jobpipe/score.py:48-56`). Eligibility is categorical, not a score (`jobpipe/eligibility.py:45-57`).
- Experience is measured in years; source yield is `passed / fetched`; pagination uses item counts and zero-based offsets (`jobpipe/source_metrics.py:26-27`; `jobpipe/agent_models.py:40-42`).
- Timestamps are generally ISO 8601 UTC strings, but some legacy/provider timestamps are not parsed or normalized (`jobpipe/utils.py:26-33`; `jobpipe/providers/greenhouse.py:50-51`).
- Public and private discovery projections are separate; private email content must not enter public search (`jobpipe/discovery_index.py:434-502`; `docs/ARCHITECTURE.md:93-94`).
- `score_job_fit_breakdown` asserts that its contributions reproduce the canonical displayed score (`jobpipe/score.py:663-669`).
- `source_run_stats` has a database CHECK that `fetched = passed + rejected` and nonnegative counts (`jobpipe/db.py:121-137`).

---

## 5. Component dependencies and interfaces

### Layering (Observed)

```text
CLI (cli.py, applicant_cli.py, discovery_cli.py, workflow_cli.py)
Web (web.py)                       MCP (mcp_server.py)
        \                           /
         shared services (services.py, discovery_service.py,
         readiness.py, workflow_runs.py, application_execution.py)
                         |
   domain logic: score, facts, knowledge, eligibility, classification,
   discovery_index, inbox, verification, shortlist, application_package
                         |
             db.py, utils.py, providers/, templates, YAML data
```

### Interfaces and composition roots

| Element | Responsibility | Main consumers |
|---|---|---|
| `jobpipe.cli.app` | CLI composition root; registers sub-apps | Console script, `python -m jobpipe.cli` |
| `jobpipe.web.create_app` | Web adapter and route composition | `uvicorn` via `run_web_server` |
| `jobpipe.mcp_server.create_server` | MCP server, fixed tool registry, capability policy, schema validation, dispatch | MCP stdio clients |
| `jobpipe.services` | Shared job/search/save/prepare facade | CLI, web, MCP |
| `jobpipe.discovery_service` | Ingest and trial orchestration, worker management | CLI, MCP |
| `jobpipe.workflow_runs` | Durable shortlist-first workflow orchestration | CLI, MCP, worker |
| `jobpipe.application_execution` | Supervised execution state machine and approval grants | CLI, MCP, workflow |
| `jobpipe.db` | SQLite schema and persistence helpers | Nearly all layers |
| `jobpipe.score`, `jobpipe.facts`, `jobpipe.knowledge`, `jobpipe.eligibility` | Deterministic domain computations | Services, CLI, web, MCP, workflow |

### Actual dependency relationships and coupling

- `db.py` imports `discovery_index.DISCOVERY_SCHEMA` at module import (`jobpipe/db.py:143`), while `discovery_index` imports `db` lazily inside functions (for example `jobpipe/discovery_index.py:563-564`, `jobpipe/discovery_index.py:719-721`). This avoids a hard import cycle but creates a bidirectional conceptual dependency.
- `services.py` imports `application_package`, `readiness`, `workflow`, and `discovery_service` at module level (`jobpipe/services.py:13-23`, `jobpipe/services.py:386-388`), while several of those modules import services lazily inside functions (`jobpipe/application_package.py:242-247`, `jobpipe/readiness.py:14-18`, `jobpipe/workflow_runs.py:15`). The layering is therefore enforced mostly by convention, not by a strict dependency boundary.
- `workflow_runs` reaches into private execution internals: `execution._adapter()`, `execution._set`, and `execution._package_state` (`jobpipe/workflow_runs.py:360`, `jobpipe/workflow_runs.py:1085`, `jobpipe/workflow_runs.py:1114`, `jobpipe/workflow_runs.py:1147`). `retry_approval` similarly uses `execution.closing`, `execution.db`, and private session/retry helpers (`jobpipe/retry_approval.py:25`, `jobpipe/retry_approval.py:33`, `jobpipe/retry_approval.py:43-61`). This is tight coupling between orchestration and executor internals.
- `mcp_server` deliberately imports application modules inside `create_server`, preserving offline startup (`jobpipe/mcp_server.py:61-69`).
- No **hard import-time circular dependency** was observed. There are several lazy back-imports, which reduce import failures but increase action-at-a-distance.

### Documented versus implemented architecture

The high-level layering is largely implemented as documented. Discrepancies are discussed in Section 12 and include:

- The documentation says a single classifier/scorer/yield algorithm, but there are multiple role/seniority classifiers with different vocabularies and defaults.
- Submission is documented as requiring both execution and submission capabilities, but the direct MCP submit path does not explicitly require execution.
- Reprocessing is documented as requiring a backup and dry-run preview, but the implementation does not enforce a backup.

---

## 6. State transitions and scheduling

### State machines

**Tracker / application status (Observed).** There is no transition graph: every value in `ALLOWED_STATUSES` can be written from every prior state (`jobpipe/tracker.py:1-20`, `jobpipe/tracker.py:76-115`). Setting `applied` schedules a seven-day follow-up; other statuses do not clear or reschedule it (`jobpipe/tracker.py:108-115`). Repeating `applied` computes a fresh follow-up timestamp.

**Application execution (Observed).** The persisted states are `created`, `inspecting`, `filling`, `needs_information`, `needs_human_intervention`, `awaiting_review`, `approved_for_submission`, `submitting`, `submission_uncertain`, `confirmed_submitted`, `cancelled`, and `failed`. Terminal states are `confirmed_submitted` and `cancelled` (`jobpipe/application_execution.py:21-26`). `_set` validates transitions against an explicit table and records every transition as an event (`jobpipe/application_execution.py:96-117`). Key transitions include `awaiting_review → approved_for_submission` after local grant issuance and `submitting → submission_uncertain` when confirmation is not affirmative (`jobpipe/application_execution.py:588-628`, `jobpipe/application_execution.py:631-720`).

**Workflow run (Observed/Inferred).** Progress phases observed include `searching`, `awaiting_selection`, `selected`, `preparing`, and `review` (`jobpipe/workflow_runs.py:148-163`, `jobpipe/workflow_runs.py:289`, `jobpipe/workflow_runs.py:986-987`, `jobpipe/workflow_runs.py:1120-1148`). Selection is final per run; identical selection is idempotent, conflicting selection is rejected (`jobpipe/workflow_runs.py:274-296`).

**Ingest run (Observed).** `ingest_runs.status` is constrained to `running`, `completed`, or `aborted` (`jobpipe/db.py:110-119`). The worker finishes the run on normal completion; `_abort` marks unfinished sources failed and aborts the run (`jobpipe/discovery_service.py:158-179`).

**Inbox sync (Observed).** Pending JSON tracks phases such as `history` and `messages`, page tokens, IDs, changed IDs, and totals (`jobpipe/inbox.py:665-668`, `jobpipe/inbox.py:688-768`). The durable history cursor advances only when `complete` is true (`jobpipe/inbox.py:758-768`).

### Scheduling, concurrency, and ownership

| Mechanism | Scope | Evidence |
|---|---|---|
| `data/.discovery.lock` | Serializes ingest runs and is inherited by the ingest child | `jobpipe/discovery_service.py:97-107`, `jobpipe/discovery_service.py:215-230` |
| `.jobpipe/workflow.lock` | Serializes workflow stages and workflow-controlled browser work | `jobpipe/workflow_runs.py:69-83`, `jobpipe/workflow_runs.py:101-120` |
| `data/.inbox.lock` | Serializes inbox operations | `jobpipe/inbox.py:41-63` |
| SQLite `BEGIN IMMEDIATE` | Multi-step writes: save, prepare, promotion, execution, workflow, applicant revisions | `jobpipe/services.py:275-284`, `jobpipe/services.py:298-322`, `jobpipe/discovery_index.py:721-743`, `jobpipe/application_execution.py:181-183`, `jobpipe/workflow_runs.py:164-172` |
| Subprocess workers | Ingest, inbox sync, workflow stages | `jobpipe/discovery_service.py:200-230`, `jobpipe/inbox.py:571-601`, `jobpipe/workflow_runs.py:101-120` |

**Retries and idempotency (Observed).**

- Provider fetch has endpoint fallback but no per-URL retry (`jobpipe/providers/lever.py:115-139`).
- Gmail requests retry transient statuses with bounded backoff (`jobpipe/inbox.py:174-197`).
- Workflow allows one retry of an interrupted source read because it is idempotent; completed verification is reused (`jobpipe/workflow_runs.py:1093-1109`; `docs/ARCHITECTURE.md:441-445`).
- Submission is never automatically retried after an uncertain attempt (`jobpipe/application_execution.py:663-664`, `jobpipe/application_execution.py:716-720`).
- Save and preparation are idempotent through existence checks (`jobpipe/services.py:273-288`, `jobpipe/services.py:291-343`).

**Cancellation and resource ownership.**

- Ingest `stop_workers` kills and waits for owned processes and joins watchers (`jobpipe/discovery_service.py:233-244`).
- Inbox `stop_workers` terminates processes but does not wait for them (`jobpipe/inbox.py:614-629`).
- Workflow workers are intentionally detached and inherit the lock FD; the parent does not retain the `Popen` handle (`jobpipe/workflow_runs.py:113-115`). Zombie reaping is therefore not visible in code (Hypothesis: long-lived parents may accumulate zombies).
- Application execution has a global adapter singleton and per-session browser contexts (`jobpipe/application_execution.py:31-51`). Direct MCP execution calls run in `asyncio.to_thread` (`jobpipe/mcp_server.py:247-248`) without the workflow lock; concurrent direct execution calls are a concurrency risk (Hypothesis).

**Side effects of read-looking commands (Observed).** Many CLI commands call `_ensure_workspace`, which runs schema initialization, migrations, and discovery reconciliation. Examples include `show`, `score-breakdown`, `analytics`, `web`, and `export` (`jobpipe/cli.py:722-755`, `jobpipe/cli.py:1176-1180`, `jobpipe/cli.py:1272-1284`). These commands are not purely read-only even though their user-facing purpose is read-oriented.

---

## 7. Algorithms and computational complexity

No benchmarks were executed. The following are theoretical/static complexity assessments, not measured performance.

| Algorithm | Evidence | Complexity (theoretical) | Notes |
|---|---|---|---|
| Canonical fit scoring | `jobpipe/score.py:297-453` | Approximately `O(L × (P + C·A + K + S))`, where `L` is posting text length, `P` role phrases, `C` knowledge concepts, `A` aliases, `K` resume keywords, `S` skill aliases | Regex phrase checks dominate; vocabulary is small but data-driven and mutable. |
| Score breakdown | `jobpipe/score.py:594-669` | Same order as canonical scoring, with a constant factor from recomputation | Calls the canonical scorer and recomputes knowledge/facts to mirror contributions; assertion checks arithmetic. |
| Role/seniority classification | `jobpipe/classification.py:26-59`; `jobpipe/facts.py:123-269`; `jobpipe/classify.py:14-107` | `O(R × L)` for alias scans; seniority checks are near constant with regex scans | Three separate classifiers exist; defaults differ for unknown seniority. |
| Eligibility assessment | `jobpipe/eligibility.py:316-726` | Roughly `O(L × regex_patterns)` plus small loops over experience requirements and language/credential sets | Clause splitting and many regex searches; bounded by posting length. |
| Discovery similarity | `jobpipe/discovery_index.py:392-419` | `O(N_company × T²)` worst case per observation, where `T` is title length and `N_company` is same-company discoveries | `SequenceMatcher` per candidate; stops after 20 matches, but can scan many nonmatches. |
| Observation projection refresh | `jobpipe/discovery_index.py:434-502` | `O(O_d × F)` for `O_d` observations and `F` facts per observation | Called on every new/changed observation; repeated calls on one discovery can be quadratic in observation count. |
| FTS discovery search | `jobpipe/discovery_index.py:557-640` | Index-dependent for FTS match; `O(result)` for count/page; `O(N log k)` for `sort_by=fit` | `sort_by=fit` scores every matching payload and uses `heapq.nsmallest`; memory `O(k)` plus per-row payload. |
| Shortlist projection | `jobpipe/shortlist.py:203-236`, `jobpipe/shortlist.py:130-200` | `O(N × (DB point queries + eligibility + scoring + regex))`, then `O(N log N)` sort, memory `O(N)` | Main scalability bottleneck: every visible discovery is fully projected before pagination. |
| Ingest | `jobpipe/discovery_service.py:110-162` | `O(P)` postings per source plus per-observation projection/similarity costs and per-job classification/scoring | Bounded to 20 sources and 180 seconds; provider board responses are not size-capped locally. |
| Workflow search | `jobpipe/workflow_runs.py:524-602`, `jobpipe/workflow_runs.py:656-708` | Source fetch `O(P)`; schedule sort `O(C log C)`; per candidate verification/scoring bounded by request limits | Network and browser stages dominate; persisted limits cap discoveries, lookups, packages, sessions, stage time, active time. |
| ATS verification | `jobpipe/verification.py:70-138`, `jobpipe/verification.py:307-411` | One HTTPS request per candidate; response bounded to 1 MB | DNS resolution is not covered by the 8-second connection timeout. |
| Package rendering | `jobpipe/application_package.py:144-196`; `jobpipe/job_requirements.py:125-248` | Text processing plus skill/project sorting: `O(S log S + P × terms)` | Repeated requirement extraction occurs in `_fit_context`, `build_fit_summary`, and `build_resume_tailoring`. |
| DOCX rendering | `jobpipe/resume_document.py:32-58` | `O(text length)` with deterministic ZIP metadata | No external converter. |

**Resource ceilings (Observed).**

- Ingest: 20 sources, 180-second worker deadline, 15-second provider timeout (`jobpipe/discovery_service.py:30-32`; `jobpipe/providers/greenhouse.py:105`; `jobpipe/providers/lever.py:150`).
- Inbox: 1–90 days, 1,000 messages, 120-second worker deadline (`jobpipe/inbox.py:571-601`, `jobpipe/inbox.py:632-635`).
- Verification: 8-second request timeout, 1 MB response, no redirects (`jobpipe/verification.py:20-21`, `jobpipe/verification.py:116-138`).
- Source trial: 30 seconds (`jobpipe/discovery_service.py:31`, `jobpipe/discovery_worker.py:17-20`).
- Workflow limits: discoveries 1–1,000; authoritative lookups 0–1,000; packages 0–20; browser sessions 0–20; one concurrent browser session; stage 10–300 seconds; active time 10–3,600 seconds; retries fixed at zero (`jobpipe/workflow_models.py:22-32`).
- Applicant selection: up to 100 jobs; questions limit 1–20 (`jobpipe/applicant_models.py:121-134`, `jobpipe/readiness.py:91-95`).

**Potential bottlenecks (Inferred).**

- Full-corpus shortlist and dashboard decoration.
- Repeated scoring/eligibility per discovery per request.
- SQLite single-writer contention without a configured busy timeout or WAL mode.
- Observation projection refresh and similarity scans during large imports.
- Workflow browser stages and subprocess startup.
- No caching layer for canonical score context.

---

## 8. Contracts and invariants

| Contract / invariant | Where intended | Enforcement status |
|---|---|---|
| Workspace is cwd-bound; `--workspace` selects an existing directory | `docs/ARCHITECTURE.md:17-21`; `jobpipe/utils.py:36-79`; `jobpipe/mcp_server.py:312-314` | Mostly enforced at call time. **Exception:** `jobpipe/learn.py:11` captures `WEIGHTS_FILE` at import time, so changing cwd later does not update learned-weight storage (see `tests/conftest.py:11-15`). |
| Canonical fit is `score_job_fit_v1`; SQLite `fit_score` is only a cache | `docs/ARCHITECTURE.md:318-321`; `jobpipe/score.py:297-453` | Services generally recompute. **Legacy risk:** `db.shortlist_jobs` still orders by cached `jobs.fit_score`/`job_analysis.fit_score` (`jobpipe/db.py:638-658`), though the CLI imports it without using it (`jobpipe/cli.py:35`). |
| Fit scores are 0–100 and breakdown arithmetic matches displayed score | `jobpipe/score.py:48-86`, `jobpipe/score.py:663-669` | Enforced by clamping and an `AssertionError` in breakdown. |
| Eligibility is `eligible`/`ineligible`/`needs_review`, independent of fit, using only verified facts | `jobpipe/eligibility.py:45-57` | Enforced by typed facts, `_value` verified-only access, and aggregate precedence (`jobpipe/eligibility.py:310-313`, `jobpipe/eligibility.py:714-726`). Missing evidence generally remains review, not pass. |
| MCP responses use `{schema_version, ok, data, error}` | `jobpipe/agent_models.py:107-119`; `jobpipe/mcp_server.py:266-291` | Enforced by `Result.consistent_result` and output model validation. |
| MCP capabilities are independent and checked before work | `jobpipe/mcp_server.py:18-52`, `jobpipe/mcp_server.py:149-172`; `docs/ARCHITECTURE.md:388-413` | Mostly enforced. **Gap:** `application_execution_submit` and `application_execution_inspect_confirmation` check only `application_submission` (+ applicant read), not `application_execution`, even though visibility hides them unless both flags are set (`jobpipe/mcp_server.py:105-107`, `jobpipe/mcp_server.py:135-140`, `jobpipe/mcp_server.py:160-166`). |
| Packages contain five files, reuse complete bundles, reject partial/symlink bundles, publish atomically | `docs/ARCHITECTURE.md:327-360`; `jobpipe/application_package.py:126-196` | Enforced by `existing_package` and staging rename. **Race hypothesis:** destination existence is checked immediately before `rename`, leaving a TOCTOU window (`jobpipe/application_package.py:184-195`). |
| Execution submission requires a current fingerprint-bound, single-use, five-minute local grant | `jobpipe/application_execution.py:588-628`, `jobpipe/application_execution.py:631-720` | Enforced in service code by state/fingerprint/grant checks and grant consumption before submit. |
| Uncertain submission is reconciled, never automatically re-clicked | `jobpipe/application_execution.py:716-720`, `jobpipe/application_execution.py:859-868` | Enforced; `inspect_confirmation` has no submit call. |
| Discovery public/private projections are separate; email evidence never changes status | `jobpipe/discovery_index.py:434-502`; `jobpipe/inbox.py:562-567` | Enforced by separate FTS tables and event proposals. MCP private-content access is gated by inbox capability. |
| Tracker statuses are from a fixed allowlist | `jobpipe/models.py:8-18`; `jobpipe/tracker.py:32-42` | Enforced by `tracker.update_status` and CLI validation. There is no transition graph. |
| Source counts are consistent: `fetched = passed + rejected`, nonnegative | `jobpipe/db.py:121-137` | Enforced by SQLite CHECK constraints. |
| Foreign-key relationships are valid | Declared in `jobpipe/db.py`, `jobpipe/discovery_index.py`, `jobpipe/applicant_schema.py`, `jobpipe/workflow_runs.py` | **Not enforced at runtime:** `db.connect` never executes `PRAGMA foreign_keys=ON` (`jobpipe/db.py:191-199`). SQLite therefore does not enforce the declared references by default. |
| Pending/running source measurements are unavailable (`null`), not zero | `docs/ARCHITECTURE.md:145-146` | **Gap:** `get_discovery_status` returns `inserted`/`updated` from pending rows as `0` (`jobpipe/discovery_service.py:340-341`). |
| Reprocessing requires a backup and dry-run preview | `docs/ARCHITECTURE.md:202-205`; `AGENTS.md:105` | **Gap:** `inbox.reprocess` has a `dry_run` option but no backup check (`jobpipe/inbox.py:384-496`); the CLI exposes no backup requirement (`jobpipe/discovery_cli.py:200-203`). |
| Bounds are validated consistently across adapters | `jobpipe/agent_models.py:40-42`; CLI Typer options | **Partial:** MCP and Typer validate many bounds, but direct service functions sometimes do not (for example `services.search_jobs` does not validate limit/offset itself, `jobpipe/services.py:165-173`). |

**Units and coordinate systems.** Scores are integer points; experience is years; source yield is a ratio; pagination is item counts and zero-based offsets; country codes are ISO-3166 alpha-2 in applicant contracts; timestamps are mostly UTC ISO 8601, with some provider values left as opaque strings. Greenhouse/Lever API URLs are HTTPS with fixed hosts; browser execution URLs are restricted to two Greenhouse hosts.

**Preconditions and postconditions.** Examples: `prepare_application` requires saved/package-ready review state and, for default MCP use, confirmed eligibility; it postconditionally never marks applied (`jobpipe/services.py:291-343`). `issue_submission_grant` requires `awaiting_review` and the exact current fingerprint; it postconditionally creates at most one live grant (`jobpipe/application_execution.py:588-628`; unique partial index `jobpipe/db.py:187`).

---

## 9. Performance

**Existing benchmarks:** none observed. There is no benchmark suite, profiling harness, or load test.

**Documented historical timing:** `docs/v0.5.0-implementation.md:70` reports “431 passed, 1 warning in 328.71 seconds.” This is a documentation claim from a prior state, not a measurement of the current workspace, and it was not reproduced. Other historical diagnostics report 171 passed (`diagnostics/agent-interface-validation/REPORT.md:10`) and 318 passed in 418.90 seconds (`diagnostics/applicant-readiness-validation/validation-summary.json:5-11`). These numbers are inconsistent across milestones and should not be treated as current.

**Performance-sensitive decisions (Observed).**

- The shortlist loads and fully projects every visible discovery before pagination (`jobpipe/shortlist.py:219-233`).
- The web dashboard decorates every job on every request (`jobpipe/web.py:89-100`, `jobpipe/web.py:102-125`, `jobpipe/web.py:346-352`).
- CLI `list` scores every job and loads the active profile once (`jobpipe/cli.py:613-636`).
- `search_jobs` decorates all jobs, filters, then paginates (`jobpipe/services.py:165-173`).
- `build_analytics_report` decorates all jobs and computes a score breakdown for each (`jobpipe/analytics.py:110-171`, `jobpipe/analytics.py:174-206`).
- SQLite has no configured WAL mode or busy timeout (`jobpipe/db.py:191-199`), so writer contention can surface as lock errors after SQLite's default wait.
- `source_metrics.build_source_metrics` recomputes package paths and workflow buckets for every corpus job (`jobpipe/source_metrics.py:106-142`).
- Workflow search bounds work by explicit counters, but each candidate may require a network verification and full eligibility/scoring path (`jobpipe/workflow_runs.py:810-958`).

**Testable optimization hypotheses.** See experiments H3, H5, H8, H9, and H10 in Section 18.

**Resource constraints.** The application is explicitly local-first and single-workspace. There is no large-scale capacity target documented. The main resource ceilings are the workflow limits, ingest/trial/inbox deadlines, verification byte cap, and MCP pagination bounds listed in Section 7.

---

## 10. Error handling, security, and recovery

### Validation and failure propagation

- MCP inputs are validated with strict Pydantic models; unknown fields and coercive types are rejected (`docs/AGENT_INTERFACE.md:113-120`; `jobpipe/agent_models.py:17-18`).
- MCP output failures are separated from caller argument failures: validation of arguments returns `invalid_arguments`, while invalid service output returns `internal_error` (`jobpipe/mcp_server.py:268-288`).
- `ServiceError` carries a bounded code and message; MCP maps it to `AgentError` (`jobpipe/services.py:28-31`; `jobpipe/agent_models.py:102-104`).
- CLI commands typically use Typer `BadParameter` or explicit exit codes; some read commands assume an initialized database and may surface raw SQLite errors (`jobpipe/db.py:424-431`; `jobpipe/cli.py:613-636`).
- Broad catches exist at worker/CLI/browser boundaries to convert failures into sanitized states or messages (`jobpipe/mcp_server.py:283-288`; `jobpipe/discovery_service.py:158-160`; `jobpipe/greenhouse_browser.py:915-925`). Broad catches can mask programming errors, but many are deliberate containment boundaries.

### Recovery mechanisms

- Ingest: per-source transaction; completed sources survive interruption; unfinished source rolls back; abandoned runs reconciled under lock (`docs/ARCHITECTURE.md:580-582`).
- Discovery/verification: append-only attempts; failed later checks do not erase earlier success; reindex rebuilds FTS (`docs/ARCHITECTURE.md:583`; `jobpipe/discovery_index.py:698-715`).
- Inbox: durable cursor only after commit; pending progress persisted; expired cursor triggers bounded resync and coverage gap (`jobpipe/inbox.py:688-768`).
- Preparation: complete bundles reused; partial/symlink bundles rejected and preserved; new bundles staged (`jobpipe/application_package.py:126-196`).
- Execution: persisted session/events/grants; resume reopens and rechecks; uncertain submissions reconciled (`jobpipe/application_execution.py:631-720`, `jobpipe/application_execution.py:850-868`).
- Workflow: persisted runs/opportunities/events; reservations survive crashes; completed work reused; uncertain submissions never auto-resume (`jobpipe/workflow_runs.py:1088-1154`).
- MCP: database tools fail closed on missing/incompatible schema; no DB creation or migration (`jobpipe/mcp_server.py:171-172`; `jobpipe/services.py:34-49`).

### Trust boundaries

| Boundary | Trust assumption | Evidence / notes |
|---|---|---|
| Local OS user ↔ application | Same-user processes are not isolated from one another | Explicitly acknowledged for approval (`docs/ARCHITECTURE.md:542-543`, `docs/APPLICATION_EXECUTION.md:40`) |
| MCP client ↔ server | Client controls process launch and flags; server must enforce capabilities on every call | `jobpipe/mcp_server.py:297-325`; capability checks at `jobpipe/mcp_server.py:160-166` |
| Workspace files ↔ application | Mutable local YAML/Markdown/DB are semi-trusted configuration | Malformed data can change ranking; docs `docs/ARCHITECTURE.md:323-325`, `AGENTS.md:148` |
| External ATS/Gmail/browser ↔ application | External text is untrusted data, never instructions | `AGENTS.md:102`; `docs/ARCHITECTURE.md:39-41` |
| Applicant facts ↔ agent | Only verified/accepted facts count; proposals remain pending | `jobpipe/applicant_profile.py:381-383`; `jobpipe/applicant_profile.py:294-319` |
| Human approval ↔ execution | Local CLI approval is a human-operated workflow boundary, not OS isolation | `docs/ARCHITECTURE.md:527-543` |

### Permissions and consequential operations

- MCP is read-only by default; each capability is an independent startup flag (`jobpipe/mcp_server.py:18-52`; `docs/ARCHITECTURE.md:388-413`).
- Consequential operations include saving/preparing packages, ingesting from external boards, Gmail sync, discovery promotion/verification, browser execution, and submission.
- Submission requires a local CLI grant in normal paths; there is no MCP approval tool (`docs/ARCHITECTURE.md:527-536`).
- The web dashboard has no authentication layer; it can save, skip, package, move status, open URLs/folders, and copy text (`jobpipe/web.py:207-271`). It is bound to loopback, not to a single OS user.

### Security strengths (Observed)

- ATS verification uses a fixed host/path allowlist, resolves and rejects non-public addresses, pins the validated IP, preserves TLS hostname verification, limits to 8 seconds and 1 MB, and does not follow redirects (`jobpipe/verification.py:70-138`).
- Gmail access is scoped to `gmail.readonly`; credentials live outside the workspace with POSIX ownership/permission checks and `O_NOFOLLOW` reads (`jobpipe/inbox.py:29`, `jobpipe/inbox.py:66-125`).
- Greenhouse execution validates the destination host/path, uses a visible persistent profile, restricts network resources, and gates the target submission POST on a fresh in-memory permit (`jobpipe/application_browser.py:17-24`; `jobpipe/greenhouse_browser.py:436-523`, `jobpipe/greenhouse_browser.py:852-964`).
- The local retry approval server checks loopback peer, exact Host, token, Origin/Referer, form encoding, size, single use, and expiry (`jobpipe/retry_approval.py:85-97`, `jobpipe/retry_approval.py:154-207`).
- MCP error messages are bounded and sanitized; stdout is reserved for protocol traffic (`jobpipe/mcp_server.py:266-291`; `docs/AGENT_INTERFACE.md:348-362`).

### Security risks and limitations (do not treat this app as secure without runtime testing)

1. **Web dashboard lacks authentication, CSRF tokens, and Host-header allowlisting (Observed absence; Hypothesis for exploitability).** `create_app` adds no middleware or auth (`jobpipe/web.py:86-87`), and state-changing routes are plain POSTs (`jobpipe/web.py:207-271`). Loopback binding restricts remote network access but does not distinguish local users or prevent cross-origin form POSTs. A malicious page visited while the dashboard runs may be able to trigger save/skip/package/status actions. DNS-rebinding risk is also plausible without Host validation.
2. **Submission capability enforcement gap (Observed code path; Hypothesis that it can submit).** With `--enable-application-submission` and applicant read but without `--enable-application-execution`, `application_execution_submit` is hidden but still present in the registry; `call_tool` checks submission and applicant read, not execution (`jobpipe/mcp_server.py:105-107`, `jobpipe/mcp_server.py:160-166`). If an approved session and live grant already exist, the service-level `submit` path does not know about startup flags (`jobpipe/application_execution.py:631-720`). This contradicts `AGENTS.md:101` and `docs/ARCHITECTURE.md:404-405`.
3. **No SQLite foreign-key enforcement or busy timeout (Observed connection setup; Inferred consequences).** `db.connect` only sets `row_factory` (`jobpipe/db.py:191-199`). Declared FKs are not enforced by default SQLite, and concurrent writers can hit default lock timeouts.
4. **Potential URL-scheme injection in web links (Inferred).** `job_detail.html` renders `href="{{ job.apply_url }}"` and `href="{{ job.source_url }}"` (`jobpipe/templates/web/job_detail.html:46-47`). Jinja autoescaping prevents markup injection but does not restrict `javascript:` or `data:` schemes. A malicious stored URL could become an active link in the local dashboard.
5. **`add-url` fetches arbitrary user-supplied URLs without the SSRF controls used by verification (Observed).** `ingest_url` uses `urllib.request.urlopen` with no host/IP allowlist and no response-size cap (`jobpipe/ingest.py:165-181`). This is a CLI-only, local-user action, so severity depends on the threat model.
6. **Global execution adapter is not obviously thread-safe (Hypothesis).** `_adapter_instance` and its context dictionaries are module-global (`jobpipe/application_execution.py:31-51`), while MCP execution tools run in threads (`jobpipe/mcp_server.py:247-248`) without the workflow lock. Concurrent direct calls could race.
7. **Browser network allowlist may not cover service-worker or popup requests (Unknown/Hypothesis).** The route guard is installed on one page and permits HTTPS requests to Greenhouse hosts by host, with submission POSTs specially gated (`jobpipe/greenhouse_browser.py:460-517`). Service workers and new pages are not explicitly blocked. This needs runtime testing.
8. **Workspace data is not encrypted and permissions are not uniformly hardened (Observed design; Inferred file modes).** SQLite, journals, browser profiles, application bundles, and CSV exports may contain sensitive personal data. Browser profiles are chmod 0700, but `ensure_dir` and ordinary file writes do not request private modes (`jobpipe/utils.py:131-140`; `jobpipe/application_package.py:184-192`).
9. **No busy timeout / WAL configuration (Observed).** Under concurrent ingest, workflow, web, and MCP writes, `database is locked` is a plausible failure mode (Hypothesis).
10. **Schema initialization is split across multiple `executescript` calls (Observed structure; Inferred atomicity gap).** `init_database` runs `BEGIN IMMEDIATE` plus the base schema, then separate execution/workflow scripts and migrations (`jobpipe/db.py:202-217`). Python's `sqlite3.executescript` commits pending transactions before executing, so the overall initialization is unlikely to be one atomic transaction (Hypothesis based on documented sqlite3 behavior).

**Recovery assessment.** The design has unusually explicit recovery semantics and preserves evidence rather than retrying blindly. The main recovery gaps are operational: no backup enforcement for inbox reprocessing, incomplete reaping of detached workflow children, and no clear recovery test for direct concurrent execution.

**Security conclusion.** Static inspection shows thoughtful boundaries, especially around ATS verification, Gmail scope, MCP capabilities, and submission approval. It also shows concrete gaps, especially the submission-only capability path and the unauthenticated local web surface. No exploit was attempted, and no claim of runtime security is made.

---

## 11. Testing and verification

### Inventory

- **44 test modules** plus `tests/conftest.py`.
- The grep inventory found **394 matches** for `def test_`/`class Test` across `tests/`; this includes two `test_db` fixtures, and parametrization expands the actual collected case count. The exact collected count is **Unknown** because tests were not run.
- Fixtures are synthetic and isolated: `isolated_learning` redirects learned weights into `tmp_path`; `workspace` changes cwd; `initialized_workspace` runs `jobpipe init` (`tests/conftest.py:11-33`).

### Test categories (inspected, not executed)

| Category | Representative files | Evidence of coverage |
|---|---|---|
| Unit / domain logic | `test_score.py`, `test_facts.py`, `test_eligibility.py`, `test_knowledge.py`, `test_classify.py`, `test_classification_audit.py`, `test_persisted_classification.py` | Parametrized scoring, fact extraction, eligibility cases, location/authorization cases, classification precedence |
| Persistence / migration / tracker | `test_migration.py`, `test_tracker.py`, `test_deterministic_learning.py`, `test_audit_learning.py`, `test_analytics.py`, `test_source_metrics.py` | Additive column migrations, status/follow-ups, feedback weights, analytics aggregates, source attribution |
| CLI / web | `test_web.py`, `test_cli_display.py`, `test_browser_commands.py`, `test_batch_review.py`, `test_apply_flow.py` | Dashboard filters/actions, kanban, saved views, detail rendering, CLI display, browser helpers |
| Discovery / verification / inbox | `test_job_discovery.py`, `test_job_sources.py`, `test_discovery_index_v032.py`, `test_discovery_batch.py`, `test_discovery_integrity.py`, `test_discovery_stdio_v032.py`, `test_verification.py`, `test_verification_mcp_acceptance.py`, `test_inbox_v032.py`, `test_inbox_extraction_v0321.py` | FTS isolation, identity/dedup, SSRF rejection, 404 inconclusive, private redirects, Gmail sync, purge, extraction, locks |
| Applicant / readiness | `test_applicant_profile.py`, `test_applicant_readiness.py`, `test_applicant_mcp.py`, `test_fit_score_consistency.py` | Revision history, conflicts, proposal confirmation boundaries, readiness questions, score consistency across CLI/web/MCP |
| Execution / workflow | `test_application_execution.py`, `test_workflow_runs.py`, `test_workflow_shortlist_mcp_acceptance.py`, `test_workflow_mcp_acceptance.py`, `test_agent_discovery.py`, `test_discovery_integrity.py` | State transitions, grants, uncertain submissions, CAPTCHA resume, real synthetic Chromium, durable workflow resume, capability isolation |
| Packaging / parsing / misc | `test_package_generation.py`, `test_packet.py`, `test_parse.py`, `test_tailor.py`, `test_role_family_scoring.py`, `test_false_negative_audit.py` | Deterministic bundles, packet context, parsing, tailoring truthfulness, role ranking, audit sampling |

No formal property-based testing framework (for example Hypothesis) is present in `pyproject.toml:25-31`. Parametrization is used heavily in place of property generation. No fuzzing, mutation testing, coverage configuration, or benchmark suite was observed.

### Tests inspected versus executed

- **Inspected:** the full test file inventory, `tests/conftest.py`, and representative files including `test_mcp.py`, `test_workflow_runs.py`, `test_application_execution.py`, `test_discovery_integrity.py`, `test_discovery_stdio_v032.py`, `test_workflow_mcp_acceptance.py`, `test_web.py`, `test_source_metrics.py`, `test_migration.py`, and `test_inbox_extraction_v0321.py`.
- **Executed:** **none.** No code execution or test runner was available/permitted under the audit constraints. Test outcomes below are documentation claims or static hypotheses, never measured results.

### Historical documented runs (not reproduced)

| Artifact | Claim | Current relevance |
|---|---|---|
| `docs/audit.md:23` | “78 tests passed” | Historical, far below current inventory |
| `diagnostics/agent-interface-validation/REPORT.md:3-10` | Python 3.12 virtualenv; 171 passed; nine MCP tools | Historical v0.2.0 artifact |
| `diagnostics/applicant-readiness-validation/validation-summary.json:2-20` | 318 passed in 418.90s; 20 MCP tools; milestone 0.3.1 | Historical |
| `docs/v0.5.0-implementation.md:70` | 431 passed, 1 warning, 328.71 seconds | Historical workflow milestone |

These counts conflict with each other because they describe different milestones. They are not evidence that the current tree passes.

### Verification strengths (Observed in tests)

- Strong permission-boundary tests for MCP discovery, inbox privacy, promotion, sync, applicant reads, and writes (`tests/test_discovery_stdio_v032.py:26-39`, `tests/test_discovery_stdio_v032.py:115-168`; `tests/test_applicant_mcp.py:45-76`).
- Real stdio MCP acceptance tests with synthetic transports, not only in-process calls (`tests/test_discovery_integrity.py:192-262`; `tests/test_workflow_mcp_acceptance.py:37-150`).
- Synthetic Chromium/Playwright execution with real adapter code, including form fingerprinting and confirmation (`tests/test_application_execution.py:1240-1338`; `tests/test_workflow_mcp_acceptance.py:37-150`).
- Transaction rollback, package preservation, symlink rejection, and concurrent-save idempotency (`tests/test_discovery_integrity.py:32-63`; `tests/test_mcp.py:344-383`; `tests/test_mcp.py:297-305`).
- SSRF and URL-boundary tests (`tests/test_verification.py:96-159`, `tests/test_verification.py:362-438`).
- Inbox cursor, partial failure, credential permissions, and worker shutdown tests (`tests/test_inbox_v032.py:89-252`).

### Important unverified behavior / coverage gaps

- **Python 3.11 compatibility.** The code contains PEP 701-style quote reuse in f-strings (`jobpipe/cli.py:326-327`, `jobpipe/false_negative.py:18`) while `pyproject.toml:10` declares `>=3.11`. Static analysis predicts a syntax error on 3.11; no 3.11 run is recorded.
- **Submission-only capability isolation.** No test starts a server with submission but not execution and attempts the hidden direct submit tool. Existing tests only exercise submit with both flags (`tests/test_application_execution.py:1188-1236`, `tests/test_application_execution.py:1276-1336`).
- **Concurrent direct execution.** The workflow lock is tested (`tests/test_workflow_runs.py:320-326`), but the global adapter is not stress-tested across concurrent direct MCP execution calls.
- **Web dashboard origin/CSRF behavior.** `tests/test_web.py` posts directly to routes without testing cross-origin requests, Host headers, or authentication (`tests/test_web.py:49-104`, `tests/test_web.py:106-125`).
- **SQLite FK enforcement and busy timeout.** `tests/test_migration.py` checks columns/indexes only (`tests/test_migration.py:7-72`); no test asserts `PRAGMA foreign_keys` or concurrent writer behavior.
- **Inbox backup enforcement.** `tests/test_inbox_extraction_v0321.py:36-52` previews then applies reprocessing without a backup check.
- **Large-corpus performance.** No benchmark or load test exists.
- **Likely test inconsistency.** `tests/test_mcp.py:112-126` calls every discovered tool with no expected error, but its stdio client enables only applicant read/proposals (and optionally local writes) (`tests/test_mcp.py:82-89`). Tools such as `ingest_sources`, `trial_source`, `sync_job_inbox`, `promote_discovered_job`, `verify_discovered_job`, `search_opportunities`, `select_opportunities`, `prepare_selected_applications`, and `resume_workflow` require capabilities that are not enabled, so `call_tool` should return `permission_denied` (`jobpipe/mcp_server.py:160-166`). Static reasoning predicts this test fails; it was not executed.
- **Conditional browser coverage.** Tests using Playwright are skipped when the optional dependency is absent (`tests/test_workflow_mcp_acceptance.py:38`; `tests/test_application_execution.py:1242`), so a minimal environment would not exercise them.
- **Documentation/tool-count drift.** Historical diagnostics describe nine or 20 tools, while the current registry has 49 (`jobpipe/mcp_server.py:79-133`).

---

## 12. Documentation quality

### Strengths (Observed)

- `docs/ARCHITECTURE.md` is unusually explicit about implemented behavior, permissions, recovery, privacy limits, and intentionally unimplemented integrations (`docs/ARCHITECTURE.md:1-13`, `docs/ARCHITECTURE.md:562-632`).
- `AGENTS.md` gives future coding agents concrete conventions, capability boundaries, test commands, known risks, and a safe-change checklist (`AGENTS.md:1-161`).
- Many modules have detailed docstrings that distinguish inputs, outputs, units, assumptions, error behavior, and invariants (for example `jobpipe/score.py:1-87`, `jobpipe/eligibility.py:1-81`, `jobpipe/db.py:1`, `jobpipe/tracker.py:1-21`).
- The discovery, inbox, execution, applicant, and agent-interface guides document privacy and recovery boundaries rather than only commands (`docs/AGENT_INTERFACE.md`, `docs/APPLICATION_EXECUTION.md`, `docs/INBOX_INGESTION.md`, `docs/DISCOVERY_INDEX.md`, `docs/APPLICANT_PROFILE.md`).
- Limitations are often stated explicitly, including unencrypted local data, same-user approval limits, stale ATS evidence, and unsupported forms (`docs/ARCHITECTURE.md:590-592`, `docs/ARCHITECTURE.md:612-632`).

### Gaps, stale references, and conflicts

| Issue | Evidence | Assessment |
|---|---|---|
| Release/version identity is fragmented | `pyproject.toml:7` = 0.3.2.1; `jobpipe/__init__.py:3` = 0.3.2.1; `jobpipe.egg-info/PKG-INFO:3` = 0.3.2; `docs/AGENT_INTERFACE.md:1` = v0.3.2; `docs/v0.5.0-implementation.md:1-3`; recorded branch v0.5.1 | **Observed** inconsistency. A reader cannot tell which version the tree represents. |
| Declared Python minimum conflicts with syntax | `pyproject.toml:10` says >=3.11; `jobpipe/cli.py:326-327` and `jobpipe/false_negative.py:18` use f-string quote reuse | **Observed** source pattern; 3.11 failure is a **Hypothesis** pending execution. |
| Reprocessing backup requirement is documented but not enforced | `docs/ARCHITECTURE.md:202-205` and `AGENTS.md:105` say backup + preview; `jobpipe/inbox.py:384-496` and `jobpipe/discovery_cli.py:200-203` do not check a backup | **Observed** documentation/code mismatch. |
| Pending/running source counts are documented as unavailable but returned as zero | `docs/ARCHITECTURE.md:145-146`; `jobpipe/discovery_service.py:340-341` | **Observed** contract mismatch. |
| Submission capability requirement is documented as conjunctive but not fully enforced | `AGENTS.md:101`; `docs/ARCHITECTURE.md:404-405`, `docs/ARCHITECTURE.md:411-412`; `jobpipe/mcp_server.py:105-107`, `jobpipe/mcp_server.py:160-166` | **Observed** code path; runtime exploitability is a **Hypothesis**. |
| “One classifier/scorer” principle versus multiple classifiers | `AGENTS.md:93`; `jobpipe/classification.py:26-59`; `jobpipe/facts.py:123-269`; `jobpipe/classify.py:14-107` | **Observed** multiple implementations with different defaults (`mid` vs `unknown`). |
| Historical diagnostics are stale | `diagnostics/agent-interface-validation/REPORT.md:1-16` (v0.2.0, nine tools); `diagnostics/applicant-readiness-validation/validation-summary.json:2-20` (v0.3.1, 20 tools) | **Observed** stale artifacts; they are ignored local diagnostics, but can mislead. |
| `job_detail.html` references `fact_report.profile.role_families` | `jobpipe/templates/web/job_detail.html:113`; `ProfileFacts` has `preferred_role_families`/`acceptable_role_families`/`avoid_role_families`, not `role_families` (`jobpipe/models.py:112-124`) | **Observed** stale template field; Jinja renders it empty rather than failing. |
| `jobpipe.egg-info` is stale | `jobpipe.egg-info/PKG-INFO:3`; `jobpipe.egg-info/SOURCES.txt` lacks newer modules | **Observed** generated metadata drift. |
| Some docs describe v0.3.x while code includes v0.5 workflow features | `docs/APPLICANT_PROFILE.md:1`; `docs/AGENT_INTERFACE.md:1`; `docs/v0.5.0-implementation.md` | **Observed** mixed documentation generations. |

**Missing design rationale (Unknown/Inferred).** The repository does not clearly justify several specific choices: the weights and caps in `score_job_fit_v1`, the role-family taxonomy, why three classifiers remain, why SQLite foreign keys and busy timeout are not configured, why the web dashboard has no CSRF/Host protection, or why release metadata was not advanced with the v0.5.x docs. These may exist in external history that is unavailable in this workspace.

---

## 13. Build and release engineering

| Concern | Finding | Evidence |
|---|---|---|
| Build backend | setuptools + wheel | `pyproject.toml:1-3` |
| Packaging layout | `jobpipe*` packages; explicit package data for profile, YAML, role packs, templates | `pyproject.toml:36-51` |
| Dependency management | PEP 621 ranges; no lockfile | `pyproject.toml:11-31`; file inventory |
| Optional extras | `agent`, `browser`, `inbox`, `dev` | `pyproject.toml:21-31` |
| Console script | `jobpipe = jobpipe.cli:app` | `pyproject.toml:33-34` |
| Python compatibility | Declares >=3.11, but source uses 3.12-only f-string syntax | `pyproject.toml:10`; `jobpipe/cli.py:326-327` |
| Reproducibility | Partial: version ranges and optional system dependencies (Chromium, OS clipboard/open tools, SQLite with FTS5) are not pinned | `pyproject.toml`; `docs/ARCHITECTURE.md:624-628` |
| CI/CD | **None observed.** No `.github/`, no CI config, no release workflow, no pre-commit config, no Makefile or task runner | File inventory |
| Versioning | Inconsistent across `pyproject`, `__init__`, egg-info, docs, and branch name | Section 12 |
| Deployment | Local editable install / CLI / web server / stdio MCP. No container, binary, or hosted deployment manifest observed. | `README.md:28-35`; `docs/AGENT_INTERFACE.md:15-23` |
| Release readiness | Domain functionality is extensive, but release metadata, CI, version consistency, and Python-minimum verification are not ready. | Sections 11–13 |
| Generated metadata | `jobpipe.egg-info` is stale | `jobpipe.egg-info/PKG-INFO:3`; `SOURCES.txt` |

**Assessment.** The project is installable as a local Python app and has a coherent extras model, but it is not yet a reproducible, release-grade distribution. The absence of CI is especially consequential because the declared Python minimum and the test suite’s current behavior are not automatically checked.

---

## 14. Agent-assisted development

### Instructions and conventions (Observed)

- `AGENTS.md` is the primary agent instruction file. It states the project purpose, authoritative architecture references, repository layout, development/test commands, coding conventions, architecture/agent-interface rules, data conventions, CLI expectations, rules for future coding agents, known risks, and a safe-change checklist (`AGENTS.md:1-161`).
- It explicitly prioritizes deterministic, explainable behavior, local-first operation, shared services, and preservation of user changes (`AGENTS.md:86-93`, `AGENTS.md:133-141`).
- It establishes permission and privacy boundaries: no capability widening, no bypass of approval/CAPTCHA/auth, no hosted LLM in core, no secret access, no destructive Git operations (`AGENTS.md:133-141`).
- It requires tests and documentation updates for behavior changes, especially schema/scoring/eligibility/execution/MCP changes (`AGENTS.md:133-141`, `AGENTS.md:154-161`).

### Verification requirements

- Run the full suite with `./venv/bin/python -m pytest -q`, plus focused files for changed areas (`AGENTS.md:68-84`).
- Verify fish-compatible examples, MCP visibility/permissions, package atomicity, and execution/approval recovery when relevant (`AGENTS.md:154-161`).

### Permission boundaries and safeguards

- MCP capability flags are documented as independent; no flag implies another (`AGENTS.md:95-106`).
- Untrusted posting/email/profile/browser text must never become instructions (`AGENTS.md:102`).
- Confirmed applicant facts, goal edits, source changes, arbitrary status changes, and submission approval remain local trusted tasks (`AGENTS.md:101`, `AGENTS.md:115`).
- Approval is local CLI only, single-use, five-minute, fingerprint-bound (`AGENTS.md:128`).

### Gaps

- The instructions are advisory; there is no CI, lint, type check, or pre-commit hook to enforce them.
- `AGENTS.md:87` says “Target Python 3.11+”, but the source uses 3.12 syntax. The instruction set itself does not catch this contradiction.
- The repository has stale generated metadata and mixed-version docs, which can mislead an agent about the current milestone.
- No machine-readable capability matrix or generated tool-permission test ensures that visibility and enforcement stay aligned.
- The test isolation fixture explicitly works around the import-time learned-weights path (`tests/conftest.py:11-15`), which is a safeguard for tests but also evidence that the production path is fragile.

**Assessment.** Agent guidance is above average for a local project: it is specific, security-conscious, and tied to verification commands. Its main weakness is that it relies on human/agent discipline rather than automated enforcement.

---

## 15. Reusable architectural patterns

### Pattern 1: Capability-gated fixed MCP adapter

- **Problem:** Expose a rich local application to agents without granting arbitrary shell, SQL, paths, or network access.
- **Implementation evidence:** `jobpipe/mcp_server.py:18-52` defines a capability policy; `jobpipe/mcp_server.py:79-133` registers a fixed set of named tools; `jobpipe/mcp_server.py:149-291` validates strict Pydantic inputs, enforces capabilities, dispatches to shared services, and returns a versioned envelope.
- **Benefits:** Least privilege at startup; typed contracts; no arbitrary code execution; one adapter over existing services; testable permission matrix.
- **Trade-offs:** Many flags and tools to keep aligned; hidden tools still need server-side enforcement; capability logic can drift from visibility (as observed for submit).
- **Applicability:** Local developer tools, desktop apps, and agent-facing interfaces that need bounded structured access.
- **Do not use when:** The interface genuinely needs arbitrary user-directed queries or code execution; a fixed registry would be the wrong abstraction.

### Pattern 2: Evidence-layered opportunity model

- **Problem:** Separate raw external observations, authoritative verification, canonical tracked jobs, and application state so stale or unverified data cannot silently become an application.
- **Implementation evidence:** `job_observations` with `source_type`, `private`, `authoritative`, and `facts_json` (`jobpipe/discovery_index.py:28-35`); append-only verification attempts (`jobpipe/discovery_index.py:91-97`); promotion only from authoritative ATS evidence (`jobpipe/discovery_index.py:718-743`); canonical jobs and applications separate (`jobpipe/db.py:20-98`).
- **Benefits:** Preserves provenance; prevents email-only or failed lookups from being treated as confirmed postings; supports auditing and recovery.
- **Trade-offs:** More tables and projection logic; reconciliation complexity; potential for identity conflicts and stale projections.
- **Applicability:** Job search, lead generation, procurement, or any system ingesting claims from multiple sources.
- **Do not use when:** The domain has one trusted source and no need to distinguish observation from assertion; the extra layers would be pure overhead.

### Pattern 3: Revisioned verified-fact knowledge store

- **Problem:** Let humans and agents contribute applicant knowledge without letting agents silently confirm claims.
- **Implementation evidence:** Immutable `applicant_fact_revisions` with provenance, evidence, review state, and previous revision (`jobpipe/applicant_schema.py:10-32`); current pointer in `applicant_facts`; proposals remain pending (`jobpipe/applicant_profile.py:294-319`); trusted local review confirms/rejects (`jobpipe/applicant_profile.py:322-359`); verified-only eligibility (`jobpipe/applicant_profile.py:381-383`).
- **Benefits:** Full history; conflict detection; separation of proposal from confirmation; deterministic eligibility.
- **Trade-offs:** Storage growth; more complex queries; requires a trusted review surface.
- **Applicability:** Personal data used by agents, compliance records, or any system where “the model said so” must not become truth.
- **Do not use when:** Data is low-stakes and immutable, or when a simple versioned document is sufficient.

### Pattern 4: Fingerprint-bound human execution grant

- **Problem:** Allow a high-consequence browser action only after a human has reviewed the exact prepared state, without letting the agent manufacture approval.
- **Implementation evidence:** Review snapshot and fingerprint (`jobpipe/application_execution.py:555-585`); local CLI typed confirmation (`jobpipe/cli.py:906-921`); single-use five-minute grant bound to fingerprint (`jobpipe/application_execution.py:588-628`); pre-submit rechecks and grant consumption (`jobpipe/application_execution.py:631-720`); uncertain outcomes never retried automatically (`jobpipe/application_execution.py:716-720`).
- **Benefits:** Explicit human boundary; stale materials invalidate approval; bounded replay window; auditable events.
- **Trade-offs:** Friction; same-user processes can still simulate input; requires careful state invalidation; complex recovery for CAPTCHA/uncertain submissions.
- **Applicability:** Submissions, purchases, destructive operations, or any agent-assisted irreversible action.
- **Do not use when:** The action is trivially reversible or fully automated with equivalent risk controls.

### Pattern 5: Atomic reusable artifact bundles

- **Problem:** Generate multi-file application materials without overwriting user edits or publishing partial output.
- **Implementation evidence:** Five-file path contract (`jobpipe/application_package.py:72-110`); complete bundle reuse (`jobpipe/application_package.py:126-154`); symlink and escape rejection (`jobpipe/application_package.py:126-141`); staging directory and rename (`jobpipe/application_package.py:184-195`).
- **Benefits:** User edits preserved; no partial bundles; deterministic paths; clear provenance hooks.
- **Trade-offs:** No automatic regeneration/merge; stale bundles must be reviewed; rename has a small TOCTOU window.
- **Applicability:** Resume/cover-letter generation, report bundles, build artifacts with human edits.
- **Do not use when:** Artifacts must be continuously regenerated or merged, or a content-addressed store already solves the problem.

### Pattern 6: Durable bounded worker with persisted reservations

- **Problem:** Run long local workflows independently of the originating client while surviving crashes and preventing unbounded retries.
- **Implementation evidence:** Persistent `workflow_runs`/`workflow_opportunities`/`workflow_events` (`jobpipe/workflow_runs.py:20-42`); workspace lock (`jobpipe/workflow_runs.py:69-83`); reservation before launch (`jobpipe/workflow_runs.py:101-120`); hard child alarm (`jobpipe/workflow_worker.py:11-17`); one source-read retry and no submission retry (`jobpipe/workflow_runs.py:1093-1109`, `jobpipe/workflow_runs.py:1110-1114`).
- **Benefits:** Client-independent progress; explicit budgets; crash recovery; prevents repeated submission clicks.
- **Trade-offs:** Complex state; subprocess lifecycle issues (unreaped children); hard-kill reservations are intentionally retained; debugging distributed local state is harder.
- **Applicability:** Long-running local agent workflows, batch preparation, browser orchestration.
- **Do not use when:** Work is short, synchronous, and safely retryable; a simple in-process job would suffice.

### Pattern 7: Privacy-separated projections

- **Problem:** Make inbox-derived evidence searchable for authorized users without leaking private terms into public discovery or MCP responses.
- **Implementation evidence:** Separate `discovery_public`/`discovery_private` tables and FTS indexes (`jobpipe/discovery_index.py:51-74`); projection refresh filters private rows for public output (`jobpipe/discovery_index.py:434-502`); MCP includes private projections only with inbox capability (`jobpipe/mcp_server.py:244-246`); email events never change status (`jobpipe/inbox.py:562-567`).
- **Benefits:** Prevents accidental cross-corpus search leakage; supports least-privilege MCP reads; keeps evidence auditable.
- **Trade-offs:** Duplicate storage/projections; synchronization complexity; private duplicates and redirects need careful handling.
- **Applicability:** Email-assisted search, multi-tenant evidence, or any system mixing private and public corpora.
- **Do not use when:** All data has the same sensitivity and access policy; duplication would add risk without benefit.

### Pattern 8: Canonical score with mirrored auditable breakdown

- **Problem:** Keep ranking explainable and ensure the UI/audit decomposition cannot silently diverge from the score users see.
- **Implementation evidence:** `score_job_fit_v1` canonical formula (`jobpipe/score.py:297-453`); `score_job_fit_breakdown` mirrors contributions and asserts the arithmetic (`jobpipe/score.py:594-669`); SQLite fit cache explicitly subordinate (`docs/ARCHITECTURE.md:318-321`).
- **Benefits:** Deterministic explanations; drift detected by assertion; supports CLI/web/MCP consistency.
- **Trade-offs:** Duplicated arithmetic in breakdown; recomputation cost; custom catalog outside breakdown contract.
- **Applicability:** Recommendation systems, ranking pipelines, any score shown to users.
- **Do not use when:** The score is opaque or the breakdown would be more complex than the scoring itself.

---

## 16. Anti-patterns and technical debt

### A. Confirmed by inspection (contract defects or clear inconsistencies)

1. **Python-minimum mismatch.** `pyproject.toml:10` declares `>=3.11`, while `jobpipe/cli.py:326-327` and `jobpipe/false_negative.py:18` use f-string quote reuse that requires Python 3.12 (PEP 701). Historical validation used Python 3.12 (`diagnostics/agent-interface-validation/REPORT.md:3`). Static prediction: import/collection fails on 3.11. **Impact: high.**
2. **Submission-only capability path.** `application_execution_submit` and `application_execution_inspect_confirmation` are hidden unless both execution and submission flags are set, but their call-time capability checks only enforce submission (plus applicant read) (`jobpipe/mcp_server.py:105-107`, `jobpipe/mcp_server.py:135-140`, `jobpipe/mcp_server.py:160-166`). A client that knows the tool name can call it when execution is disabled. **Impact: high if an approved session/grant exists.**
3. **Import-time learned-weights path.** `WEIGHTS_FILE` is computed from cwd at import (`jobpipe/learn.py:11`), while the rest of the path layer resolves at call time (`jobpipe/utils.py:36-79`). The test suite explicitly monkeypatches it (`tests/conftest.py:11-15`). **Impact: medium** for library/programmatic use or any process that changes cwd.
4. **SQLite foreign keys not enabled.** FKs are declared throughout the schema, but `db.connect` never executes `PRAGMA foreign_keys=ON` (`jobpipe/db.py:191-199`). Orphan rows and accidental deletes are possible. **Impact: medium–high integrity risk.**
5. **Pending/running source counts returned as zero.** `get_discovery_status` reports `inserted`/`updated` from pending source rows as `0`, contrary to the documented “unavailable rather than fabricated” rule (`jobpipe/discovery_service.py:340-341`; `docs/ARCHITECTURE.md:145-146`). **Impact: medium for measurement honesty.**
6. **Reprocessing backup is not enforced.** The architecture and AGENTS instructions require a backup and preview before inbox reprocessing (`docs/ARCHITECTURE.md:202-205`, `AGENTS.md:105`), but the service and CLI only expose optional `dry_run` (`jobpipe/inbox.py:384-496`, `jobpipe/discovery_cli.py:200-203`). **Impact: medium safety/contract risk.**
7. **Duplicate workflow-bucket logic.** `analytics._job_bucket` reimplements bucket mapping (`jobpipe/analytics.py:392-412`) instead of using `workflow.job_bucket` (`jobpipe/workflow.py:14-43`). The two differ for saved jobs with packages (`saved` vs `packaged`). The analytics field is currently not used elsewhere in analytics, so user-visible impact is **low/inferred**, but the duplication contradicts the shared-service principle.
8. **Cache-based legacy shortlist remains.** `db.shortlist_jobs` orders by cached `jobs.fit_score`/`job_analysis.fit_score` (`jobpipe/db.py:638-658`), even though architecture says the cache is not authoritative. It is imported but unused in `jobpipe/cli.py:35`. **Impact: latent.**
9. **False “missing company” concern for dict jobs.** `_build_concerns` uses `getattr(job, "company", "")`, so a plain dict job is always reported as missing a company name (`jobpipe/job_requirements.py:390`); the module docstring explicitly acknowledges this (`jobpipe/job_requirements.py:380-383`). **Impact: low but misleading package/fit output.**
10. **Release metadata drift.** `pyproject.toml:7`/`jobpipe/__init__.py:3` = 0.3.2.1; `jobpipe.egg-info/PKG-INFO:3` = 0.3.2; docs and branch indicate v0.5.x. **Impact: medium for release/debugging.**

### B. Potential risks and hypotheses

- **No SQLite WAL or busy timeout** (`jobpipe/db.py:191-199`): concurrent writers may see `database is locked` under load. Hypothesis; no runtime measurement.
- **Unauthenticated local web dashboard without CSRF/Host checks** (`jobpipe/web.py:86-87`, `jobpipe/web.py:207-271`): cross-origin POST, local-user access, and DNS rebinding are plausible. Hypothesis; no exploit attempted.
- **Global execution adapter used from MCP threadpool without a lock** (`jobpipe/application_execution.py:31-51`, `jobpipe/mcp_server.py:247-248`): concurrent direct execution calls may race. Hypothesis.
- **Detached workflow `Popen` handles are never stored or waited** (`jobpipe/workflow_runs.py:113-115`): zombie processes may accumulate in a long-lived MCP server. Hypothesis.
- **Schema initialization is not one atomic transaction** (`jobpipe/db.py:202-217`): multiple `executescript` calls can commit earlier schema parts. Inferred from sqlite3 semantics.
- **URL scheme not restricted in dashboard links** (`jobpipe/templates/web/job_detail.html:46-47`): stored `javascript:`/`data:` URLs could become active links. Hypothesis.
- **Browser route allowlist is host-based for non-submission requests** (`jobpipe/greenhouse_browser.py:487-508`): cross-job or service-worker requests may escape the intended boundary. Unknown/Hypothesis.
- **Package destination rename has a TOCTOU window** (`jobpipe/application_package.py:184-195`): a competing empty directory could be replaced. Hypothesis; low likelihood.
- **`tests/test_mcp.py:112-126` likely fails** because it calls capability-gated tools without enabling their capabilities (`tests/test_mcp.py:82-89`; `jobpipe/mcp_server.py:160-166`). Static prediction, not executed.
- **Browser profile permission hardening is best-effort** (`jobpipe/greenhouse_browser.py:429-433` catches `OSError` on chmod). Low risk if creation mode/umask are private, but not guaranteed.
- **Workspace/application/output files lack explicit private modes** (`jobpipe/utils.py:131-140`; ordinary `write_text` calls). Actual permissions depend on umask. Unknown.

### C. Deliberate trade-offs (documented, not necessarily defects)

- SQLite and browser profiles are unencrypted; logical purge is not secure erasure; same-user processes can simulate approval input (`docs/ARCHITECTURE.md:590-592`, `AGENTS.md:150`). This is explicitly acknowledged.
- Heuristic classifiers and conservative eligibility favor review over false passes (`docs/ARCHITECTURE.md:276-302`). This trades coverage for safety.
- Complete existing packages are reused rather than regenerated, preserving user edits at the cost of staleness (`docs/ARCHITECTURE.md:342-351`).
- No hosted service or built-in LLM; this is an explicit product boundary (`docs/ARCHITECTURE.md:9-13`).
- Submission remains manual/human-approved rather than fully automated (`docs/ARCHITECTURE.md:527-543`).
- Public and private discovery projections duplicate data to preserve a privacy boundary (`jobpipe/discovery_index.py:51-74`).

---

## 17. Candidate engineering standards

These are candidate reusable practices, not automatically mandatory. Classification follows the protocol categories.

| Candidate standard | Classification | Evidence | Rationale / caution |
|---|---|---|---|
| Single source of truth for package version, and CI check across metadata/docs | **Universal** | Version drift in `pyproject.toml:7`, `jobpipe/__init__.py:3`, `jobpipe.egg-info/PKG-INFO:3`, `docs/AGENT_INTERFACE.md:1` | Release identity should be machine-checkable. |
| Test the declared minimum runtime in CI | **Universal** | `pyproject.toml:10` vs `jobpipe/cli.py:326-327` | Declared support without a matrix is a claim, not a verified contract. |
| Derive tool visibility and call-time capability checks from one policy | **Universal / Architecture-specific** | `jobpipe/mcp_server.py:135-147`, `jobpipe/mcp_server.py:160-166` | Prevents hidden-tool bypass; especially important for security boundaries. |
| Configure SQLite `foreign_keys=ON` and an explicit busy timeout; choose journal mode deliberately | **Language-specific** | `jobpipe/db.py:191-199`; FK declarations throughout | SQLite defaults do not enforce declared FKs and have finite lock waits. |
| Loopback HTTP services require Host allowlisting and CSRF/origin protection | **Universal (web)** | `jobpipe/web.py:86-87`, `jobpipe/web.py:207-271` | “127.0.0.1” is not an authentication boundary against browsers or other local users. |
| Enforce input bounds in shared services, not only in CLI/MCP adapters | **Architecture-specific** | `jobpipe/agent_models.py:40-42`; `jobpipe/services.py:165-173` | Multiple adapters must not produce different validation behavior. |
| Keep public and private evidence in separate projections | **Architecture-specific / Domain-specific** | `jobpipe/discovery_index.py:51-74`, `jobpipe/discovery_index.py:434-502` | Good fit for mixed-sensitivity corpora; avoid when all data has one policy. |
| Only verified applicant facts may establish eligibility; unknown stays unknown | **Domain-specific** | `jobpipe/eligibility.py:45-57`; `jobpipe/applicant_profile.py:381-383` | Strong safety standard for high-consequence personal data. |
| High-consequence execution requires a fingerprint-bound, single-use, time-bound human grant | **Architecture-specific** | `jobpipe/application_execution.py:588-628`, `jobpipe/application_execution.py:631-720` | Reusable for submissions, purchases, destructive actions; same-user limits must be documented. |
| Publish multi-file artifacts atomically and reuse complete existing bundles | **Architecture-specific** | `jobpipe/application_package.py:126-196` | Protects user edits and partial output; not suitable when continuous regeneration is required. |
| Persist workflow state, budgets, and idempotency keys before launching workers | **Architecture-specific** | `jobpipe/workflow_runs.py:20-42`, `jobpipe/workflow_runs.py:101-120` | Supports resumption after client loss; adds state-machine complexity. |
| Resolve cwd-bound paths at call time, never as module constants | **Language-specific (Python)** | `jobpipe/learn.py:11` vs `jobpipe/utils.py:36-79` | Prevents workspace leakage after chdir or in tests. |
| Turn documented invariants into executable contract tests | **Universal** | Docs/code mismatches in Sections 12 and 16 | Documentation alone did not catch backup, pending counts, or submission-capability drift. |
| Add property-based and fault-injection tests for scoring and persistence | **Experimental** | No Hypothesis/fault-injection suite observed; heavy parametrization in `tests/` | Could find edge cases in ranges, caps, merge identities, and lock failures; not yet proven valuable. |

---

## 18. Experimental hypotheses

Each experiment is designed to be small, measurable, and runnable in a disposable workspace.

| ID | Hypothesis | Baseline | Measurement method | Success criterion |
|---|---|---|---|---|
| H1 | The codebase fails on its declared Python 3.11 minimum. | `pyproject.toml:10` says >=3.11; source uses 3.12-only f-string syntax (`jobpipe/cli.py:326-327`, `jobpipe/false_negative.py:18`). | Create a disposable Python 3.11 environment; run `python -m compileall jobpipe tests` and `pytest --collect-only -q`. | Zero syntax errors and collection succeeds; otherwise either fix syntax or raise `requires-python` to `>=3.12` with documentation. |
| H2 | A submission-only MCP server can invoke hidden `application_execution_submit`/`inspect_confirmation` when an approved session exists. | Capability checks in `jobpipe/mcp_server.py:160-166` omit execution; visibility hides tools at `jobpipe/mcp_server.py:135-140`. | Start server with submission + applicant read but no execution; pre-create an approved session/grant in a disposable DB; call both tools by name. | Both return `permission_denied` and no session/tracker state changes. |
| H3 | SQLite currently accepts orphan rows and produces lock errors under concurrent writers. | `jobpipe/db.py:191-199` sets no pragmas. | Query `PRAGMA foreign_keys`; attempt an orphan insert; run two processes doing `BEGIN IMMEDIATE` writes with and without `busy_timeout`/WAL. | `foreign_keys=1`, orphan rejected, and zero `database is locked` errors under the defined workload after configuration. |
| H4 | Cross-origin requests can trigger dashboard mutations. | No CSRF token or Host/Origin middleware in `jobpipe/web.py:86-87`, `jobpipe/web.py:207-271`. | With `TestClient`, POST to `/jobs/1/save` and `/jobs/1/status/applied` with `Origin: https://evil.example`; also send a forged `Host`. | Requests are rejected (for example 403) and no database state changes. |
| H5 | Shortlist projection scales linearly or worse and becomes the dominant cost. | `jobpipe/shortlist.py:219-233` projects every discovery. | Generate synthetic 1k and 10k discovery corpora; time `shortlist.search(view="all")` and `/jobs` request latency; profile DB query count. | Establish a measured baseline; after optimization, demonstrate a documented target (for example sub-second at 1k and a defined budget at 10k) without changing ranking. |
| H6 | Inbox reprocessing can run without a backup. | `jobpipe/inbox.py:384-496`; CLI `jobpipe/discovery_cli.py:200-203`. | In a disposable DB with a fake Gmail provider, run non-dry-run reprocess without creating a backup. | Operation refuses unless a verified backup is present or an explicit override is given; backup path is recorded. |
| H7 | The two bucket implementations diverge for some status/package combinations. | `jobpipe/analytics.py:392-412` vs `jobpipe/workflow.py:14-43`. | Exhaustive property test over application statuses × review statuses × `has_package` values. | Zero mismatches after consolidating to one function, or documented intentional differences. |
| H8 | Concurrent direct execution calls race on the global adapter. | `jobpipe/application_execution.py:31-51`; threaded MCP dispatch `jobpipe/mcp_server.py:247-248`. | Use a slow fake adapter and two threads operating on two sessions; repeat 100 times; record exceptions/state corruption. | No exceptions and both sessions reach correct independent states; if not, add a lock and rerun. |
| H9 | `tests/test_mcp.py::test_discovery_and_typed_schemas` fails as written. | It calls every tool with no expected error (`tests/test_mcp.py:112-126`) while enabling limited capabilities (`tests/test_mcp.py:82-89`). | Run that single test in a disposable environment matching `.[dev]`. | Either it passes (hypothesis false) or the test is corrected to pass expected `permission_denied` for gated tools. |
| H10 | Release metadata can be made consistent with a simple check. | Version values differ across `pyproject.toml:7`, `jobpipe/__init__.py:3`, `jobpipe.egg-info/PKG-INFO:3`, and docs. | Script compares all declared versions and docs headers. | One current version or an explicit compatibility map; CI fails on drift. |

---

## 19. Unknowns

- **Unknown:** Exact repository byte size and SLOC; no shell/`wc`/`du` was available.
- **Unknown:** Which of the recorded 17 uncommitted paths correspond to the findings; Git metadata was intentionally absent.
- **Unknown:** The Python version actually used for the current tree’s last test run. Historical artifacts mention 3.12; no current 3.11 or 3.12 evidence exists.
- **Unknown:** Whether the current full test suite passes. No tests were executed.
- **Unknown:** Whether `tests/test_mcp.py:112-126` currently fails; static reasoning predicts permission errors.
- **Unknown:** Whether a submission-only MCP server can successfully submit an existing approved session; the code path suggests yes, but no runtime test was performed.
- **Unknown:** Whether concurrent direct execution calls actually corrupt adapter state; this is a hypothesis.
- **Unknown:** Whether the web dashboard is exploitable via cross-origin POST or DNS rebinding in a real browser; no exploit was attempted.
- **Unknown:** Whether SQLite lock contention occurs in normal use; no concurrency load test was run.
- **Unknown:** Whether foreign-key violations already exist in any real workspace database; no database was opened.
- **Unknown:** Whether `inbox.reprocess` backup is intended as operator procedure rather than code-enforced policy; docs say “requires,” code does not enforce.
- **Unknown:** Whether `.jobpipe/*`, `*.db`, `*.sqlite3`, and `output/*` contain additional relevant artifacts; they were excluded by task scope.
- **Unknown:** Whether `applications/` bundles and `.playwright-cli/` logs contain sensitive or stale material; they were not read.
- **Unknown:** Whether `data/` and `jobpipe/data/` copies are in sync; no diff tool was used.
- **Unknown:** Whether generated `jobpipe.egg-info` is tracked or merely left over; no Git metadata.
- **Unknown:** Whether the browser request allowlist is bypassable through service workers, popups, or cross-job Greenhouse POSTs; runtime browser testing is needed.
- **Unknown:** Why the package version was not advanced with the v0.5.x documentation and branch; external history is unavailable.
- **Unknown:** Whether the three role/seniority classifiers are intentional compatibility layers or unresolved duplication; no design rationale was found.
- **Unknown:** Whether the workspace personal data and application bundles are real or synthetic examples; they were treated as sensitive either way.

**Excluded areas repeated for the record:** `.jobpipe/*`, `*.db`, `*.sqlite3`, `output/*`; credentials, environment files, keys, virtual environments, and Git metadata were not accessed.

---

## 20. Summary assessment

### Architectural strengths

- The local-first boundary is coherent: CLI, web, and MCP adapters share Python services instead of each reimplementing the domain (`docs/ARCHITECTURE.md:74-78`).
- The evidence model is strong: observations, authoritative verification, canonical jobs, and application state are distinct, with provenance and append-only attempt history (`jobpipe/discovery_index.py:28-98`, `jobpipe/discovery_index.py:718-743`).
- Applicant knowledge is revisioned and verified-only for eligibility; agent proposals cannot self-confirm (`jobpipe/applicant_schema.py:10-32`, `jobpipe/applicant_profile.py:294-359`, `jobpipe/eligibility.py:45-57`).
- The execution design has unusually careful high-consequence controls: review fingerprints, single-use local grants, pre-submit rechecks, and uncertain-submission reconciliation without duplicate clicks (`jobpipe/application_execution.py:588-720`).
- Package generation preserves user edits and publishes atomically (`jobpipe/application_package.py:126-196`).
- The test suite is broad and includes real stdio MCP acceptance and synthetic Chromium/Playwright execution, not only unit tests.

### Structural weaknesses

- Release identity is fragmented across package metadata, docs, egg-info, and branch naming; the declared Python 3.11 minimum is contradicted by 3.12-only syntax.
- Capability enforcement is not fully derived from the same policy as tool visibility: the direct submission tools can be called with submission but without execution.
- SQLite connection setup omits foreign-key enforcement and busy-timeout/WAL configuration, weakening declared integrity and concurrency behavior.
- The local web dashboard is an unauthenticated loopback HTTP service without CSRF or Host validation, which is a meaningful gap for a tool that can change application state and open URLs.
- Multiple role/seniority classifiers and duplicate bucket logic remain despite an explicit shared-service principle.
- Several documented invariants are not enforced in code: inbox backup requirement, pending-count nullability, and complete submission capability conjunction.
- The repository carries stale generated metadata and historical diagnostics that conflict with the current tool/version surface.

### Verification gaps

No tests were executed. The most important unverified areas are Python 3.11 compatibility, the submission-only capability path, concurrent direct execution, web origin/CSRF behavior, SQLite FK/lock behavior, inbox backup enforcement, and large-corpus performance. The existing suite is extensive, but its current pass/fail status is unknown, and at least one test appears statically inconsistent with the capability model.

### Reusable knowledge

The strongest reusable ideas are:

1. **Capability-gated fixed MCP adapters** with typed schemas and a versioned envelope.
2. **Evidence-layered opportunity models** separating observation, verification, canonical state, and application state.
3. **Revisioned verified-fact stores** where agents propose but only trusted local review confirms.
4. **Fingerprint-bound, single-use human execution grants** for irreversible actions.
5. **Atomic reusable artifact bundles** that preserve user edits.
6. **Durable bounded workers** with persisted reservations, idempotency keys, and no automatic retry of uncertain submissions.
7. **Privacy-separated projections** for public versus inbox-derived evidence.

### Most valuable lessons for future software development

- Enforce security and data invariants at the **lowest shared boundary**, not only in the adapter that happens to be in front of them.
- Derive tool visibility and call-time authorization from **one capability policy**; hidden tools are not a security boundary.
- Treat the declared runtime matrix as a **tested contract**, not a metadata field.
- Configure database integrity and concurrency pragmas explicitly; defaults are not a design.
- Loopback HTTP is still a network service: require Host/origin/CSRF protections and recognize that binding to `127.0.0.1` does not identify an OS user.
- Keep version, documentation, and generated metadata in one checked lineage.
- Preserve evidence and uncertainty instead of converting missing data into zero, false, or a passing score.
- Prefer explicit human authorization with invalidation over implicit trust in an agent’s preparation.
- Measure scalability before adding caching; identify the full-corpus projection path early.

Overall, job-pipe is an architecturally ambitious and thoughtfully constrained local application with strong evidence and approval patterns. Its main risks are not conceptual absence of boundaries but **drift at the seams**: capability enforcement versus visibility, documented invariants versus code, declared Python support versus syntax, and generated metadata versus the current milestone.