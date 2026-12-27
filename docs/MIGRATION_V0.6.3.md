# Job-Pipe v0.6.3 migration

The v0.6.3 schema is additive. It creates independent intelligence imports and
cursors, append-only observation rows, destination reviews, and independent
verification attempts. It does not rewrite existing structured or acquisition
rows, canonical job IDs, application history, or workflow records.

Before using an existing workspace, stop writers and make a private backup of
the complete workspace. Then run locally:

```fish
jobpipe init
```

`jobpipe init` owns the migration and may run the project's existing additive
initialization/backfill behavior. MCP startup and tool discovery do not create
or migrate databases. If initialization fails, retain the backup and inspect
the reported schema error before retrying.

Import in producer dependency order:

1. Validate and import each acquisition slice in its own cursor order.
2. Validate and import structured attempt and record slices in their respective
   cursor order, then run `jobpipe structured-employment integrate`.
3. Validate and import intelligence sidecar slices in the independent
   observation cursor order.
4. Inspect receipts, all three cursor families, unresolved structured
   references, and opportunity review output.

An intelligence cursor is never advanced when a referenced structured record
or acquisition attempt is missing or differs in immutable provenance. Import
the missing dependency slice first and retry the same sidecar. An identical
sidecar replay returns its receipt. A conflicting payload with an existing
producer identity requires operator review and does not advance the cursor.

MCP uses `.jobpipe/intelligence/inbox/<bundle-name>` and requires
`--enable-local-writes` for sidecar import. The fixed inbox avoids arbitrary
tool-supplied paths. `--enable-discovery-verification` is separately required
for live checks.
