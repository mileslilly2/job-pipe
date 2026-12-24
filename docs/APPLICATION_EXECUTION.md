# Supervised application execution

Application execution is an opt-in local workflow layered on Job-Pipe's existing canonical job, verification, applicant profile, readiness, package, and tracker services. It supports an HTTPS Greenhouse-hosted job form at `boards.greenhouse.io` or `job-boards.greenhouse.io`, with exactly one `form#application_form` or `form#application-form`. Other hosts, ambiguous forms, and unsupported controls stop for manual completion. The newer form may use comboboxes whose available choices are inspected before explicit answers are accepted. Its public Greenhouse scripts and English localization assets are fetched through a restricted static-resource allowlist.

Install the browser extra and Chromium before using the browser commands:

```fish
pip install -e ".[browser]"
playwright install chromium
```

Execution requires a promoted canonical Greenhouse job, a fresh authoritative active verification, an existing application package, and current eligibility/readiness. A session can be created when eligibility or required applicant facts remain unresolved so the form can be inspected; filling stays blocked until existing applicant review resolves those gaps. Job-Pipe never treats missing employer restrictions as evidence of eligibility.

The browser runs visibly. Its persistent Chromium profile lives under `.jobpipe/application-browser/<session-id>` with private directory permissions. It may contain local browser authentication state; it is not copied to the SQLite execution records or diagnostic logs. The profile can recover cookies across restarts, while the form is safely reopened and known answers are re-applied for each operation. CAPTCHA, authentication, unsupported fields, ambiguous answers, and validation errors pause the session for human action. CAPTCHA and anti-bot controls are never bypassed.

The adapter maps a small set of exact standard labels (name, email, phone, location, and contact URLs) from accepted verified applicant facts. A verified name with exactly two components can supply separate first- and last-name fields; ambiguous names require direct input. For the observed GitLab residence questions, a verified US or Canadian residence maps only to a unique matching inspected choice. Work authorization, sponsorship, legal attestations, demographic disclosures, consent, checkboxes, and radio choices always require an explicit answer in the trusted local CLI. MCP clients can inspect blockers but cannot supply applicant answers or approval. Session answers retain explicit human provenance. Unknown required questions block review until answered. A read-only profile permission is required to return applicant values through MCP.

Application package outputs currently include Markdown. Uploads accept only application-associated `resume.pdf`, `resume.doc`, `resume.docx`, `cover-letter.pdf`, `cover-letter.doc`, or `cover-letter.docx` files placed in that job's package directory. Each file is checked for a supported extension, document signature, symlink/path safety, and SHA-256 fingerprint. For the observed Greenhouse upload variant, one matching signed multipart request to Greenhouse's specific S3 endpoint is permitted only during attachment; a successful response and visible filename are required before review. Chromium may omit file bytes from intercepted multipart metadata, so that metadata is not an independent byte-hash check. The executor does not convert documents or create new applicant claims. If a required upload is unavailable or unconfirmed, execution pauses for intervention.

The discovery shortlist exposes `application_method` independently of fit,
eligibility and availability. A `manual` result can be suitable for human
application. `supervised_greenhouse` is a potential adapter route whose
verification, canonical promotion, readiness and local approval are checked
by the execution workflow.

## CLI workflow

```fish
jobpipe application-execution start <job-id> --json
jobpipe application-execution inspect <session-id>
jobpipe application-execution answer <session-id> --field <field-id>
jobpipe application-execution fill <session-id> --json
jobpipe application-execution status <session-id> --json
jobpipe application-execution review <session-id>
jobpipe application-execution approve <session-id>
jobpipe application-execution submit <session-id> --json
jobpipe application-execution confirmation <session-id> --json
jobpipe application-execution resume <session-id> --json
jobpipe application-execution cancel <session-id> --json
```

`review` opens the visible prepared form and waits while the user inspects it. `approve` presents the snapshot, opens the form for inspection again, then requires the user to type `SUBMIT <company> <fingerprint-prefix>`. The grant lasts five minutes, applies to one session and exact reviewed fingerprint, and is consumed before the submit click. No preparation, inspection, or fill command submits.

An MCP server must be started with `--enable-application-execution` and `--enable-applicant-profile-read` for application reads and filling. Submission additionally requires `--enable-application-submission`. There is no MCP approval tool; an MCP client cannot manufacture human approval. A submission click without affirmative confirmation is `submission_uncertain`. Reconciliation may record confirmation but never clicks Submit again.

An uncertain attempt can be prepared as a separate linked retry with `prepare_uncertain_retry` in the local Python workflow. The original evidence is preserved. The retry requires a fresh review and an explicit duplicate-risk acknowledgment. `jobpipe.application.retry_approval.serve_retry_approval` serves a one-use loopback Accept/Reject page; the former `jobpipe.retry_approval` import path remains a compatibility facade. Accepting records the acknowledgment, issues the existing fingerprint-bound grant, submits once, and displays the recorded outcome. The service stays available while a decision is pending; an expired link provides a renewal button after rechecking the session. The page rejects cross-origin decisions and does not expose an MCP approval endpoint. Same-user processes can simulate local browser input, so this local interface is a human-operated boundary, not isolation from an agent with the same operating-system privileges.

Run the local synthetic end-to-end acceptance with:

```fish
./.venv/bin/python -m pytest tests/test_application_execution.py -q
```

The acceptance covers the production Playwright adapter with real Chromium inside independent MCP server processes, a local synthetic Greenhouse form served only through exact-request interception, local CLI answers and approval, submission denial without permission, restart recovery, confirmation persistence, and duplicate-submit refusal. Browser fixture mode aborts every request except the exact synthetic Greenhouse URL and is enabled only by the test harness; production CLI and MCP options cannot enable it. No employer request or submission occurs. Any first real submission is a separate supervised exercise chosen and explicitly authorized by the user.
