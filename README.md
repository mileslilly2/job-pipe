# Job Pipe

Current release: **0.6.4**. It adds independent opportunity assessment
dimensions, occupational relevance filtering, hard-eligibility versus
competitive-fit separation, bounded robots-aware batch verification,
cross-channel duplicate evidence, grounded opportunity preparation, and
orchestrator idempotency receipts. See the [intelligence sidecar guide](docs/INTELLIGENCE_SIDECAR.md),
[opportunity verification](docs/OPPORTUNITY_VERIFICATION.md), and
[v0.6.4 verification](docs/VERIFICATION_V0.6.4.md).

Job Pipe is a local-first CLI and dashboard for repetitive job application prep. It keeps job data, fit scoring, tailored notes, and application status in a local workspace so you can review roles quickly without handing the workflow to a hosted service.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the authoritative description of implemented architecture, permissions/approval boundaries, recovery, and proposed (not implemented) integration boundaries.

## What Problem It Solves

Job search workflows get noisy fast: postings arrive from multiple sources, the same role needs to be scored repeatedly, and application materials have to stay consistent with your real background. Job Pipe centralizes that work locally. It ingests jobs, scores fit deterministically, records decisions, generates tailored bundles, and tracks follow-up state so you can spend less time redoing the same preparation.

## Current Features

- Ingest jobs from Greenhouse and Lever public postings.
- Maintain editable job-source, search-profile, and source-pack YAML files.
- Score fit with a deterministic knowledge graph plus learned feedback weights.
- Review jobs in the CLI or the local FastAPI dashboard.
- Save, skip, package, and apply jobs with tracked follow-up dates.
- Generate local application bundles under `applications/<company>-<title>-job-<id>/`.
- Tailor resume bullets, cover notes, and short answers from the candidate profile.
- Export tracker data to CSV and inspect analytics dashboards.
- Copy generated text or open local folders and URLs when you want browser assistance.

## Requirements

- Python 3.11+
- Fish shell for the setup examples below

## Setup

```fish
python3 -m venv venv
source venv/bin/activate.fish
pip install -e ".[dev]"
jobpipe init
```

`jobpipe init` seeds the workspace with starter sources, candidate data, knowledge data, and the SQLite database. If you skip `init`, `jobpipe ingest` can still fall back to the packaged starter job sources when `data/job_sources.yaml` is missing or empty.

## Fish-Compatible Examples

```fish
jobpipe sources list
jobpipe sources add --provider greenhouse --company GitLab --company-slug gitlab --board-token gitlab
jobpipe sources disable gitlab
jobpipe sources enable gitlab
jobpipe sources test
```

```fish
jobpipe ingest
jobpipe review
jobpipe batch-review
jobpipe shortlist --min-fit 70 --max-risk 40
jobpipe due
```

```fish
jobpipe show 1
jobpipe save 1
jobpipe package 1
jobpipe apply-flow 1
jobpipe skip 2
jobpipe status 1 applied --reason interesting_company
```

```fish
jobpipe web --no-open
jobpipe analytics
jobpipe feedback-report
jobpipe export
```

External acquisition bundles can be validated and imported without running
Neon Crawler:

```fish
jobpipe external-acquisition validate /path/to/export --json
jobpipe external-acquisition import /path/to/export --json
jobpipe external-acquisition stats --json
```

Structured records and the separate intelligence sidecar use independent
recipient operations. Import acquisition, then structured records, integrate
employment discoveries, and only then import intelligence:

```fish
jobpipe structured-employment validate /path/to/structured-slice
jobpipe structured-employment import /path/to/structured-slice
jobpipe structured-employment integrate
jobpipe intelligence validate /path/to/intelligence-slice
jobpipe intelligence import /path/to/intelligence-slice
jobpipe intelligence inspect --limit 100
jobpipe intelligence opportunities --limit 100
jobpipe opportunities list --exclude-irrelevant --min-fit 40
jobpipe opportunities inspect CRAWL_ID RECORD_ID --json
jobpipe opportunities verify-batch --dry-run --limit 10 --json
jobpipe opportunities prepare CRAWL_ID RECORD_ID --json
jobpipe opportunities prepare-batch --target CRAWL_ID:RECORD_ID --request-id batch-001 --json
jobpipe opportunities packages --json
```

