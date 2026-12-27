# Actionable opportunity projection

`jobpipe intelligence opportunities` is a review projection over imported
structured employment records and each record's latest intelligence
observation. It never creates canonical jobs, application tracker rows,
packages, or workflow runs. Classification counts and source-host yield are
for the returned page; `total` is the full employment-record count.

Classification conditions are deterministic:

| Classification | Required evidence |
| --- | --- |
| `verified_actionable_opportunity` | Current open evidence from an independent check (fresh under one day) or a non-stale authoritative ATS attempt, an existing applicant assessment of `eligible`, explicit WV-compatible geographic evidence, no unassessed work-authorization requirement, and a human-reviewed supported URL route on the current observation. Fit score remains a separate factor. |
| `promising_requires_verification` | Employment record with no fresh independent confirmed-open result, while no stronger expired, closed, or explicit geographic exclusion applies. |
| `requires_eligibility_review` | Availability is verified open but applicant eligibility is not established as `eligible`, or geography does not explicitly establish West Virginia coverage. A country-wide US claim alone is uncertain. |
| `requires_destination_review` | Availability and geographic evidence are sufficient to proceed, but no current candidate has a human-reviewed supported route. Posting review URLs and general careers pages do not qualify. |
| `explicitly_expired` | Producer explicitly marks expired, or a normalized deadline/expiration date is earlier than the query's UTC date. A future deadline is not open evidence. |
| `explicitly_closed` | Producer has a closure announcement or closed status. |
| `explicitly_ineligible` | Producer geography explicitly excludes West Virginia. Unknown restrictions do not become exclusions. |
| `potential_duplicate` | A separate existing discovery identity review has flagged a possible duplicate. No record is merged on similarity alone. |
| `insufficient_evidence` | The normalized employment record lacks an intelligence observation or required evidence for a more specific review state. |

The current queue implements these distinctions where evidence is present and
includes duplicate links already recorded by the shared discovery index. It
does not merge or resolve those pairs. Canonical fit and applicant eligibility
come from the existing assessment service when a record is integrated. Fit,
extraction quality, source trust, availability, geography, destination state,
and novelty are separate fields. No score band alone makes an opportunity actionable.

For a US-based applicant residing in West Virginia, a `worldwide_remote`
classification is positive only when the producer also supplies supporting
geographic evidence; an explicit West Virginia permitted-location statement
is positive evidence. `United States` without state coverage is uncertain.
Work authorization and applicant facts remain governed by the existing
verified profile; no status is inferred from a posting or fabricated.
When the sidecar records a work-authorization requirement, the queue marks it
for comparison against verified profile facts before any actionable state.

The queue returns every destination alternative with its producer evidence,
syntax result, reachability state (`not_checked_by_recipient` until a human
review), and any exact-candidate human review. A human route review can record
authentication required, invalid, or unavailable outcomes. Posting review URLs remain
separate from application routes. Recruitment email addresses are preserved
and can be reviewed, but cannot populate `application_url`; an email-only route
stays in manual preparation review because Job-Pipe does not send mail.

An existing discovery identity that contains a public observation from another
source is reported as `confirmed_exact_identity`, because the shared index
already matched an exact stable provider ID or posting URL. Similarity links
remain `potential_duplicate` evidence and never trigger a merge.

The queue also labels the existing canonical fit score as strong potential
(80–100), reasonable potential (60–79), stretch (40–59), or low fit (0–39).
These display bands do not alter scorer weights or establish applicant
eligibility; `applicant_eligibility_status` remains separate.
