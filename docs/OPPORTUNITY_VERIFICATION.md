# Independent opportunity verification

Job-Pipe's existing authoritative Greenhouse and Lever verification remains
unchanged. The imported employment posting adapter performs bounded, read-only
GET checks with explicit safety and authorization boundaries.

## Single check

`jobpipe opportunities verify CRAWL_ID RECORD_ID` (also
`jobpipe intelligence verify`) performs:

- a bounded same-origin robots.txt policy check (64 KiB ceiling) before the
  posting request; disallow/forbidden/unavailable fails closed as blocked and
  the posting URL is not requested;
- at most one GET after robots with configurable timeout (default 8 s; max 30
  s), at most three same-origin redirects, and a configurable response ceiling
  (default 1 MiB; max 4 MiB);
- DNS results must all be globally routable; the socket is pinned to a
  validated IP while preserving source hostname for Host/TLS certificate
  validation;
- no retries, cookies, credentials, form posts, account creation, email, or
  submission; repeated posting requests to one origin are paced by at least
  one second.

The response is inspected transiently and reduced to bounded categorical
evidence. It never stores response bodies (including `Cache-Control: no-store`).
Explicit employer/status language distinguishes `confirmed_open`,
`confirmed_closed`, `expired`, and `conflicting_evidence`; generic navigation
text ("Apply now", "Learn more & apply", "Open positions") is not open evidence.
HTTP 404/410 is `removed_or_unavailable`, never proof of a filled position.
Access restrictions (401/403/429), DNS/TLS/timeout/cross-origin redirect/size
limits, robots blocks are `verification_blocked` (projected as `inaccessible`).
Accessible pages without explicit status, and pages with only a future deadline,
remain `accessible_unknown` / projected `accessible_unverified`. A past explicit
deadline or explicit expiry language classifies `expired`.

Evidence also extracts bounded page signals for investigation: deadlines,
geographic restrictions, remote-arrangement labels, work-authorization labels,
application form/link/email/ATS-referral presence, whether an observed
destination appears on the page, and employer/title match flags. These signals
do not certify eligibility, current openness, or a valid route by themselves.

## Bounded batch

`jobpipe opportunities verify-batch` / `jobpipe intelligence verify-batch` /
MCP `verify_independent_opportunities` support:

- selection of ranked promising opportunities or explicit
  `CRAWL_ID:RECORD_ID`/targets;
- `limit` (1–100), `max_requests` (1–100), `concurrency` (1–8), `runtime_seconds`
  (1–300), `max_transfer_bytes` (1 KiB–50 MiB), `max_response_bytes` (1 KiB–4
  MiB), `timeout_seconds` (1–30), pagination, `include_related`,
  `refresh_fresh`, and `request_id`;
- `dry_run` preview with no network or state change;
- live requests require explicit authorization
  (`authorize_public_checks=true`/CLI `--authorize-network`) in addition to
  MCP `--enable-discovery-verification`; missing authorization fails closed;
- same-origin pacing, aggregate transfer/runtime ceilings, per-target outcomes
  (`verification_skipped` with reason when limits hit), and SQLite `BEGIN
  IMMEDIATE` writes with busy-timeout retry for concurrent workers;
- idempotency receipts: identical `request_id` + arguments return
  `idempotent_replay: true` without new attempts; conflicting reuse fails.

Attempts are append-only with request/verification times, mechanism, source URL,
status, evidence, reason, HTTP status, bytes read, and one-day freshness. Fresh
independent attempts, including `accessible_unknown` and blocked outcomes, are
surfaced in the opportunity projection with `verification_fresh: true`; they do
not set `availability_verified` or confirm current openness. Verification never
certifies an application destination, applicant eligibility, or submission
ability. Destination reviews remain explicit human CLI actions
and email routes never populate `application_url`.

## Commands

```fish
jobpipe opportunities verify CRAWL_ID RECORD_ID --json
jobpipe opportunities verify-batch --dry-run --limit 10 --json
jobpipe opportunities verify-batch --authorize-network --limit 10 --max-requests 10 --concurrency 2 --runtime-seconds 60 --max-transfer-bytes 5242880 --json
jobpipe opportunities inspect CRAWL_ID RECORD_ID --json
```

MCP `verify_independent_opportunity` retains single-check behavior requiring
`--enable-discovery-verification`; `verify_independent_opportunities` requires
that capability plus request authorization for live calls. Routine tests use
deterministic fixtures, not live sites.

Limitations: conservative explicit-language detection cannot prove a hiring
process; some sites block automation or render JavaScript-only pages. The
adapter never bypasses access controls and does not guarantee every site can be
checked.
