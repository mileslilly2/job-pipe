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
| Job-Pipe | 0.6.4 | Proposed broader authoritative independent-source verification and reviewed application preparation. |

The producer and recipient remain separate local systems. Job-Pipe consumes
versioned exports offline and does not require Neon Crawler at runtime. The
acquisition, structured, and intelligence streams have independent cursors and
receipts. Intelligence import requires both of its staged producer dependencies
to resolve exactly.

v0.6.3 does not add a crawler, scoring model, embedding service, or remote
backend. Exact posting identities continue to reuse existing discovery entries;
potential duplicates remain review evidence. A verified actionable opportunity
requires fresh explicit open evidence, explicit West Virginia-compatible
geography, and a human-reviewed supported application destination. The v0.4
campaign does not meet that bar.

Neon Crawler v0.5.0 should use v0.6.3 yield findings to improve geographic
precision for US remote roles, deadline capture, and application-route quality.
It should preserve append-only observation identities and provide public
producer fixtures for each contract change. Job-Pipe v0.6.4 can then broaden
provider-independent authoritative checks and let a human-reviewed independent
discovery enter the existing preparation path without changing submission
approval boundaries.
