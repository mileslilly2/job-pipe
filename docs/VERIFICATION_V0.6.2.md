# Job-Pipe 0.6.2 verification

## Pre-change baseline

An isolated archive of the clean starting commit and a copied virtual
environment were used to keep subprocess imports on pre-change source. The
full run completed with **546 passed and 1 failed** in 1,079.10 seconds. The
one failure was `test_gold_review_sample_is_deterministically_parsed`: the Git
archive did not contain the ignored `diagnostics/false_negative_review.md`
input. It is not evidence of a source regression. An earlier run that
continued against the changing checkout was not a valid baseline.

## Authentic campaign exercise

The retained Neon Crawler 0.3.0 public campaign produced three acquisition and
seven structured export slices. A disposable initialized workspace imported all
slices through the CLI. Thirty-five structured records were staged: 33 valid
employment and two funding. All 33 employment observations entered public
discovery, with no unresolved dependencies; funding remained outside the
employment index. A repeated structured slice returned its original receipt.
A subsequent integration replay left 33 employment observations unchanged.
No canonical jobs or application rows were created in the empty acceptance
workspace. The separate producer manual report identified 31 confirmed
individual postings and two content mismatches; the report's review outcomes
were recorded separately in a second disposable workspace, and do not verify
current availability.

The structured producer field `application_url` is null for all 33 records.
Three selected descriptions contain an explicit, labelled application URL,
and a fourth explicitly directs applicants to an email address. These are
observed and unverified, not verified destinations. The remaining 29 have no
destination recognized by these bounded rules; additional source evidence may
contain instructions those rules do not recognize. All 33 producer availability
fields were unknown. A deadline written in the UNICEF posting description was
12 November 2026 and had passed by the 24 December campaign date; the extracted
expiration field was null. This is a reason to improve producer date extraction,
not permission to infer dates for other records.

An offline comparison of normalized source URLs against the existing workspace's
job source/application URLs, observation source URLs, and posting identity keys
found zero exact matches. This does not rule out cross-channel duplicates with
different URLs. Thirty-three observations represent ten source-reported
employer labels; this is not employer identity resolution. All campaign
posting URLs are outside Greenhouse and Lever. The existing workspace database
was read-only; a private temporary copy was migrated and used for assessment.

The structured assessment returned 33 `needs_review` and zero established hard
exclusions. The underlying canonical eligibility service returned three
`eligible`, 25 `needs_review`, and five `ineligible`; its five exclusions
reflect role-level or search-location preferences in this sample, not confirmed
legal or geographic bars. The canonical score distribution was one score 80 or higher, three in 60–79,
four in 40–59, and 25 below 40. These are score bands, not independently
validated suitability categories. At the time of this offline assessment there
was no current verification for any posting and no confirmed actionable new
opportunity. This does not establish that the actual number of currently
available opportunities is zero.

## Performance

A fresh disposable workspace used the authentic public slices; timings include
CLI startup and concurrent baseline test load. Acquisition import across three
slices took 59.327 seconds. The seven structured imports took 34.055 seconds.
The SQLite file was 66,015,232 bytes after acquisition and 70,230,016 bytes
after structured staging, a 4,214,784-byte increase. It reached 71,028,736
bytes after indexing, an additional 798,720 bytes. Indexing took 2.361 seconds;
a `discovery search python` CLI call took 2.186 seconds; repeating the first
structured slice took 3.571 seconds. Peak child process RSS across this run
was 60,692 KiB. The review URL and destination-status refinements were added after this run. A comparison against the read-only original found all 16 job
rows, 16 application rows, 56 applicant facts, and 4,959 prior observations
unchanged in the migrated and imported copy. These are single runs, not scale or query latency guarantees.
No representative synthetic scale bundle was measured.

## Regression and remaining limits

The final `.venv/bin/python3 -m pytest -q` run outside the sandbox passed
**578 tests**, with one existing pytest deprecation warning, in 772.04 seconds.
The sandbox did not reliably carry stdio MCP traffic; the affected tests passed
outside it. Focused checks covered structured imports, conflicts, provenance,
replay, migration, cross-channel identity, review URLs, remote uncertainty,
classification, assessment and MCP capability gates. The producer schemas
match their checked-in copies, compilation and `git diff --check` passed, and
module doctest discovery found no examples.

The remote-only filter deliberately excludes inferred or ambiguous remote
flags, even when description text warrants human review. The canonical scorer
may treat an unknown remote flag as false. Non-Greenhouse/Lever postings have
no supported authoritative verification or direct promotion path here; current
availability, practical suitability and application preparation remain review
or later-integration work. No independent source verified that any campaign
posting is currently open. The bounded destination recognizer is not an
exhaustive search of the source documents. Synthetic scale performance was not
measured.
