# Cross-channel identity resolution

Structured employment integration continues to use producer record IDs as
staging identities. Discovery identity uses the existing shared index rules:
exact Greenhouse/Lever provider IDs and normalized posting URLs can reuse a
discovery. Shared board-wide application endpoints are not treated as posting
identity. A URL conflict is retained rather than silently merging records.

The index records potential duplicate pairs when normalized employer labels and
titles are similar, and v0.6.4 additionally records review evidence using:
normalized employer labels (legal-suffix stripping), normalized titles
(punctuation/work-arrangement noise removal), location compatibility,
canonical posting URLs, provider/requisition identifiers, and producer record
provenance. These are review hints only; they never merge records. Every
pair exposes matched fields, title similarity, location relation, and shared
source/record IDs. Employer names remain separate canonical identities across
subsidiaries and staffing agencies until a human explicitly resolves them.

Inspect observations and pair evidence with:

```fish
jobpipe discovery search --query "python engineer" --json
jobpipe discovery evidence DISCOVERY_ID --json
```

Existing discovery IDs, canonical jobs, application history, notes, and
follow-ups remain governed by the established merge rules. v0.6.4 adds
structured duplicate evidence and provenance in opportunity review while
retaining conservative no-auto-merge behavior; explicit identity decision
history remains a future enhancement.
