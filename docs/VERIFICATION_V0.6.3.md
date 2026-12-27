# Job-Pipe v0.6.3 verification

## Scope and evidence boundary

The repository started with a clean tracked worktree. The recorded v0.6.2
reference in `docs/VERIFICATION_V0.6.2.md` is 578 passing tests. The final
v0.6.3 suite result below is from this checkout; the earlier run during
implementation is not used as final evidence. The authentic Neon Crawler
v0.4.0 campaign is retained in the ignored local directory
`.jobpipe/integration-evidence/neon-crawler-v0.4.0/`. The public producer
contracts and original checksum files were preserved. Recipient writes were
performed in a disposable SQLite snapshot of the existing workspace. The live
Job-Pipe database was opened only for a read-only online backup.

## Authentic producer and recipient replay

The campaign identity is `e6159171986047b9846b88645a411f1c`. The replay
validated and imported four acquisition slices and six structured slices in
producer order, integrated employment discoveries, then validated and imported
the final intelligence sidecar. Replaying the first acquisition and structured
slices returned their existing receipts. Replaying the complete sidecar
inserted zero new observations and returned the same import receipt and cursor.

| Measure | Recipient result |
| --- | ---: |
| Structured records | 43 |
| Employment records | 33 |
| Funding records | 10; excluded from employment opportunity queries |
| Intelligence observations | 344 across 43 immutable record identities |
| Employment records integrated | 33 |
| Unresolved/unsupported employment dependencies | 0 unresolved; 10 funding rows unsupported by employment integration |
| Unique normalized posting URLs | 33 |
| URL-level new records against the pre-import workspace snapshot | 33 of 33 |
| Source-reported employer labels | 11 |
| Employment postings outside Greenhouse and Lever | 33 of 33 |
| Records with observed application destination candidates | 5 |
| Explicitly expired opportunities | 3 |
| Confirmed cross-channel identity matches | 0 |
| Potential duplicate classifications | 4 |

The novelty comparison used normalized posting URLs against canonical job
source/apply URLs, public observation URLs, and existing posting identity keys
in the read-only workspace snapshot. It proves URL novelty only. The eleven
employer count is the number of distinct source labels, not resolved legal
employer identities. Four records remained potential duplicates under the
existing deterministic duplicate evidence; none was merged. No cross-channel
record was confirmed equivalent.

| Posting host | Employment records | Current review result |
| --- | ---: | --- |
| `www.python.org` | 10 | 9 promising; 1 explicitly expired |
| `www.roberthalf.com` | 22 | 16 promising; 4 potential duplicates; 2 explicitly expired |
| `www.ycombinator.com` | 1 | 1 promising |

All 33 came from sources outside Greenhouse and Lever. The source-host view is
based on posting URLs; it does not resolve employer identity or certify hiring
activity.

The sidecar retained source document identity, analyzer/version, producer
timestamp, temporal/geographic evidence, candidate destinations, availability,
diagnostics, and supporting provenance. Current projection was deterministic
and historical observations remained available. The 10 funding records stayed
outside the employment queue.

## Opportunity and applicant assessment

The current employment queue contained 33 records: 26 promising but unresolved,
four potential duplicates, and three explicitly expired. It contained zero
verified actionable opportunities. The projection kept fit, eligibility,
availability, route verification, geography, and identity status separate.

The producer reported five records with observed destinations: four external
recruitment portal candidates and one explicit recruitment email. All remained
unverified. The recipient verified zero application
destinations. Every posting review URL remained separate from `application_url`;
33 records required destination review because no human-reviewed route was
present. This count includes records with no observed route.

Seven records were producer-classified `worldwide_remote` and had supporting
text excerpts; 26 remained geographically uncertain. The excerpts can include
nearby page content, so the producer classification is evidence for review, not
certified state coverage. In particular, “US remote” does not prove that every
state is allowed. The applicant assessment returned `needs_review` for all 33
records in this workspace snapshot; zero were established eligible and zero
were classified explicitly ineligible by the final opportunity projection.
Twenty-two records had an explicit producer work-authorization requirement
that still needed comparison with accepted profile facts. Fit remains a
separate ranking signal and did not promote a record into the actionable queue.

The known UNICEF case was retained and classified explicitly expired from the
producer's application deadline, `12 November 2026` (normalized
`2026-11-12`). The posting's original expression and provenance remain
inspectable.

## Bounded live verification

