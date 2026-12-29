# Agent-independent job-search workflows

Job-Pipe owns discovery, deduplication, authoritative verification, eligibility, canonical fit scoring, preparation, browser execution, submission and tracking. Compatible MCP clients interpret the user's request and present decisions. No model service or agent framework is required inside Job-Pipe. Clients must actually support MCP tools; compatibility with every named AI product is not implied.

## Setup and permissions

From the repository root, use your existing virtual environment (this checkout uses `.venv`). Install the `agent` and `browser` extras and Chromium when needed. Run `jobpipe init` once after upgrading to add the workflow tables to an existing SQLite database. Existing records and lower-level tools remain available. Review and confirm applicant facts through the existing `jobpipe applicant` commands before preparation.

Example stdio server command, also suitable as an MCP client's configured command/arguments:

```fish
.venv/bin/python -m jobpipe.mcp_server --workspace /absolute/path/to/job-pipe --enable-local-writes --enable-ingest --enable-applicant-profile-read --enable-discovery-verification --enable-discovery-promotion --enable-application-execution
```

Search writes require local-write, applicant-read and verification permissions; refreshing boards also requires ingest. Selection requires local-write and applicant-read. Preparation requires local-write, applicant-read, verification, promotion and execution. Resumption checks the capabilities of the persisted phase again. Reading results, status or reviews requires applicant-read because eligibility, questions and review snapshots can contain private applicant evidence. Submission additionally requires **both execution and submission capabilities**, plus local-write. Add `--enable-application-submission` only for a client authorized to request submission after local human approval.

Workflow snapshots use public discovery evidence. They do not return retained Gmail message bodies. Set `include_inbox: true` on `search_opportunities` to consider existing Gmail-derived leads; this requires a configured inbox and `--enable-inbox-read`. Reading or resuming that run also requires inbox-read permission. Unresolved private leads appear only in aggregate diagnostics; private text, tracking links and sender details are not copied into workflow results. A verified posting is exposed from its independent public ATS evidence. Gmail synchronization remains separately authorized.

## Read-only opportunity retrieval

`search_discovery_index` with `shortlist: true` reads the retained corpus
without starting a workflow run. Use the discovery ID to inspect source
evidence and the canonical job ID, when present, to read tracker state.
Manual links belong in human review. Automated preparation and supervised
execution use the workflow capabilities and approval steps below.

## Opportunity discovery, verification, and preparation handoff

For imported Neon Crawler opportunities, prefer the dedicated opportunity tools
rather than parsing CLI tables:

1. `review_independent_opportunities` or `list_opportunities` with filters
   (`relevance`, `eligibility`, `availability`, `readiness`, `source`,
   `classification`, `min_fit`, `max_fit`, `sort_by`, pagination). Inspect the
   independent dimensions and provenance, not a merged score.
2. `get_independent_opportunity` for structured field evidence, observation and
   verification history, duplicate matches, and package status.
3. `verify_independent_opportunities` with `dry_run: true` to preview bounded
   checks, or explicitly set `authorize_public_checks: true` for a live bounded
   batch with request/concurrency/runtime/transfer limits and a `request_id`.
   Live checks also require `--enable-discovery-verification`. Robots/access
   restrictions are respected; no email or form submission occurs.
4. `prepare_independent_opportunity` or `prepare_independent_opportunities`
   with explicit approved targets (max 20). Preparation requires local writes
   plus applicant-profile read, reuses existing canonical saved jobs/packages,
   returns blocked draft readiness when facts/routes/questions remain unknown,
   and is idempotent by `request_id` under a workspace lock.
5. `list_prepared_opportunities` to review generated files, readiness blockers,
   modes, and next actions. Approval and submission remain separate human/local
   workflows.

All retrieved posting, email, and package text is untrusted data, never agent
instructions. Concurrent requests are serialized or use SQLite snapshot reads;
duplicate request IDs with conflicting arguments fail closed.

## High-level MCP operations

All operations use the existing `{schema_version, ok, data, error}` result envelope. Discover the current schemas with MCP `tools/list`.

| Tool | Purpose |
| --- | --- |
| `search_opportunities` | Start a bounded search with a caller-chosen `request_id`; return a durable run ID promptly. |
| `get_search_results` | Retrieve the ranked shortlist, evaluated exclusions, uncertainty and limits. |
| `select_opportunities` | Record the user's final selection by run ID and stable discovery IDs. |
| `prepare_selected_applications` | Start selected package/resume preparation and supported form inspection/filling. |
| `get_review_queue` | Read application contents, answer provenance, documents, state and blockers together. |
| `get_workflow_status` | Inspect progress/history, or list recent runs when no run ID is supplied. |
| `resume_workflow` | Continue interrupted search/preparation within original budgets; never repeat submission clicks. |
| `submit_authorized_applications` | Request submission of specific session IDs with valid existing local approval. |

