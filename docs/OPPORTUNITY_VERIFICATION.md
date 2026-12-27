# Independent opportunity verification

Job-Pipe's existing authoritative Greenhouse and Lever verification remains
unchanged. v0.6.3 adds a narrowly scoped read-only check for one imported
employment posting URL. It makes one GET request with an 8-second timeout, at
most three redirects, one MiB response read, TLS certificate validation, and
same-origin redirect enforcement. DNS results must all be globally routable;
the socket connects to a validated IP while retaining the source hostname for
the HTTP Host header and TLS certificate check.

The opportunity projection consumes fresh existing ATS verification attempts
and independent checks together. Conflicting fresh open and closed outcomes
remain `conflicting_evidence`; no adapter silently overwrites the other.
An independent check is fresh for one day. An existing ATS attempt is fresh
through its persisted `stale_after` time.
There are no retries, cookies, credentials, form posts, account creation, or
messages. Repeated requests to the same origin are paced by at least one
second.

The checker reads a bounded response transiently and stores only response
status, redirect URLs, byte count, categorical status evidence, and timestamps.
It does not retain the response body, including when `Cache-Control: no-store`
is present. It classifies explicit page language as open or closed only when
the text says applications are currently accepted or explicitly closed.
Success status, application form reachability, and a future deadline remain
`accessible_unknown` without an explicit status statement. HTTP 404/410 is
`removed_or_unavailable`; access limits, DNS errors, cross-origin redirects,
timeouts, size limits, and other uncertain responses are `verification_blocked`.
Failure never implies a filled position.

The result records request time, optional verification time, mechanism, source
URL, status, evidence, reason, HTTP status, bytes read, and a one-day freshness
window. Attempts are append-only. Verification does not certify an application
destination, applicant eligibility, or ability to submit. The posting check
targets the individual review URL; candidate routes are inspected and reviewed
separately. A successful GET of a route is not wired to a human route decision.

```fish
jobpipe intelligence verify CRAWL_ID RECORD_ID
jobpipe intelligence verification-history CRAWL_ID RECORD_ID --limit 20
```

MCP `verify_independent_opportunity` requires
`--enable-discovery-verification`. Routine tests replace network calls with
deterministic fixtures. The bounded live experiment in the verification report
uses the separately authorized campaign budget of at most 100 requests, 25
domains, concurrency 2, 25 MiB, and 15 minutes. This single-record adapter is
sequential, so actual concurrency is one.

Limitations: explicit open/closed language is a conservative text signal, not
an authoritative ATS record. Some sites block automated requests, use scripts,
or omit a textual status. The adapter does not bypass those controls and cannot
prove a human can complete a hiring process.