`jobpipe init` is required once on existing v0.6.3 workspaces to install the
additive `opportunity_action_receipts` table before using new CLI/MCP tools.

One explicitly requested availability check is bounded to an 8-second request,
three same-origin redirects, and a 1 MiB response. It does not authenticate,
submit, or send outreach. The explicit `destination-review` operation records a
human's decision about a candidate route; import never marks a route verified.
See [sidecar semantics](docs/INTELLIGENCE_SIDECAR.md) and
[opportunity verification](docs/OPPORTUNITY_VERIFICATION.md). The authentic
v0.4.0 replay, practical yield, live-check results, and performance measurements
are recorded in [v0.6.3 verification](docs/VERIFICATION_V0.6.3.md); the v0.5.1
corpus funnel and v0.6.4 checks are in
[v0.6.4 verification](docs/VERIFICATION_V0.6.4.md).

## Main CLI Workflows

### 1. Set up the workspace

- Run `jobpipe init` once in a fresh checkout.
- Review `data/job_sources.yaml`, `data/search_profiles.yaml`, and `data/knowledge.yaml` if you want to tune the defaults.
- Edit `data/profiles/candidate.yaml` and `profile.md` to match your current background.

### 2. Ingest and score jobs

- `jobpipe ingest` fetches jobs from the configured sources.
- Each job receives a deterministic fit score, role-family classification, and risk/quality metadata.
- `jobpipe list` shows the current queue and `jobpipe show <job-id>` shows the breakdown.

### 3. Review and learn

- Use `jobpipe review` for a single-job decision loop.
- Use `jobpipe batch-review` to step through the ranked queue.
- When prompted, choose `saved`, `skipped`, `packaged`, or `applied` and optionally add a reason code and note.
- `jobpipe feedback-report` shows how the deterministic learner is changing role-family and keyword weights.

### 4. Package and apply

- `jobpipe save <job-id>` marks a job as worth keeping.
- `jobpipe package <job-id>` writes `job.md`, `fit.md`, `resume-tailored.md`, `cover-note.md`, and `apply.md` into the job-specific bundle directory.
- `jobpipe apply-flow <job-id>` opens the apply URL, shows the generated files, and asks for manual confirmation before marking the job applied.
- `jobpipe application-execution --help` shows the supervised Greenhouse workflow, which keeps submission behind a separate, snapshot-bound human approval.
- Install `pip install -e ".[browser]"` and `playwright install chromium` to use browser execution. See [docs/APPLICATION_EXECUTION.md](docs/APPLICATION_EXECUTION.md) for supported forms and the synthetic acceptance flow.

### 5. Track outcomes

- `jobpipe status <job-id> <status>` updates the application tracker.
- `jobpipe due` lists follow-ups.
- `jobpipe analytics` and `/analytics` summarize local tracker data and surface the top jobs to apply today.

## Knowledge Representation and Scoring

Job Pipe uses a deterministic knowledge graph rather than an LLM for core ranking.

- `data/knowledge.yaml` defines canonical concepts, aliases, related concepts, role-family links, the available goals, and goal-dependent modifiers.
- `data/search_profiles.yaml` selects one active goal and role preference tiers: `preferred`, `acceptable`, and `avoid`. Acceptable roles are neutral rather than conflicts.
- `data/learned_weights.yaml` stores feedback-driven adjustments derived from saved, skipped, packaged, and applied decisions.
- `score_job_fit_v1` combines base signals, goal modifiers, knowledge matches, preference tiers, practical constraints, and learned feedback weights.
- Use `python3 -m jobpipe.cli goals`, `python3 -m jobpipe.cli goal get`, and `python3 -m jobpipe.cli goal set <goal-id>` to inspect or change the current objective.
- The score is explainable: CLI details and dashboard views show the notes that produced the final fit score.
- `score_job_fit_v1` is the canonical user-facing fit score. SQLite `fit_score` is a cache for convenience, not the source of truth.

## Analytics and Dashboard

The local FastAPI dashboard runs on `127.0.0.1:8765`.

- `/` shows the overview summary.
- `/jobs` provides filters for provider, company, score, packaging, follow-up due status, and text search.
- `/kanban` groups jobs by pipeline stage.
- `/views` links to saved filter presets.
- `/followups` lists applied jobs that need attention.
- `/analytics` summarizes applications today, applications this week, the current goal, jobs with positive goal impact, skip reasons, and role-family rates.

