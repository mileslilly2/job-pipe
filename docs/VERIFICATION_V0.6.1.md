# Job-Pipe 0.6.1 verification record

## Baseline

Before editing, the documented `venv/bin/python3` was absent and system
`python3 -m pytest -q` failed during collection because `markupsafe` was
unavailable. The existing `.venv` was then found. An attempted full baseline
overlapped implementation edits and is not a clean pre-change comparison. The
release result is the final full-suite run below.

## Checks

| Level | Check | Result |
| --- | --- | --- |
| Contract | Supplied Neon Crawler 0.1.0 export-v1 fixture | 5 focused acquisition tests passed, including identity/provenance, idempotency, cursors, rollback, unsupported version, checksum and symlink rejection |
| Integration | Disposable Job-Pipe DB and staging migration | Passed; representative application status and follow-up retained |
| CLI | Job-Pipe public entry point in disposable workspaces | Passed for fixture and public export: validation, import, replay, stats, cursors, documents and provenance |
| Producer | Neon Crawler `verify-export` on public-web artifact | Passed; 3 sources, 8 documents, 200 links, 4 retained content records |
| MCP | Fixed registry, staging reads and gated import | Passed targeted acceptance; import denied by default and succeeds with `--enable-local-writes` |
| Regression | `.venv/bin/python3 -m pytest -q` | **547 passed**, 1 existing `PytestRemovedIn10Warning`; 18:14 |
| Performance | Public export: 8 documents, 200 links, 4 bodies, 41,224 content-stream bytes | 3.00 s wall time, 49,340 KiB peak RSS, SQLite grew 208,896 bytes; staging tables total 208,896 bytes |
| Static/docs | `compileall`, module doctest discovery, schema-copy comparison, `git diff --check` | Passed; no module doctest examples were defined |

No repository documentation review/Stop-hook executable was present under the
repository's scripts or agent configuration directories. Documentation was
reviewed against the implemented schema, CLI, MCP registry and migration code.

All integration databases are under pytest temporary directories or `/tmp`; the
live workspace database is not an input to these checks. No larger synthetic
producer bundle was available for a scale benchmark, so the public-export
measurement does not establish large-bundle throughput.
