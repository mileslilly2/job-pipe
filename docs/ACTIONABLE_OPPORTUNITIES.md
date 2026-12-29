# Actionable opportunity projection

`jobpipe opportunities list` (and `jobpipe intelligence opportunities`) is a
read-only review projection over imported structured employment records and each
record's latest intelligence observation. It never creates canonical jobs,
application tracker rows, packages, or workflow runs implicitly. `total` and
`counts` summarize the filtered population.

## Independent dimensions

Seven dimensions remain separate; there is no merged overall score:

| Dimension | Independent states |
| --- | --- |
| Occupational relevance | `relevant`, `related`, `irrelevant`, `unknown` from title/description evidence against configured target occupations; legal/sales/marketing/finance/HR/facilities/clinical/manual titles are irrelevant even with boilerplate API text. |
| Hard applicant eligibility | `eligible`, `ineligible`, `unknown`, `conflicting` from explicit geography/work-authorization/license/clearance/on-site/student/dealbreaker restrictions versus verified applicant facts only. Missing facts stay unknown; preferences and years/education/language gaps are competitive, not hard exclusions; worldwide remote is not conclusive. |
| Competitive fit | Canonical `score_job_fit_v1` score, band, notes, and explanatory factors (seniority, experience, languages/technologies, domain, education, projects, preferred qualifications). Preferred qualifications never reject; score is computed once and not double-counted. |
| Posting availability | `confirmed_current`, `accessible_unverified`, `expired`, `closed_or_removed`, `inaccessible`, `conflicting_evidence`, `unknown`. HTTP 200, future deadlines, and producer accessibility are not confirmed current. |
| Application destination readiness | `human_reviewed_route`, `observed_unverified`, `email_only_manual`, `requires_destination_review`, `invalid_or_unknown`. Posting review URLs, general careers pages, and emails never become verified application routes. |
| Evidence completeness | `complete`, `partial`, `missing` with present/missing evidence lists; missing core fields cannot become promising. |
| Duplicate status | `no_candidate_recorded`, `potential_duplicate`, `identity_conflict` with matched-field/provenance evidence; no automatic merge on similarity. |

## Classification rules and precedence

1. Invalid/non-individual record → `insufficient_evidence`.
2. Past explicit deadline/expiration or fresh expired evidence → `explicitly_expired`.
3. Explicit closure → `explicitly_closed`.
4. Conflicting temporal/verification evidence → `insufficient_evidence`.
5. Hard eligibility conflict → `explicitly_ineligible`.
6. Irrelevant occupation → `occupationally_irrelevant`.
7. Unknown occupational relevance → `insufficient_evidence` (never promising).
8. Fresh explicit open with unresolved hard eligibility/geography →
   `requires_eligibility_review`; established eligibility without a human-reviewed
   route → `requires_destination_review`; all present →
   `verified_actionable_opportunity`.
9. Otherwise relevant/related unresolved posting →
   `promising_requires_verification`.
10. Separate unresolved duplicate candidate → `potential_duplicate` for review
    (except terminal states).

Legacy fields are preserved for compatibility (`classification`,
`availability_observation`, `availability_verified`, `verification_status`,
`application_destination_status`, `applicant_eligibility_status`, `fit`,
`geographic_eligibility`, `reasons`, etc.). New fields include `fit_score`,
`occupational_relevance`, `hard_eligibility_status`,
`applicant_eligibility`, `competitive_fit`, `availability_status`,
`application_destination_readiness`, `evidence_completeness`,
`duplicate_status`, `dimensions`, `recommended_next_action`/`next_action`,
`provenance`, `opportunity_id`, and `source_urls`.

On an authentic v0.5.1 import, irrelevant legal/sales/marketing/manual roles
are `occupationally_irrelevant` rather than promising; the review queue remains
honest that no opportunity is actionable without current evidence, established
hard eligibility, and a reviewed route.
