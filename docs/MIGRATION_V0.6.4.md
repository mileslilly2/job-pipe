# Job-Pipe v0.6.4 migration

The v0.6.4 schema change is additive: it installs `opportunity_action_receipts`
for idempotent bounded opportunity verification/preparation receipts. It does not
rewrite jobs, applications, applicant facts, discovery observations, workflow
runs, learned weights, or existing intelligence tables.

Back up the complete workspace while writers are stopped, then run locally:

```fish
jobpipe init
```

MCP startup and tool discovery never create or migrate databases; database
tools fail closed until `jobpipe init` installs the new table. Replaying an
existing v0.6.3 workspace migration preserves all prior records and actions.
Request IDs are scoped by operation; identical retries return the stored receipt
and different arguments for the same request ID are rejected.
