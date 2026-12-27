# Cross-channel identity resolution

Structured employment integration continues to use producer record IDs as
staging identities. Discovery identity uses the existing shared index rules:
exact Greenhouse/Lever provider IDs and normalized posting URLs can reuse a
discovery. Shared board-wide application endpoints are not treated as posting
identity. A URL conflict is retained rather than silently merging records.

The existing index separately records potential duplicate pairs when normalized
employer labels match and title similarity is at least 0.85. This is a review
hint only; it does not merge records. Descriptions, dates, location, and
application destination candidates remain evidence and do not yet participate
in an automatic probabilistic identity decision. Employer names are not
canonicalized across subsidiaries or staffing agencies.

Inspect observations and pair evidence with:

```fish
jobpipe discovery search --query "python engineer" --json
jobpipe discovery evidence DISCOVERY_ID --json
```

Existing discovery IDs, canonical jobs, application history, notes, and
follow-ups remain governed by the established merge rules. v0.6.4 is expected
to add explicit identity decision history and more structured evidence review;
v0.6.3 intentionally retains the conservative rules above.
