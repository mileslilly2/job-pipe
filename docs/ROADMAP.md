# Coordinated acquisition roadmap

| Component | Release | Status / scope |
| --- | --- | --- |
| Neon Crawler | 0.1.0 | Implemented producer of bounded, provenance-preserving export-v1 bundles. |
| Job-Pipe | 0.6.1 | Implemented strict v1 validation, idempotent document staging, independent cursors, CLI/MCP inspection and local-write import. |
| Neon Crawler | 0.2.0 | Focused discovery profiles and prioritization experiments using its scheduler interface; keep export v1 stable unless a separately versioned contract is required. |
| Job-Pipe | 0.6.2 | Proposed ingestion of heterogeneous evidence from approved source families; keep acquired documents separate from candidate interpretation. |
| Neon Crawler | 0.3.0 | Proposed extensible document extraction interfaces outside the acquisition core. |
| Job-Pipe | 0.6.3 | Proposed normalization of employment observations across channels and extraction into a separate candidate stage. |

The implemented producer-recipient edge is Neon Crawler 0.1.0 export v1 to
Job-Pipe 0.6.1 staging. Job-Pipe does not require an installed or running
producer. Neon Crawler remains unchanged by this release. Follow-on producer
work should retain v1 compatibility for additive package releases; incompatible
schema changes require an explicit recipient version and a producer fixture.

Deferred from Job-Pipe 0.6.1: classification, extraction, opportunity validation,
focused crawling, more ATS adapters, ranking changes, and browser rendering.