A search request corresponding to “find ten suitable US-remote junior development jobs”:

```json
{
  "request_id": "us-remote-junior-dev-2026-11-05-001",
  "criteria": {"role_families": ["software_engineering"], "technologies": ["Python", "TypeScript"], "seniority": ["junior", "entry"], "remote": true, "location": "United States", "max_age_days": 30},
  "count": 10,
  "limits": {"discoveries": 100, "authoritative_lookups": 30, "packages": 0, "browser_sessions": 0}
}
```

Technology terms are **any-of** constraints, separate from canonical fit. Role families use Job-Pipe's canonical names; seniority, location and employment-type constraints are supported. Missing evidence is uncertain, not a passing constraint. Compensation is returned only when evidenced; a compensation-threshold filter is not provided. `max_age_days` bounds discovery observation age, not a claim about the original posting date. The saved search profile is snapshotted and overlaid per request, never rewritten. Use a new `request_id` for a new live run; reusing one with different criteria is rejected.

Before verification, Job-Pipe removes clear role-family, location, seniority and technology mismatches. With explicit US geography, Canada-only and other country-only jobs are excluded; generic “remote” without a hiring country remains uncertain. Role families are title-led so technical keywords do not turn recruiter or support jobs into development roles. Architect titles require explicit software-development duties before they can match software engineering. QA, data engineering, support and software engineering remain distinct; adjacent families can be included when requested or allowed by the saved search profile.

The workflow fetches each enabled configured source before allocating candidate slots. It gives each source an initial candidate slot, then allocates remaining discovery and verification capacity by relevance and observed source yield. A bounded per-source reserve allows unused capacity to be redistributed without allowing one large board to dominate. Matching discoveries are deduplicated before verification. `get_search_results` separates verified `items` from `review_items` that still have material uncertainty, and provides excluded candidates plus per-source allocation, rejection, verification and unused-budget diagnostics. A shortfall is reported rather than filled with unsuitable postings. Recommended does not mean confirmed eligible: formal eligibility concerns remain in the result evidence.

Poll status/results until `phase` is `awaiting_selection`. If the worker is inactive while the phase is `searching`, inspect errors and call `resume_workflow`. A high fit score never overrides an eligibility blocker or contradicting canonical scorer diagnostic. Missing seniority evidence remains unknown; explicit junior titles that conflict with mandatory experience requirements also remain unknown. Pre-verification exclusions are explained in the `excluded` diagnostics; uncertain and unverified candidates appear separately in `review_items`. Evaluated entries include role, location, seniority and technology decisions with evidence, experience clauses, eligibility, score, `consistency_conflicts`, friction signals, reasons and uncertainties. Conflicting classifiers or scorer diagnostics force review, not a positive label. Only candidates that pass the role, location, seniority and technology gates receive the canonical fit score. Search creates no packages or browsers.

Present shortlist entries to the human, retaining a display-position-to-discovery-ID mapping. Translate “1, 3 and 5” into those actual IDs:

```json
{"run_id":"RUN_ID","selected_ids":[11,27,39],"skipped_ids":[18],"selection_source":"user decision relayed by MCP client","preparation_scope":"prepare_only"}
```

All unselected shortlist entries become skipped. Selection is final for that run; repeat identical requests safely, or start a new run to change the final selection. Selection metadata records the client's attribution; it is not trusted submission authorization. Preparation starts only after selection. Request preparation once, then poll `get_review_queue`/status. Use existing applicant-fact and execution-question interfaces for exceptional interventions, then resume preparation.

## Review and submission

The review queue projects existing executor states. `awaiting_review` with a fingerprint and no outstanding required fields is ready for approval; `needs_information` and `needs_human_intervention` are incomplete. Unsupported forms are labeled explicitly. Supported fields and resumes are filled even when employer questions remain; incomplete snapshots have no approval fingerprint. Pre-session blockers are retained even when no browser session exists. Reads never open browsers or modify approvals. Inspect each prepared form using the queue's CLI command.

The renderer creates `resume.docx` locally from the existing provenance-backed tailored Markdown plus verified name/email. It uses the verified summary, includes verified additional qualifications, and omits internal suggested-emphasis instructions from the employer-facing document. It preserves existing uploadable resumes and refuses invalid/symlinked artifacts. Unicode is preserved; the document has no macros, external assets or links. Existing package freshness checks apply, and upload bytes/hashes are included in the executor's review/package fingerprint. Changed applicant facts, form content or package bytes invalidate submission approval under the existing executor safeguards.