The dashboard is read-only except for the same workflow actions exposed in the CLI: save, skip, package, open apply, open package, copy text, and move status.

## Example Usage

```fish
jobpipe init
jobpipe ingest
jobpipe review
jobpipe show 1
jobpipe save 1
jobpipe package 1
jobpipe apply-flow 1
jobpipe analytics
```

## Testing

Run the full test suite from the repository root:

```fish
./venv/bin/python -m pytest -q
```

Useful focused checks:

```fish
./venv/bin/python -m pytest tests/test_web.py -q
./venv/bin/python -m pytest tests/test_package_generation.py tests/test_deterministic_learning.py -q
```

## Roadmap / Next Improvements

- Add more provider adapters so ingest covers more of the job sources you actually use.
- Expand analytics with better follow-up planning and decision-history views.
- Harden status and feedback validation across the CLI and dashboard.
- Grow the knowledge graph and role packs for additional job families.
- Keep adding regression tests around ingest, packaging, and dashboard filters as the workspace evolves.

## Agent interface and MCP

Job-Pipe exposes 74 named local MCP tools over stdio (64 visible with default
permissions): 32 core tools for controlled
source refresh, verification and trials, canonical search and scoring,
evidence-based eligibility, discovery index/inbox, tracking, saving, and package
preparation; 8 persistent shortlist-first workflow operations; 9 supervised
Greenhouse execution operations; 7 external acquisition operations; 6 structured
employment operations; and 12 intelligence/opportunity operations, including a
filterable independent opportunity queue, evidence inspection, bounded batch
verification, grounded preparation, and package readiness review. Read-only is the default. Tool visibility and
calls depend on independent startup flags: `--enable-source-trials` for network
trials, `--enable-ingest` for ingestion, `--enable-local-writes` for saving and
package preparation, separate inbox/verification/promotion flags, and separate
execution and submission flags. Initial MCP preparation requires confirmed
eligibility (explicit draft mode can prepare needs-review jobs as blocked drafts).
No MCP tool can manufacture approval; submission is Greenhouse-only, requires a
separate permission, and still requires a local CLI human approval grant.

See [the agent interface guide](docs/AGENT_INTERFACE.md) for installation,
Codex/Antigravity setup, permissions, schemas, and protocol validation.

## Discovery index and employment inbox

Direct Greenhouse and Lever discovery links can be checked with the bounded
`jobpipe discovery verify` commands. Verification evidence and limitations are
documented in the [Discovery index guide](docs/DISCOVERY_INDEX.md).

Job-Pipe can search a local SQLite FTS5 index of accepted and rejected ATS
discoveries, with source observations and conservative deduplication. An
optional read-only Gmail connection imports employment alerts and proposes
application events without changing application statuses. Promotion to the
canonical pipeline requires an identified ATS posting. See
[Discovery index](docs/DISCOVERY_INDEX.md), [Inbox ingestion](docs/INBOX_INGESTION.md),
and [Agent interface](docs/AGENT_INTERFACE.md) for permissions and commands.

## Email extraction review

Use `jobpipe inbox extraction-audit --json` to inspect extraction quality and
`jobpipe inbox reprocess --dry-run --limit 50 --json` to preview bounded
corrections. See [inbox ingestion](docs/INBOX_INGESTION.md) for backup, Gmail
refetch, privacy, and recovery details before applying corrections.

## Agent-native workflows

Job-Pipe provides persistent, agent-independent shortlist-first search, selection, application preparation and review through MCP and `jobpipe workflow`. See the [agent workflow integration guide](docs/agent-workflows.md) for permissions, resumption, trusted local submission approval, limits and a synthetic Chromium demonstration.

## Next application batch

`jobpipe shortlist --view next` ranks the discovery index with current preferences
and the canonical scorer. Use `review`, `followups`, or `all` for uncertainty,
prior applications, and retained leads. Manual application links rank independently
of browser support. See the [architecture overview](docs/ARCHITECTURE.md) and
[discovery index guide](docs/DISCOVERY_INDEX.md) for ranking, refresh, and
verification boundaries.
