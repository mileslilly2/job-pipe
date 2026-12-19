# Discovery and the next application batch

Run these commands from the checkout root in fish. They use this checkout's
virtual environment and Python module entrypoint. No package or browser session
is created by refresh, search, verification, or shortlist review.

```fish
cd /home/miles/Documents/job-pipe
source .venv/bin/activate.fish

# Install additive database tables; preserve existing configuration and tracker rows.
python3 -m jobpipe.cli init

# Optional: refresh the already connected read-only employment inbox.
python3 -m jobpipe.cli inbox status --json
python3 -m jobpipe.cli inbox sync --days 30 --max-messages 200

# Refresh configured ATS boards and review the current matches.
python3 -m jobpipe.cli ingest --diagnostics
python3 -m jobpipe.cli shortlist --view next --limit 20
python3 -m jobpipe.cli shortlist --view review --limit 20
python3 -m jobpipe.cli shortlist --view followups --limit 20
```

Skip inbox sync when no inbox is connected. Existing local observations, ATS
ingestion, and manual imports work independently of Gmail. Sync retains existing
inbox scope, suppression, and read-only access rules; email application events
remain proposals and do not automatically change tracker statuses.

To verify the strongest 20 review candidates rather than start with the oldest
discovery IDs:

```fish
set -l discovery_ids (python3 -m jobpipe.cli shortlist --view review --limit 20 --json | python3 -c 'import json, sys; print("\n".join(str(j["discovery_id"]) for j in json.load(sys.stdin)["items"]))')
for discovery_id in $discovery_ids
    python3 -m jobpipe.cli discovery verify $discovery_id
end
python3 -m jobpipe.cli shortlist --view next --limit 20
python3 -m jobpipe.cli shortlist --view review --limit 20
```

Supported ATS references use the existing verifier. Other URLs remain uncertain;
verification does not launch a browser or invent an ATS identity.

For a bounded index-wide verification pass:

```fish
python3 -m jobpipe.cli discovery verify-batch --limit 100 --deadline-seconds 60 --json
```

Fresh successful checks are reused. Continue with `--offset` set to the returned
`next_cursor`; this is an ID cursor, not a row count. A batch can exceed the
deadline by the duration of its final in-flight request. Requests retain the
existing eight-second connection timeout. Concurrent imports or merges can
change subsequent pages; each batch snapshots its own IDs.

## Review queues and evidence

- `next`: matching, unsubmitted opportunities with current positive application
  evidence. This is a manual action queue, not a submission approval.
- `review`: uncertain links, incomplete postings, uncertain preferences, or strong
  identity conflicts. Use `--min-fit 0` to inspect low-score/incomplete leads.
- `followups`: applied/interview/offer records, including assessment notes,
  regardless of current fit thresholds. It includes future follow-ups as well
  as currently due ones; `jobpipe followups` remains the due-only view.
- `all`: every visible discovery, including archived, dead, closed, and
  out-of-preference records. Fit/risk thresholds do not hide history in this view.

The default fit threshold remains 70; `--max-risk` filters known analysis risk
in `next` and `review`. Missing risk is shown as unknown. Ranking uses the
canonical scorer and current profile/learned weights before pagination. Executor
support and package readiness do not modify fit. Eligibility concerns remain
visible; confirmed ineligibility excludes an opening from `next`.

Every row shows title, role family, employer, location, current fit and scoring
notes, tracker status, best visible application URL, link status, last check,
missing fields, duplicate flags, and application notes/follow-up dates.
`--json` also includes the evidence source and previous successful verification.

```fish
python3 -m jobpipe.cli shortlist --view all --limit 100 --json
python3 -m jobpipe.cli discovery search --sort-by fit --limit 20
python3 -m jobpipe.cli discovery search --filter-outcome rejected --limit 20
```

`discovery show ID --json` includes all authorized source observations, variations,
possible duplicates, and user link-report history. `discovery verification-evidence
ID --json` retains detailed ATS attempts. Public MCP reads continue to exclude
private inbox observations, reports, and private-only duplicate evidence.

## Manual URLs and handoff

`add-url` retains the URL even if extraction is incomplete. A successful HTML
request alone does not establish that applications are open. An actual configured
ATS board observation is labeled `employer_observed`; a matching single-posting
lookup is labeled `verified_active`. Missing/incorrect posting identity, timeouts,
access blocks, rate limits, and unsupported destinations do not establish closure
or availability. A failed check displays `inconclusive` while retaining prior
successful evidence separately.

Use the **discovery ID** shown by the shortlist for these commands, replacing 123
with the selected discovery. Reports apply to the selected URL, not every future
URL for that employer or opening:

