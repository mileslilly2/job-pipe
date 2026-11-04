# Discovery index

Email extraction quality is available via `jobpipe inbox extraction-audit`.
Local bounded reprocessing may revise unambiguous email observations while
retaining prior facts in revision records and refreshing private/public search
projections. It never turns email evidence into an employer observation; ATS
facts retain precedence. See the inbox guide for refetch and backup requirements.

Job-Pipe keeps discoveries in the workspace SQLite database independently of the
canonical jobs and applications. An ATS ingest indexes both accepted and rejected
postings. Only jobs passing the existing filter enter the canonical pipeline.
Backfill imports existing canonical records as saved-record observations; it does
not claim they were recently fetched. The canonical discovery timestamp is
retained separately from the backfill observation timestamp. Old rejected jobs that were never saved
cannot be recovered.

Each discovery has one or more observations with the source category, actual
source identifier, document ID, timestamps, extracted facts, and filter outcome
where available. Changed observations retain history. Employer/ATS facts take
priority over secondary email facts, while evidence remains inspectable. Source
run yield continues to mean passed divided by fetched; `Indexed` is a separate
count of observations processed in a successful source run.

SQLite FTS5 indexes titles, companies, descriptions and relevant metadata.
Public and inbox-inclusive indexes are separate, including their relevance
statistics, so public searches do not match private words. The normal CLI can
inspect both; an MCP server needs `--enable-inbox-read` to expose email-derived
facts. Search results are relevance-ordered with a stable ID tie-breaker; use
`--sort-by fit` to reuse Job-Pipe's existing scorer. Eligibility can be requested
separately and retains its existing uncertainty semantics. Date filters apply to
the inclusive UTC last-observed date.

```fish
jobpipe discovery search '"python automation"' --json
jobpipe discovery search python --filter-outcome rejected --sort-by fit
jobpipe discovery show 1 --json
jobpipe discovery sources --json
jobpipe discovery check
jobpipe discovery reindex
```

FTS5 accepts quoted phrases and SQLite FTS expressions; invalid expressions
return an error. Reindex rebuilds both search tables from their projections and
checks their integrity. Neither command fetches sites or submits applications.

Provider plus external ID and employer-confirmed posting URLs establish strong
identity. URL comparison removes only standard `utm_source`, `utm_medium`,
`utm_campaign`, `utm_term`, `utm_content`, and `utm_id` parameters and retains
other components and original references. LinkedIn listing IDs can identify
repeated alerts without establishing an employer posting. Similar company/title
records are possible duplicates, not automatic merges. Similarity review records
up to 20 deterministic matches per observation, so it is not an exhaustive
duplicate audit. An ATS observation can
confirm a previously email-only exact URL; conflicts remain unmerged.

Successful ATS observations indicate an employer posting was observed, not a
guarantee it remains open. An observation older than 30 days is stale. Failed
fetches do not close postings. Emails are unverified leads. The evidence tool
shows source records and potential duplicates.

Explicit promotion requires an identified ATS observation, employer, title,
provider ID and application URL. It reuses canonical insertion, preserves any
existing application state, and does not mark a new job applied:

```fish
jobpipe discovery promote 1 --json
```

Email-only leads cannot yet be promoted. A future focused crawler can add
employer observations using the same observation service; it must establish
provenance and identity without replacing this index.
