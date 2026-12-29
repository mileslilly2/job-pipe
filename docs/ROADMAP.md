# Coordinated acquisition roadmap

| Component | Release | Status / scope |
| --- | --- | --- |
| Neon Crawler | 0.1.0 | Bounded provenance-preserving acquisition export v1. |
| Job-Pipe | 0.6.1 | Independent acquisition staging, immutable records, and stream cursors. |
| Neon Crawler | 0.3.0 | Structured employment and funding extraction with versioned exports. |
| Job-Pipe | 0.6.2 | Structured record staging and discovery indexing; availability and practical yield remained unverified. |
| Neon Crawler | 0.4.0 | Offline append-only document intelligence sidecar, destination alternatives, temporal/geographic evidence, and diagnostics. |
| Job-Pipe | 0.6.3 | Sidecar recipient, deterministic current projections, bounded independent posting checks, destination review, and opportunity review queues. |
| Neon Crawler | 0.5.0 | Proposed improvements to state-level geography evidence, deadline completeness, destination semantics, and recipient acceptance fixtures. |
| Job-Pipe | 0.6.4 | Independent opportunity dimensions, relevance/eligibility separation, bounded robots-aware batch verification, cross-channel duplicate evidence, grounded preparation, and orchestrator idempotency. |
| Agent Orchestrator | future | External consumer of the stable CLI/MCP opportunity operations; no orchestrator implemented here. |

The producer and recipient remain separate local systems. Job-Pipe consumes
versioned exports offline and does not require Neon Crawler at runtime. The
acquisition, structured, and intelligence streams have independent cursors and
receipts. Intelligence import requires both of its staged producer dependencies
to resolve exactly.

v0.6.4 does not add a crawler, scoring model, embedding service, hosted
backend, or remote approval/submission path. It does not alter the canonical
fit formula or learned weights. Exact posting identities continue to reuse
existing discovery entries; cross-channel normalized employer/title/location
and requisition similarities remain review-only duplicate evidence. A verified
actionable opportunity requires fresh explicit current-open evidence, hard
eligibility established from verified applicant facts, compatible explicit
geography, and a human-reviewed supported application destination. The v0.5.1
campaign does not meet that bar; its verified acceptance report is in
[VERIFICATION_V0.6.4.md](VERIFICATION_V0.6.4.md).

Neon Crawler v0.5.1's authentic corpus produced 121 employment-schema records
(116 valid individual), 95 unique discovery identities, and 104 occupationally
relevant records. Follow-up producer work can improve explicit availability
statements, destination quality, and verified geography/authorization evidence;
Job-Pipe v0.6.4 can prepare reviewed opportunities within the existing
submission-approval boundaries.