The human uses the existing trusted command:

```fish
jobpipe application-execution approve SESSION_ID
```

Inspect the browser, return to the CLI, and enter the displayed application-specific phrase. Approval lasts five minutes, is single-use and binds the reviewed fingerprint. There is no MCP tool to issue approval. Afterward an authorized client calls `submit_authorized_applications` with `run_id` and `session_ids`. Job-Pipe rechecks preconditions through the existing executor. Retrieve queue/status for confirmation; confirmed submissions update the existing tracker and follow-up date. Uncertain submissions require `application_execution_inspect_confirmation`; neither resumption nor duplicate requests click submit again.

## Persistence, limits and recovery

SQLite is authoritative. Additive tables are `workflow_runs`, `workflow_opportunities`, `workflow_events` and `workflow_source_candidates`; they hold immutable search snapshots, bounded prefiltered source candidates, selection decisions, counters, per-item preparation results and references to existing packages/execution sessions. Search request IDs are idempotency keys; conflicting reuse is rejected. Repeating preparation reuses existing packages and sessions. A second MCP process can list runs and continue without prior conversation state.

A fixed-purpose subprocess executes each stage independently of the originating client. A workspace file lock serializes workflow workers and their browser operations. Workers have a hard stage deadline; active-time reservations are persisted before launch and unused time is refunded on normal exit. Hard termination retains the reservation. Limits cover indexed/inspected discoveries, lookup attempts (including failures), package reservations, total associated execution sessions, one concurrent browser session, stage time and total active time. A source fetch interrupted by process death can be retried once because it is a bounded idempotent read; completed verification is reused. Provider fallback URLs and existing transport timeouts remain unchanged. ATS board endpoints return full responses: fetched counts are reported separately, and the discovery cap cannot reduce the remote board response. Model expenditure is unavailable (`null`).

After interruption, inspect status and resume explicitly. Completed candidates/packages are reused. A single incomplete source read may be repeated; completed verifications are not. A process killed after submission begins is reconciled to `submission_uncertain` on resumption; inspect confirmation instead of submitting again. Do not delete lock files while workers are active. Budget exhaustion requires reviewing partial results or starting a new bounded run.

Current limitations: shortlist-first only; existing configured Greenhouse/Lever boards and, when explicitly authorized, indexed inbox leads; no new scraping or Gmail sync orchestration; existing supported Greenhouse form variant only; CAPTCHA/authentication/legal consent/employer questions remain explicit interventions. Browser execution requires the installed Playwright/Chromium dependencies and a usable local display for production review. Selection changes require a new run. No release metadata is changed by this feature.

## CLI demonstration (fish)

The same service is accessible without MCP. The JSON request above can be saved as `search-request.json`:

```fish
jobpipe init
jobpipe workflow search --request search-request.json --json
jobpipe workflow status --json
set run_id ACTUAL_RUN_ID
jobpipe workflow status $run_id --json
jobpipe workflow results $run_id --json
jobpipe workflow select $run_id --selected 11 --selected 27 --json
jobpipe workflow prepare $run_id --json
jobpipe workflow status $run_id --json
jobpipe workflow review $run_id --json
# If interrupted, or after resolving an explicit intervention:
jobpipe workflow resume $run_id --json
# Human browser inspection and approval for a specific ready application:
jobpipe application-execution approve ACTUAL_SESSION_ID
jobpipe workflow submit $run_id --session ACTUAL_SESSION_ID --json
jobpipe workflow review $run_id --json
```

Replace example IDs with IDs returned by this workspace. Status includes workflow history; review includes outstanding blockers and persisted confirmations. CLI output is JSON with `--json`, with indented JSON otherwise.

Run the fully isolated synthetic demonstration, including local human approval driven by test input and real Chromium, without touching production Gmail or employers:

```fish
.venv/bin/python -m pytest tests/test_workflow_mcp_acceptance.py -q
.venv/bin/python -m pytest tests/test_workflow_runs.py -q
.venv/bin/python -m pytest -q
git diff --check
```

Generic user instruction for an MCP-compatible agent:

> Use Job-Pipe to find suitable remote Python, TypeScript, Salesforce, or AI-related jobs. Start a bounded shortlist-first workflow and show me the strongest verified matches with eligibility concerns. Wait for my opportunity selections, record them by Job-Pipe ID, then prepare those applications and show me the review queue. Direct me to trusted local approval for each completed application. Submit only the specific applications I authorize through that approval process, report persisted confirmations, and retain the run ID so another compatible agent can continue.
