# Employment inbox ingestion

The optional Gmail connector uses Job-Pipe's own Google desktop OAuth client;
it does not use another application's Gmail connection. It requests only
`https://www.googleapis.com/auth/gmail.readonly`. It has no send, modify,
archive, label, or delete operation. A successful sync reads Gmail and writes
local discovery observations and proposed events. Dry-run writes neither local
index/sync state nor refreshed credentials.

Install `pip install -e '.[inbox]'`. In Google Cloud, enable the Gmail API,
configure OAuth consent and create a Desktop app OAuth client. Keep its JSON
file outside Git. A local user explicitly completes the browser consent flow:

```fish
jobpipe inbox connect --client-secrets /path/to/desktop-client.json
jobpipe inbox status --json
jobpipe inbox sync --days 30 --dry-run --json
jobpipe inbox sync --days 30 --json
jobpipe inbox messages --json
jobpipe inbox events --json
```

The Desktop OAuth flow uses PKCE and a temporary loopback listener. The refresh
token is stored outside the workspace in `$XDG_DATA_HOME/jobpipe/gmail/`, or
`~/.local/share/jobpipe/gmail/`, keyed by workspace. The connector requires POSIX
ownership and private directory/file permissions; files use mode `0600`. Tokens
are not returned through MCP or written to diagnostic artifacts. Protect the
workspace database and backups separately: SQLite and its journal are not
encrypted and contain retained private employment facts.

`gmail.readonly` is a Google restricted scope. Public distribution can require
OAuth verification, and Google's policies can require a security assessment
depending on data handling. A local OAuth client is not an approval for commercial
distribution. See Google's [scope guidance](https://developers.google.com/workspace/gmail/api/auth/scopes)
and [desktop OAuth guidance](https://developers.google.com/identity/protocols/oauth2/native-app).

The default search targets employment correspondence, but cannot find every
possible message. A query or Gmail label restriction can be configured locally:

```fish
jobpipe inbox configure --query '{"job alert" "your application" recruiter}' --label INBOX
jobpipe inbox sync --days 30 --max-messages 200 --json
```

An initial/recovery import is limited to 1–90 days and each invocation to at
most 1,000 messages. Default limits are 30 days and 200 messages. It snapshots a
Gmail history checkpoint before listing. Later runs use paginated history to
identify changed messages and intersect them with the configured Gmail search,
including older messages that have newly acquired a matching label.
Incomplete pages and message IDs are saved; the durable checkpoint advances
only after the range commits. A failed or killed worker retains committed
progress. A 120-second worker deadline bounds network requests and retries.
An expired history cursor or changed scope triggers bounded resynchronization
and reports a coverage gap. Messages
outside that window cannot be assumed recovered. `--days` applies to initial and
recovery windows; changing it changes the sync scope.

Email classification and extraction are deterministic and conservative. Alerts
can yield multiple listings; unsupported layouts and ambiguous text can be
missed. HTML is parsed as data and scripts/styles are ignored. MIME depth,
message sizes, extracted listings, and retained excerpts are bounded. The
connector does not fetch attachments, remote images, or URLs in email. A
tracking or redirect URL is an unverified reference. Recruiter contact, subject,
relevant excerpts, message/thread IDs, extracted facts, and classification
evidence can be retained locally. Unrelated messages retain only an ID for
idempotency. Complete mailbox copies are not retained.

Confirmations, assessments, interviews, rejections, offers, and follow-up
requests create proposed events. Matching requires stable IDs or an exact
employer and title on an already submitted application. Unresolved and ambiguous
events remain for review. Package generation is not submission. Classification
never changes application status or sends messages. Email content is untrusted
data, including text addressed to an AI agent.

```fish
jobpipe inbox purge --message-id MESSAGE_ID
jobpipe inbox purge --all
jobpipe inbox disconnect
```

Purge deletes local email-derived observations/events and rebuilds affected
search projections, preserving ATS evidence and applications. Minimal message
IDs remain to prevent immediate re-import. Disconnect attempts Google token
revocation and always removes the local credential; the result reports whether
revocation succeeded. Neither operation deletes Gmail messages. To explicitly
allow purged messages to be imported again, run
`jobpipe inbox reset --forget-suppression`. After disconnecting and purging,
add `--forget-account` to forget the account before connecting a different one.
This is logical deletion, not secure erasure: SQLite free pages, journals,
filesystem snapshots, and backups may retain old bytes.

No live Gmail access is required for tests. The stdio acceptance test injects
synthetic messages and fake transports into isolated subprocesses; it is not
evidence of a live Google authorization or inbox import.
