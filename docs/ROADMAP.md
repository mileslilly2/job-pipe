# Coordinated acquisition roadmap

| Component | Release | Status / scope |
| --- | --- | --- |
| Neon Crawler | 0.1.0 | Implemented producer of bounded, provenance-preserving export-v1 bundles. |
| Job-Pipe | 0.6.1 | Implemented strict v1 validation, idempotent document staging, independent cursors, CLI/MCP inspection and local-write import. |
| Neon Crawler | 0.2.0 | Focused discovery profiles and prioritization experiments using its scheduler interface; keep export v1 stable unless a separately versioned contract is required. |
| Job-Pipe | 0.6.2 | Implemented structured employment staging and discovery observations; current availability and practical yield remain unverified. |
| Neon Crawler | 0.3.0 | Implemented structured employment and funding extraction and versioned exports. |
| Job-Pipe | 0.6.3 | Proposed advanced cross-channel employer identity resolution and semantic deduplication. |

The established producer-recipient edge includes acquisition export v1 to
Job-Pipe staging. Structured export integration has passed the offline campaign replay and regression suite. Job-Pipe does not require an installed or running
producer. Neon Crawler remains unchanged by this release. Follow-on producer
work should retain v1 compatibility for additive package releases; incompatible
schema changes require an explicit recipient version and a producer fixture.

Deferred from Job-Pipe 0.6.1: classification, extraction, opportunity validation,
focused crawling, more ATS adapters, ranking changes, and browser rendering.

Neon Crawler 0.4.0 should improve application destination extraction with explicit evidence, posting-page mismatch detection, geographic restrictions and current availability signals, while retaining v1 compatibility or documenting a new contract.
