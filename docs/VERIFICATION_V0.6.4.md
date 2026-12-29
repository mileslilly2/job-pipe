# Job-Pipe v0.6.4 verification

## Scope and evidence boundary

This release converts Neon Crawler v0.5.1's authentic public corpus into an
operator-ready opportunity queue, and adds independent assessment, verification,
deduplication, and preparation support for CLI, local dashboard, and MCP clients.
The operational `jobpipe.db` and workspace data were **not modified**. All import
and acceptance work used a fresh disposable workspace initialized with the
checked-in applicant/profile configuration. No Neon Crawler or external
orchestrator code was modified, no email was sent, no application was submitted,
no public network verification was performed, and no Git history operation was
run.

Public verification is fail-closed: batch live calls require both
`--enable-discovery-verification` (MCP) or explicit `authorize_public_checks`
and a separate request/CLI authorization flag (`--authorize-network`); dry-run
previews make no network request or state change. The initial corpus import
acceptance made no network requests; a later explicitly authorized bounded
batch of up to 20 read-only public checks is documented in
[Authorized operational verification experiment (2026-12-27)](#authorized-operational-verification-experiment-2026-12-27).
HTTP 200 and producer availability claims were not treated as confirmation of
current availability.

## Authentic Neon Crawler v0.5.1 corpus import

The four retained campaigns (`employment-consultancies`,
`employment-odoo-consultancies`, `employment-open-source`, and
`employment-startups`) were validated and imported in producer dependency order
into the disposable workspace:

- 41 acquisition slices (15 + 3 + 16 + 7).
- 12 structured slices (4 + 1 + 4 + 3).
- 26 intelligence sidecar slices (9 + 1 + 14 + 2).
- Acquisition replay, structured replay, and intelligence replay for the first
  slice of every campaign all returned idempotent receipts with zero inserts.
- The recipient retained 95 public discovery identities, 121 immutable
  structured employment records, 121 latest observations, 273 observed
  application destination candidates, and 26 reviewable duplicate pairs.
- 116 records were valid individual postings and integrated; 5 records were not
  validated individual postings (4 invalid candidate rows and 1 valid candidate
  row) and remained `insufficient_evidence` review entries rather than
  employment opportunities.
- Field-level provenance, acquisition/document identities, producer record IDs,
  observation history, and independent cursors were preserved. Funding records
  did not enter employment opportunity queries.

| Phase | v0.6.3 baseline seconds | v0.6.4 acceptance seconds |
| --- | ---: | ---: |
| Acquisition validation/import (all campaigns) | 46.587 | 31.403 |
| Structured validation/import | 7.146 | 4.627 |
| Structured integration | 0.839 | 0.897 |
| Intelligence import | 1.766 | 1.050 |
| Opportunity queue query (121 records, first call) | 17.866 | 2.766 |
| Opportunity queue query (repeated in-process) | — | 2.232 |

The queue improvement comes from one SQLite read snapshot, one shared search
profile/knowledge/learned-weight/applicant load, bulk destination-review and
duplicate/observation loading, and one canonical fit computation per record.
No canonical scorer/eligibility formula changed.

## Independent assessment dimensions

`jobpipe opportunities list` (equivalently `jobpipe intelligence opportunities`)
returns independent fields and a `dimensions` mapping. No single overall score
is calculated.

| Dimension | Values | Meaning / evidence |
| --- | --- | --- |
| Occupational relevance | `relevant`, `related`, `irrelevant`, `unknown` | Deterministic title + description assessment against configured target families/keywords and technical occupation vocabulary. Legal, sales, marketing, finance/accounting, HR, facilities, clinical, and manual occupations are irrelevant even when boilerplate mentions APIs/engineers. Unconventional titles (for example Forward Deployed Engineer - Integrations & Customer Success, Member of Technical Staff, contract Python developer) are recognized from technical title/description evidence. |
| Hard applicant eligibility | `eligible`, `ineligible`, `unknown`, `conflicting` | Only explicit employer hard restrictions compared with verified applicant facts: geographic exclusions/permits, work authorization/sponsorship/citizenship, professional licenses, security clearance, mandatory on-site constraints versus configured work styles, explicit student enrollment, and verified dealbreakers. Missing/ambiguous evidence stays `unknown`; worldwide remote is not conclusive; preference conflicts and years/education/technology gaps never become hard `ineligible`. |
| Competitive fit | canonical 0–100 score + band + explanatory factors | Reuses `score_job_fit_v1` exactly once with the active goal, knowledge graph, prior learned weights, and configured preferences. Factors explain seniority, experience, programming languages/technologies, domain, education, projects, and preferred qualifications without adding points or auto-rejecting. Preferred qualifications are explicitly non-blocking. |
| Posting availability | `confirmed_current`, `accessible_unverified`, `expired`, `closed_or_removed`, `inaccessible`, `conflicting_evidence`, `unknown` | Fresh explicit independent/authoritative open language is `confirmed_current`; HTTP 200, accessible pages, future deadlines, and producer availability claims are not. Fresh conflicts stay conflicting; 404/410, closure, expiry, blocked/robots/access, and missing evidence remain distinct. |
| Application destination readiness | `human_reviewed_route`, `observed_unverified`, `email_only_manual`, `requires_destination_review`, `invalid_or_unknown` | Posting review pages, general careers pages, and email-only contacts cannot become a verified application route. Only a human-reviewed supported candidate can establish readiness. |
| Evidence completeness | `complete`, `partial`, `missing` | Lists present/missing required evidence (producer identity, schema/individual validation, employer/title/description, source provenance, observation, geography, temporal, destination candidates, verification); missing critical evidence does not become promising. |
| Duplicate status | `no_candidate_recorded`, `potential_duplicate`, `identity_conflict` | Review-only duplicate evidence with source/record/document provenance and matched fields; no similarity pair is automatically merged. |

### Classification precedence

1. Invalid or non-individual record → `insufficient_evidence`.
2. Explicit past deadline/expiration → `explicitly_expired`.
3. Explicit closure → `explicitly_closed`.
4. Conflicting temporal/verification evidence → `insufficient_evidence`.
5. Hard eligibility conflict → `explicitly_ineligible`.
6. Occupational relevance `irrelevant` → `occupationally_irrelevant`.
7. Occupational relevance `unknown` → `insufficient_evidence` (never promising).
8. Fresh explicit closed → `explicitly_closed`; fresh removed/unavailable →
   `insufficient_evidence`.
9. Fresh `confirmed_current` with unresolved hard eligibility/geography →
   `requires_eligibility_review`; established eligibility but no reviewed route →
   `requires_destination_review`; all conditions plus reviewed route →
   `verified_actionable_opportunity`.
10. Otherwise relevant/related record → `promising_requires_verification`.
11. Except for terminal states, a separate unresolved duplicate attempt changes
    the classification to `potential_duplicate` for human review.

Every item also carries `reasons`, `recommended_next_action`/`next_action`,
legacy compatibility fields (`classification`, `availability_verified`,
`verification_status`, `application_destination_status`,
`applicant_eligibility_status`, `fit`, `geographic_eligibility`, etc.), and
provenance (`producer_record_ids`, source document/acquisition/URL IDs, source
IDs). `fit_score` is the canonical score cache for display only.

## Verification behavior

- Single verification performs at most one GET for the posting URL after a
  bounded robots.txt policy check (64 KiB ceiling, same-origin redirects only,
  public-address pinning, TLS validation, no cookies/credentials/forms/messages).
- Robots disallow/forbidden/unavailable fails closed as blocked; posting page is
  not requested. HTTP 404/410 is removed/unavailable, never treated as filled.
  Access limits/timeouts/cross-origin redirects/size limits are `inaccessible`
  (`verification_blocked`).
- The transient response is classified into explicit open, closed, expired,
  conflicting, or accessible-but-unverified status. Generic navigation such as
  "Apply now", "Learn more & apply", or "Open positions" is ignored. Binary
  response bodies are never stored. Evidence retains only bounded categorical
  status, deadlines (future deadline alone is not open), geographic/remote/work
  authorization labels, destination-form/link signals, identity match signals,
  HTTP status, redirects, byte count, and timestamps.
- Batch verification (`jobpipe opportunities verify-batch`,
  `jobpipe intelligence verify-batch`, MCP `verify_independent_opportunities`)
  accepts configurable `limit`, `max_requests` (1–100), `concurrency` (1–8),
  `runtime_seconds` (1–300), `max_transfer_bytes` (1 KiB–50 MiB),
  `max_response_bytes` (1 KiB–4 MiB), `timeout_seconds` (1–30), explicit targets
  or ranked promising defaults, and `request_id` idempotency. Same-origin posting
  pacing remains one second. Across-thread writes use `BEGIN IMMEDIATE` with
  busy timeout retry.
- Live batches fail closed unless explicit public authorization is supplied.
  Idempotent replay returns the original receipt with no new attempts; conflicting
  argument reuse is rejected.

## Deduplication and provenance

Identity layers remain separate: producer record ID, source document/acquisition
identity, normalized posting URL, provider requisition ID, discovery ID, and
reviewable opportunity similarity. Exact provider IDs and normalized posting URLs
continue to reuse a discovery when safe; multi-position pages quarantine ambiguous
URLs. Cross-channel review suggestions now also consider normalized employer
labels (legal suffix removal), normalized titles (work-arrangement/noise
stripping), location compatibility, and requisition/posting identifiers. Pairs
remain in `discovery_duplicates` with evidence and never merge automatically.
The queue exposes structured matched fields, peer provenance, all producer record
IDs/documents/URLs represented by the discovery, and exact-identity source
evidence.

## Preparation and orchestrator integration

- `jobpipe opportunities prepare CRAWL_ID RECORD_ID` (or positional IDs)
  evaluates the gate, explicitly creates/reuses the canonical saved job, and
  renders/reuses the existing five-file bundle via the shared preparation
  service. Irrelevant, hard-ineligible, expired, closed, and invalid records are
  refused. Unresolved eligibility/routes/answers remain explicit draft blockers;
  `apply.md` no longer labels a posting review URL as an application destination.
- `prepare-batch` requires explicit `--target CRAWL_ID:RECORD_ID` items (no
  implicit bulk approval), is bounded to 20, serialized with a workspace lock,
  and idempotent with `request_id`.
- `list-packages` (or MCP `list_prepared_opportunities`) reports existing
  package completeness, artifact sizes, readiness, provenance, blocking facts,
  and next action.
- MCP adds `list_opportunities`, `get_independent_opportunity`,
  `verify_independent_opportunities`, `prepare_independent_opportunities`, and
  `list_prepared_opportunities`, while extending
  `review_independent_opportunities` filters/sort and making single preparation
  build the deterministic package. Each operation has independent capability
  checks; no tool approves or submits.
- SQLite additivity adds only `opportunity_action_receipts` (operation,
  request_id, request hash, result JSON, timestamp) in the v0.6.4 schema.
  Existing jobs, applications, applicant facts, observations, workflows, and
  learned weights are preserved by `jobpipe init`.

## Acceptance funnel (authentic corpus)

| # | Funnel measure | Result | Limitation / reason |
| ---: | --- | ---: | --- |
| 1 | Employment records imported | 121 (116 valid individual; 5 invalid/candidate) | Full structured employment stream, not just producer's "valid individual" subset. |
| 2 | Records successfully integrated | 116 | 5 non-individual/invalid records remain validation-pending. |
| 3 | Unique opportunity identities | 95 public discoveries | Exact cross-campaign posting URLs merged with provenance preserved. |
| 4 | Occupationally relevant opportunities | 104 records (98 relevant, 6 related); 81 discoveries | 17 records classified irrelevant (legal, sales, marketing, HR, facilities, manual, administrative). |
| 5 | Explicitly ineligible opportunities | 4 valid records (6 hard ineligible including 2 non-individual rows) | Mandatory on-site arrangements conflict with configured remote/hybrid work-style constraints. No hardcoded state inference. |
| 6 | Potentially eligible opportunities | 100 relevant records with hard status not ineligible | All remain hard `unknown`: disposable workspace has verified citizenship/work authorization but no verified residence country/state; missing evidence was not invented. 0 established `eligible`. |
| 7 | Strong applicant-fit opportunities (>=80) | 8 relevant non-terminal records | Canonical fit remains separate from eligibility and availability. |
| 8 | Opportunities independently verified | 20 posting checks in the later authorized operational phase (20 accessible-unverified; 0 confirmed-current) | Initial import phase: 0; dry-run preview offered 5 candidates. Follow-up authorization covered 20 highest-ranked relevant targets. |
| 9 | Confirmed-current opportunities | 0 | All 20 checked pages lacked explicit current-open/closed status; HTTP 200/future expiration is not confirmation. |
| 10 | Verified application destinations | 0 | 273 observed candidate alternatives preserved; no human route review performed; posting reviews/emails are not verified routes. |
| 11 | Application packages prepared | 5 complete blocked draft bundles in disposable workspace (Pandalogic fit 100 reused; Uvik Middle AI 89, Technical Support 84, Full Stack 78 new; VOIDS 43 retained) | All five-file bundles grounded in local profile/projects; blocked because identity/contact/eligibility/route evidence is incomplete. |
| 12 | Opportunities awaiting human approval/review | 95 relevant unresolved/duplicate records (all 20 checked remain unresolved) | No submission or approval was granted; all remain human-review boundaries. |

Remaining reasons: 15 `occupationally_irrelevant`, 5 `insufficient_evidence`
(non-individual/invalid), 2 `explicitly_expired`, 4 `explicitly_ineligible`, 51
`potential_duplicate` review candidates (26 duplicate pairs), and 44 relevant
`promising_requires_verification`. Producer observations are `accessible_unverified`
for 118 records, expired for 2, unknown for 1. Destination readiness is 50
`observed_unverified`, 24 `email_only_manual`, and 47
`requires_destination_review`.

### Baseline comparison (same corpus, v0.6.3 vs v0.6.4)

| Measure | v0.6.3 | v0.6.4 |
| --- | ---: | ---: |
| Queue query seconds | 17.866 | 2.766 |
| `promising_requires_verification` | 74 (included irrelevant/legal/sales roles) | 44 (relevant/related only) |
| `potential_duplicate` | 40 | 51 (26 pairs; expanded cross-label/requisition evidence) |
| `explicitly_expired` | 2 | 2 |
| `explicitly_ineligible` | 0 | 4 (mandatory on-site conflict) |
| `occupationally_irrelevant` | absent | 15 |
| `insufficient_evidence` | 5 | 5 |
| `verified_actionable` | 0 | 0 |

### Representative manual inspection

- **High-fit relevant:** Pandalogic LLC — Junior / Mid-level Python Developer
  (canonical fit 100, relevance relevant, hard eligibility unknown, availability
  accessible-unverified, destination observed-unverified). Useful top queue lead;
  package generated as a blocked draft with exact missing facts
  (`contact.email`, `identity.name`, `residence.commute_locations`).
- **Unconventional related title:** VOIDS — Forward Deployed Engineer —
  Integrations & Customer Success (fit 43, relevance relevant, hard eligibility
  unknown, destination requires review). Recognized despite not matching a simple
  technical-title filter; package generated as blocked draft, with German/English
  language, experience, authorization and route gaps explicit.
- **Ambiguous geography/availability:** VOIDS as above; worldwide remote wording
  does not establish eligibility; no live verification performed.
- **Expired:** UNICEF — Backend Software Engineering (fit 71, explicitly expired
  from normalized producer deadline 2026-11-12).
- **Duplicate:** Uvik Software — Python Backend Engineer appears under two
  discoveries with different URLs; retained as `potential_duplicate` with peer
  provenance and no merge. HFT Architecture Junior Machine Learning Engineer
  similarly links multiple retained records.
- **Irrelevant:** SerpApi, LLC — Paralegal (fit 38, `occupationally_irrelevant`);
  Adanos Head of Sales and Rivalia machine operator roles likewise do not enter
  promising status despite missing eligibility fields.

## Regression and compatibility

Focused new tests (`tests/test_opportunity_v064.py`) cover relevance, hard
eligibility versus competitive fit, worldwide/geo ambiguity, generic navigation
text, unconventional titles, expired and unavailable evidence, duplicates
without merging, ranking/CLI consistency, bounded batch verification
(authorization, transfer/runtime limits, robots, replay, concurrent writes),
grounded preparation and packages, concurrent identical agent requests, MCP
capability enforcement, and schema migration. The final complete regression
suite passed **598 tests** in 642.06 seconds with one existing AnyIO/pytest
deprecation warning; `git diff --check` and the canonical import-cycle
architecture guard passed. Existing contracts remain: legacy queue fields, old
classifications excluding new irrelevant/ineligible cases, single verification
CLI, existing MCP tools, existing discovery/application history, and learned
feedback weights.



## Authorized operational verification experiment (2026-12-27)

The operator explicitly authorized bounded, read-only public network
verification of up to 20 highest-ranked, occupationally relevant opportunities
in the disposable workspace. Selection used the authentic v0.5.1 queue:
6 unique discoveries at fit >=80, 10 at fit 60–79, and the top 4 at fit 40–59
to use the authorized budget (20 unique discovery identities). Fit-100
discoveries 11 and 31 both name Uvik Software — Python Backend Engineer and are
retained as duplicate candidates; discovery 45 (Pandalogic) and 73 (MasterBorn)
complete the fit-100 group. Operational `jobpipe.db` was untouched; no emails,
messages, applications, or submissions were performed.

### Request, authorization, and resource accounting

```fish
jobpipe opportunities verify-batch --authorize-network \
  --limit 20 --max-requests 20 --concurrency 2 --runtime-seconds 300 \
  --max-transfer-bytes 20971520 --max-response-bytes 1048576 --timeout-seconds 8 \
  --request-id v064-live-20261226-01 --target CRAWL_ID:RECORD_ID ... --json
```

| Measure | Result |
| --- | ---: |
| Selected unique opportunity identities | 20 (6 at >=80, 10 at 60–79, 4 at 40–59) |
| Posting GET requests (`requests_attempted`) | 20 / 20 allowed |
| Robots policy checks | all 8 distinct origin hosts allowed; shared batch cache; bytes included below |
| Retries / redirects | 0 / 0 |
| HTTP responses | 20 × HTTP 200 |
| Transfer bytes read (including robots policy bytes) | 3,433,071 bytes (~3.27 MiB; 16.4% of 20 MiB budget) |
| Largest responses | Octopus Energy Group Lever 748,650 B; MasterBorn Lever 726,233 B |
| Batch runtime (internal / CLI wall including startup) | 19.852 s / 25.467 s |
| Persistent evidence | 20 append-only verification attempts + 1 idempotency receipt; no response bodies retained |

Limits: max 20 requests, concurrency 2, runtime 300 s, transfer 20 MiB,
per-response 1 MiB, timeout 8 s. All responses had no redirects and
`Cache-Control: no-store` false; raw bodies were transient and discarded.

### Results by opportunity

All 20 were `accessible_unknown` / projected `accessible_unverified`; **zero**
confirmed-current, closed, expired, removed/inaccessible, or conflicting
results. Each page matched its employer and posting title identity. After the
batch, all 20 queue items show one fresh verification source
(`verification_fresh: true`, status `accessible_unknown`) while
`availability_verified` remains false and classification remains unresolved
(10 `promising_requires_verification`, 10 `potential_duplicate`).
Aggregate page signals: 0 explicit deadline dates; 13 `worldwide` geographic
labels; 18 remote + 5 hybrid labels; 1 `clearance_required` label (Odette);
19 apply links, 15 application forms, 15 email-application mentions, 5 ATS
board referrals, and 2 record destinations observed on page (Pandalogic,
Odette). None of these signals alone certifies current openness, eligibility,
or a valid application route.

| # | Fit | Discovery | Employer — Title | HTTP/outcome | Geo/remote/work-auth signals | Destination signals | Duplicate |
| ---: | ---: | ---: | --- | --- | --- | --- | --- |
| 1 | 100 | 11 | Uvik Software — Python Backend Engineer | 200 `accessible_unknown` (42686 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | potential_duplicate (31) |
| 2 | 100 | 31 | Uvik Software — Python Backend Engineer | 200 `accessible_unknown` (263940 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | potential_duplicate (11) |
| 3 | 100 | 45 | Pandalogic LLC — Junior / Mid-level Python Developer | 200 `accessible_unknown` (30066 B) | remote:hybrid/remote | apply-link, email-mention, observed-dest-on-page | no_candidate_recorded |
| 4 | 100 | 73 | MasterBorn — Middle Backend Developer (Python) | 200 `accessible_unknown` (726233 B) | remote:hybrid/remote | form, apply-link, ATS-link | potential_duplicate (78) |
| 5 | 89 | 69 | Uvik Software — Middle AI Engineer | 200 `accessible_unknown` (268436 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 6 | 84 | 70 | Uvik Software — Technical Support Engineer (Weekdays) | 200 `accessible_unknown` (263105 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 7 | 78 | 64 | Uvik Software — Full Stack Developer (Python/React) | 200 `accessible_unknown` (263466 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 8 | 71 | 17 | Addepto — Data Engineer (Spark) | 200 `accessible_unknown` (30169 B) | geo:worldwide, remote:remote | apply-link | no_candidate_recorded |
| 9 | 69 | 46 | Uvik Software — Data Scientist | 200 `accessible_unknown` (262083 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 10 | 68 | 10 | HFT Architecture — Junior Machine Learning Engineer | 200 `accessible_unknown` (40992 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | potential_duplicate (25,34) |
| 11 | 68 | 34 | HFT Architecture — Junior Machine Learning Engineer | 200 `accessible_unknown` (23935 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | potential_duplicate (10,25) |
| 12 | 67 | 47 | Outset — Backend Software Engineer | 200 `accessible_unknown` (24687 B) | none detected | ATS-link | potential_duplicate (76) |
| 13 | 66 | 5 | Odette Technologies — Data/ML Engineer (Python) | 200 `accessible_unknown` (41288 B) | remote:hybrid/remote, work-auth:clearance_required | form, apply-link, email-mention, observed-dest-on-page | no_candidate_recorded |
| 14 | 64 | 12 | Evaboot — Agentic Python Engineer | 200 `accessible_unknown` (41475 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 15 | 63 | 63 | Uvik Software — Middle+/Senior Data Engineer | 200 `accessible_unknown` (266531 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 16 | 60 | 78 | MasterBorn — Middle Backend Developer (Python) | 200 `accessible_unknown` (23587 B) | remote:remote | form, apply-link, email-mention, ATS-link | potential_duplicate (73) |
| 17 | 58 | 35 | Octopus Energy — Full Stack Data Scientist | 200 `accessible_unknown` (24405 B) | remote:hybrid/remote | apply-link, ATS-link | potential_duplicate (41) |
| 18 | 58 | 41 | Octopus Energy Group — Full Stack Data Scientist | 200 `accessible_unknown` (748650 B) | remote:hybrid | apply-link, ATS-link | potential_duplicate (35) |
| 19 | 56 | 36 | HFT Architecture — Backend Developer | 200 `accessible_unknown` (23348 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | no_candidate_recorded |
| 20 | 55 | 25 | HFT Architecture — Machine Learning Engineer | 200 `accessible_unknown` (23989 B) | geo:worldwide, remote:remote | form, apply-link, email-mention | potential_duplicate (10,34) |

### Duplicate evidence investigated

Four potential-duplicate pairs had both sides checked:

- **Uvik Software — Python Backend Engineer** (discoveries 11 and 31):
  `www.python.org/jobs/8174/` and `uvik.net/career/python-backend-engineer/`
  both accessible; normalized employer/title match, no shared canonical URL or
  requisition identifier, no merge.
- **MasterBorn — Middle Backend Developer (Python)** (73 and 78):
  `jobs.lever.co/masterborn-2/...` and `builtwithdjango.com/jobs/2479/...`
  both accessible; Lever ATS link vs board page; no shared identifier, no merge.
- **HFT Architecture — Junior Machine Learning Engineer** (10 and 34):
  `www.python.org/jobs/8176/` and `hftarchitecture.com/careers/junior-machine-learning-engineer?...`
  both accessible; discovery 25 (Machine Learning Engineer) is also linked to
  both in the review graph; no merge.
- **Octopus Energy / Octopus Energy Group — Full Stack Data Scientist**
  (35 and 41): `djangojobs.net/jobs/full-stack-data-scientist` and
  `jobs.lever.co/octoenergy/...` both accessible; differing employer labels
  and URLs, no merge.

Outset discovery 47 and HFT discovery 25 also carry potential duplicate peers
(76 and 10/34 respectively); selected-side checks did not resolve those pairs.
All duplicate pairs remain human-review evidence only.

### Representative opportunities worth pursuing after unresolved checks

- **Pandalogic LLC — Junior / Mid-level Python Developer (fit 100, discovery
  45):** strongest non-duplicate lead. Page remained accessible and showed
  apply-link/form/email evidence plus the recorded destination, with matching
  employer/title. Pursuit requires confirming the applicant's actual residence
  and contact/identity facts and reviewing the observed destination; package
  draft is ready as blocked.
- **MasterBorn and Uvik Python Backend (fit 100 duplicate pairs):** both sides
  of each pair were accessible. Resolve the duplicate identity first (MasterBorn
  Lever ATS page vs builtwithdjango board page; Uvik employer career page vs
  python.org listing), then choose one canonical source before preparation.
- **Addepto — Data Engineer (Spark) (fit 71, discovery 17):** non-duplicate
  page with apply link and worldwide-remote wording; worth eligibility/route
  review.
- **Evaboot — Agentic Python Engineer (fit 64, discovery 12):** non-duplicate
  page with explicit form/apply-link/email mentions and worldwide-remote
  wording; good AI-automation fit pending profile facts and destination review.
- **HFT Architecture — Backend Developer (fit 56, discovery 36):** non-duplicate
  accessible page with form/apply-link/email and remote/worldwide signals; worth
  review if residence and role-fit evidence hold up.

Hold for further evidence: Uvik Middle AI/Technical Support/Full Stack/Data
Scientist roles (producer permitted-country lists excluded the US while live
pages carried categorical worldwide labels), Odette (clearance label and
email/form discrepancy; destination still email-only-manual), Outset (ATS-only
page and unverified duplicate peer), and Octopus (hybrid/duplicate geography
conflict). No candidate is labelled confirmed-current or actionable.

### Grounded draft packages

Packages were prepared only for strongest non-duplicate candidates; the
fit-100 Uvik pair and MasterBorn pair were intentionally left unprepared until
duplicate identity review. Both duplicate fit-100 groups remain visible review
items rather than hidden merges.

| Candidate | Job ID | Fit | Mode / readiness | Blockers |
| --- | ---: | ---: | --- | --- |
| Pandalogic LLC — Junior / Mid-level Python Developer (45) | 1 | 100 | draft, blocked (`reused: true`) | `contact.email`, `identity.name`, `residence.commute_locations` |
| Uvik Software — Middle AI Engineer (69) | 4 | 89 | draft, blocked | `contact.email`, `identity.name`; work location/permitted remote region unresolved; work authorization unverified |
| Uvik Software — Technical Support Engineer (Weekdays) (70) | 5 | 84 | draft, blocked | `contact.email`, `identity.name`; hiring region/workplace arrangement unresolved; work authorization unverified |
| Uvik Software — Full Stack Developer (Python/React) (64) | 6 | 78 | draft, blocked | `contact.email`, `identity.name`; seniority/required experience and region unresolved; work authorization unverified |

Each has five complete files (`job.md`, `fit.md`, `resume-tailored.md`,
`cover-note.md`, `apply.md`) grounded in the disposable local profile/projects
(with no invented skills or claims). `apply.md` keeps the posting review URL
separate and states that an application destination must be resolved. Because
the disposable applicant profile is in legacy storage mode, package
provenance rows are absent (`mode: null` in package review) and readiness
remains `blocked`; no submission occurred. The VOIDS forward-deployed package
(job 2, fit 43) from the initial acceptance remains in the same disposable
workspace.

### Why the disposable applicant profile lacks verified residence

The disposable workspace was initialized from the tracked workspace inputs
`data/profiles/candidate.yaml` and `profile.md`. The checked-in candidate
`eligibility` block contains only verified US citizenship and US work
authorization; its own comment states “Residence, experience, and enrollment
remain unknown.” The `profile.md` uses placeholder/example values. The
workspace was never activated via `applicant import --accept` and no
residence fact was attested, so `jobpipe applicant show` reports
`storage_mode: legacy` and no residence facts. Consequently the queue keeps
hard geography `unknown` for selected opportunities rather than hardcoding a
state. `jobpipe applicant import` previews skip packaged example fields and
preserve only verified eligibility facts; activation alone does not verify
residence or create identity/skills facts.

Operator procedure (in the intended workspace only, after stopping writers and
backing up; never performed on the operational profile by this acceptance):

```fish
jobpipe init
jobpipe applicant import --accept          # interactive; activates canonical SQLite profile
jobpipe applicant show --section residence
jobpipe applicant edit residence.country --value '"US"'
jobpipe applicant edit residence.state --value '"West Virginia"'   # actual attested state, e.g. WV / West Virginia
jobpipe applicant edit contact.email --value '"actual@example.invalid"'
jobpipe applicant edit identity.name --value '"Actual Name"'
jobpipe applicant show --section residence --section work_authorization
jobpipe applicant history residence.state
jobpipe applicant review --confirm REVISION_ID   # for imported unverified facts if appropriate
```

Only facts the applicant actually attests should be entered; edits display the
exact value and require explicit local confirmation, record `applicant_attestation`
with local evidence, preserve revision history, and never come from MCP or an
import preview. In a separate disposable copy (`/tmp/opencode/applicant-residence-demo`),
accepting import (revision 1) and attesting `residence.country = "US"` (2),
`residence.state = "West Virginia"` (3), and `contact.email` (4) switched
storage to `canonical` and made Pandalogic hard-eligible with eligible US
geography. Conversely Uvik entries became hard-ineligible because their
producer structured geography lists permitted countries excluding the US,
conflicting with a categorical live-page `worldwide` label; this demonstrates
why applicant attestation plus human review of producer geography is required
and why no conclusion was invented in the acceptance workspace.

### Unresolved evidence after operation

- **Availability:** all 20 pages accessible but no explicit current-open/closed
  or deadline language; employer/ATS confirmation or human check remains.
- **Eligibility:** all 20 hard eligibility `unknown` in the disposable profile
  (no verified residence; work authorization explicit on 3, security clearance
  on 1). Geographic/remote labels are review evidence, not proof.
- **Destination:** 14 `observed_unverified`, 5 `requires_destination_review`,
  1 `email_only_manual`; no human-reviewed route; zero verified destinations.
- **Duplicates:** 4 fully checked pairs plus unselected peers remain
  `potential_duplicate`; no automatic merge.
- **Resume/profile:** identity, contact, residence/commute, and some
  qualification facts remain missing; packages stay blocked drafts.

## Operational commands

```fish
# One-time local additive migration (after backing up the workspace)
jobpipe init

# Validate/import producer artifacts in order into a workspace
jobpipe external-acquisition import /path/to/acquisition-slice --json
jobpipe structured-employment import /path/to/structured-slice --json
jobpipe structured-employment integrate --json
jobpipe intelligence import /path/to/intelligence-slice --json

# Daily operator review
jobpipe opportunities list --exclude-irrelevant --min-fit 40
jobpipe opportunities inspect CRAWL_ID RECORD_ID --json
jobpipe opportunities verify-batch --dry-run --limit 10 --json
jobpipe opportunities verify-batch --authorize-network --limit 10 --json

# Reviewed preparation and package review
jobpipe opportunities prepare CRAWL_ID RECORD_ID --json
jobpipe opportunities prepare-batch --target CRAWL_ID:RECORD_ID --request-id batch-001 --json
jobpipe opportunities packages --json
```

## Limitations

- The authorized live check of 20 opportunities found 20 accessible pages with
  no explicit current-open/closed/deadline evidence; the bounded verifier remains
  deliberately conservative and site-dependent.
- The disposable acceptance profile has no verified residence state/country, so
  hard geography remains unknown; this is intentional rather than inferred.
- Duplicate evidence is a deterministic review hint, not probabilistic entity
  resolution; employer labels/subsidiaries/staffing agencies remain separate
  canonical identities until reviewed.
- Producer JSON-LD/HTML coverage remains mixed; JavaScript-only postings,
  unsupported layouts, and contradictory page boilerplate stay unresolved.
- Package drafting remains deterministic local material generation; no resume
  upload, form filling, approval, or submission occurs.