One read-only experiment ran on 25 December 2026 local time. It selected the
available Evaboot and Odette targets named in the request plus Uvik Software,
whose imported evidence gave it a strong potential fit. Canonical's requested
Python Engineer record was not present in this campaign. Two initial sandbox
DNS lookups failed before an HTTP request; the same two checks were then run
through the authorized network path. One mistaken producer identity was
rejected locally before network access and was corrected before the Uvik check.

| Target | HTTP result | Recipient outcome | What it establishes |
| --- | ---: | --- | --- |
| Evaboot — Agentic Python Engineer | 200 | Accessible, availability unknown | No explicit active/closed status text; not proof of an open role |
| Odette Technologies — Data/ML Engineer (Python) | 200 | Accessible, availability unknown | No explicit active/closed status text; not proof of an open role |
| Uvik Software — Python Backend Engineer | 200 | Accessible, availability unknown | No explicit active/closed status text; not proof of an open role |

There were three HTTP requests, one distinct domain, concurrency one, zero
redirects, zero retries, and 123,838 response bytes read. The sum of per-request
elapsed times was 6.099 seconds. No response body was retained. The 404/410,
closed, and explicit-open outcomes were not observed. The failed sandbox lookups
were recorded separately and do not count as HTTP requests or evidence of
closure.

Evaboot had an observed Google Forms recruitment portal, and Odette had an
observed recruitment email address. Neither destination was independently
verified; no email was sent. Uvik's producer candidate was a general careers
page, which is not promoted to an application route. Its description says
USA/LATAM remote, while the producer also extracted a contradictory “No
telecommuting” tag and a worldwide-remote excerpt from nearby page content.
Those conflicts prevent a West Virginia eligibility conclusion. Uvik's
structured description asks for 2–3+ years of commercial Python experience plus backend,
API, database, testing, Docker, and distributed-team skills. The canonical
scorer labeled it a strong potential fit, but its application route and
eligibility still require review. Evaboot's source asks for strong Python,
agentic coding, and architecture; Odette's Data/ML role asks for US citizenship
and ability to obtain a security clearance, East Coast location, and relevant
data/NLP/Python experience. Those requirements were preserved as posting
evidence and not inferred as applicant qualifications. These records remain
promising review items, not actionable opportunities.

## Performance and storage

Measurements include CLI startup and a copied workspace containing the
applicant profile and discovery history. They are single-run observations, not
scale guarantees.

| Operation | Elapsed seconds |
| --- | ---: |
| Acquisition validation and imports, four slices | 65.668 |
| Structured validation and imports, six slices | 45.267 |
| Structured integration and identity pass | 1.921 |
| Intelligence sidecar validation | 3.438 |
| First intelligence import, 344 observations | 6.281 |
| Exact sidecar replay | 3.943 |
| Repeated acquisition slice import | 13.064 |
| Repeated structured slice import | 2.347 |
| Current observation projection query | 2.572 |
| Opportunity query before live checks | 10.800 |
| Opportunity query after live checks | 15.438 |
| Discovery search query | 2.571 |

The final SQLite file measured 277,327,872 bytes. Across the import phases, the
file grew by 4,018,176 bytes from acquisition to structured staging and by
2,555,904 bytes from structured staging to sidecar import. Peak child-process
RSS was 80,884 KiB. Queue timings are not directly comparable to different
machines or datasets; query cost includes assessing the copied profile against
the full candidate page.

## Regression, migration, and limitations

The final `.venv/bin/python3 -m pytest -q` run passed **589 tests** with one
existing AnyIO/pytest deprecation warning in 1,131.61 seconds. Focused MCP and
intelligence checks passed 44 tests; focused state-specific geography and
migration-schema checks also passed. Source compilation, module doctest
discovery, and `git diff --check` passed. No live database migration was run.
The campaign replay used an initialized disposable snapshot and preserved its
16 existing jobs, 16 applications, and 56 applicant facts.

Engineering integration is verified against the producer contract and
authentic campaign. Data completeness remains mixed: explicit destination
candidates were present on only five employment records, and geography and
authorization were often unresolved. Availability verification access worked
for three pages, but those pages did not state whether hiring remained open.
The zero verified-actionable result therefore reflects insufficient current
availability, route verification, and eligibility evidence; it does not prove
that no real jobs were open. Practical employment discovery effectiveness is
not established by this campaign.

Neon Crawler v0.5.0 should improve state-level remote eligibility, explicit
authorization and destination annotations, and fixtures for contradictory
evidence. Job-Pipe v0.6.4 should expand provider-authorized independent status
verification, expose human identity decisions, improve measured queue cost, and
continue reviewed preparation without automating external actions.