```fish
python3 -m jobpipe.cli discovery report-link 123 --status open --note "I checked the posting and the application form is open"
python3 -m jobpipe.cli discovery report-link 123 --status dead --note "The application link is dead"
python3 -m jobpipe.cli discovery report-link 123 --status unknown --note "Clear my previous report; check again"
```

User-open reports and positive ATS evidence are current for seven days.
User-dead reports persist through reimports until explicitly cleared by another
user report; conflicting later ATS evidence does not silently erase them. A
report does not change application status, notes, follow-up dates, or executor
verification. Jamf's existing exact note `Application link is dead.` is displayed
as legacy user evidence without rewriting that note. Its check time remains unknown;
a tracker update timestamp is not proof of when the link was checked.

For a selected saved job, use its **job ID** with the existing `package` and
`apply-flow` commands. Unsaved authoritative ATS discoveries can first use
`discovery promote`. New workflow runs also return manual destinations and a
`manual_application_handoff` preparation state for user-confirmed manual links;
this state launches no executor session and grants no submission approval.
Historical workflow result snapshots retain their existing behavior.

## Identity and migration compatibility

All fetched valid ATS postings enter the existing discovery index before workflow
preference/capacity filtering. Gmail and manual imports retain incomplete leads.
URL and source terms are indexed too, so URL-only leads remain findable. Text
search results show their source, URL, and explicit missing fields.
Preference rejections are evidence about a profile at ingestion time, not permanent
exclusions: shortlist preferences are evaluated again when reviewing.

Trusted ATS identities and normalized URLs deduplicate source observations.
Normalization strips only the established tracking-parameter allowlist and
preserves posting IDs and identity-bearing query parameters. Employer/title
similarity is only a possible duplicate. Conflicting IDs on the same ATS are not
collapsed because they happen to share a generic URL.
Text-only jobs sharing an application-form URL remain separate; manual URL
identity requires an explicitly imported posting URL.

The additive `discovery_job_members` table retains old job IDs when discoveries
are combined; canonical jobs and application rows are not deleted. Primary handoff
prefers a history-bearing job, then the oldest canonical ID. Two existing records
with independent application history remain separate and carry conflict flags.
History includes non-default statuses, notes, application/follow-up dates,
feedback, packets, and execution sessions. Merges retain observations, verification
attempts, URL reports, redirects, and private-access restrictions.

`discovery_link_reports` is an append-only local report table. Schema setup is
idempotent. `init` backfills membership from existing canonical links and reconciles
legacy strong identities without renewing observation timestamps. It refreshes
discovery/FTS projections, skips unchanged projections, and seeds
missing assets and preserves existing assets, including an explicitly empty
source list. Existing empty/missing-source ingest fallback remains unchanged.
`discovery reindex` refreshes projections and FTS without networking. No scoring
weights, package format, provider configuration, or tracker status enum changed.
Shortlist requests load one knowledge catalog and applicant snapshot for the batch;
the canonical scorer accepts that catalog without changing scoring rules.

## Disposable verification and example

```fish
python3 -m pytest tests/test_discovery_batch.py tests/test_discovery_index_v032.py tests/test_verification.py tests/test_workflow_shortlist_quality.py tests/test_fit_score_consistency.py tests/test_tracker.py tests/test_web.py -q
python3 -m pytest -q
git diff --check
```

The sanitized fixture retains the previous batch's job IDs. This output was
generated with a disposable database, seeded profile, synthetic job descriptions,
and a synthetic manual destination. These scores are **fixture scores**, not a
live reassessment of the four applications:

The complete rendered CLI example is in [NEXT_BATCH_EXAMPLE.txt](NEXT_BATCH_EXAMPLE.txt).

| Job | Employer / role | Fit | Tracker | Queue | Link |
| --- | --- | ---: | --- | --- | --- |
| 15 | Example Labs / Junior Backend Engineer | 100 | saved | next | user_reported_open |
| 11 | LandOffer / Junior Software Engineer | 96 | applied | followups | unchecked |
| 13 | Jamf / Associate Software Engineer (Full Stack) | 94 | archived | inactive | user_reported_dead |
| 12 | Mercury Insurance / Software Engineer I | 92 | applied | followups | unchecked |
| 14 | Outlier / Remote Coding Expertise for AI Training | 85 | applied | followups | unchecked |

Example Labs' manual destination is
`https://careers.example.test/jobs/backend-15`, with a user report recorded at
`2026-11-16T07:06:16+00:00`. Its fit reasons include Python/backend/API matches,
junior seniority, and remote work. Outlier retains `Previously applied. Technical
assessment pending.` LandOffer and Mercury retain their application records and
follow-up dates on reimport. Unchecked links have no invented last-check time.
