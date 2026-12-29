# Changelog

## 0.6.4 — Opportunity Yield

- Independent opportunity dimensions: occupational relevance, hard applicant
  eligibility, canonical competitive fit, posting availability, application
  destination readiness, evidence completeness, and duplicate status (no
  merged numerical score).
- Occupational relevance filters legal/sales/marketing/finance/HR/facilities/
  clinical/manual roles and recognizes related/unconventional technical titles
  from selected title and description evidence.
- Hard eligibility separates explicit geography/work-authorization/license/
  clearance/mandatory-attendance restrictions from competitive experience,
  language, seniority, education, and preferred-qualification factors; missing
  evidence stays unknown and worldwide remote is not conclusive.
- Authentic Neon Crawler v0.5.1 acceptance: 121 employment-schema records,
  116 valid individual/integrated, 95 discovery identities, 104 relevant
  records, 44 promising, 15 irrelevant, 4 hard ineligible, 2 expired, 5
  insufficient, 51 potential duplicate review entries; queue query improved
  from 17.866s to 2.766s.
- Bounded robots-aware verification with same-origin redirect/security limits,
  transient categorical evidence extraction, configurable batch limits,
  explicit live authorization, SQLite concurrency safety, and idempotent
  request receipts.
- Cross-channel duplicate evidence with normalized employer/title/location and
  requisition identifiers; review-only, provenance-preserving, no auto-merge.
- Explicit opportunity preparation/batch preparation using existing
  deterministic five-file bundles with draft/readiness blockers; posting review
  URLs no longer rendered as application destinations.
- Operator CLI (`jobpipe opportunities ...`), extended intelligence CLI,
  filterable JSON output, and five new MCP opportunity tools; additive
  `opportunity_action_receipts` schema migration via `jobpipe init`.
- Authorized operational acceptance (2026-12-27): 20 highest-ranked relevant
  opportunities checked read-only (20 posting GETs, robots allowed for 8
  origins, 3,433,071 bytes, 19.852 s batch runtime); all 20 accessible-unverified,
  0 confirmed-current; 4 duplicate pairs checked without merging; grounded
  draft packages prepared for strongest non-duplicate candidates; residence
  verification procedure documented.
- Documentation: `docs/VERIFICATION_V0.6.4.md`, `docs/MIGRATION_V0.6.4.md`,
  `docs/v0.6.4-implementation-report.md`, updated architecture/agent
  interface/opportunity/verification/identity docs.

## Earlier releases

- 0.6.3 — Intelligence sidecar recipient, append-only observations, bounded
  independent posting checks, destination review, opportunity review queues.
- 0.6.2 — Structured employment/funding staging and discovery integration.
- 0.6.1 — External acquisition recipient staging and stream cursors.
- 0.6.0 — Provider/source discovery expansion and modular monolith refactor.
