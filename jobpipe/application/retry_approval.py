"""One-use loopback approval for an already prepared uncertain-submission retry."""
from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import jobpipe.application.execution as execution


def serve_retry_approval(session_id: str, *, token_ttl: float = 300, result_ttl: float = 300) -> None:
    """Serve one short-lived loopback approval for a reviewed uncertain retry.

    The token is single-use, bound to the displayed review fingerprint, and
    cannot approve the original uncertain attempt or submit without the separate
    human confirmation route.
    """
    review = execution.review(session_id)
    if review["state"] != "awaiting_review":
        raise ValueError("A completed retry review is required")
    with execution.closing(execution.db.connect(mode="ro")) as conn:
        if not conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=? AND event_type='uncertain_retry_prepared'", (session_id,)).fetchone():
            raise ValueError("This approval screen is only for a linked uncertain retry")
    token = secrets.token_urlsafe(32)
    expires = time.monotonic() + token_ttl
    fingerprint = review["fingerprint"]
    company = str(review["snapshot"]["company"])
    title = str(review["snapshot"]["position"])
    with execution.closing(execution.db.connect(mode="ro")) as conn:
        retry_detail = conn.execute("SELECT detail_json FROM application_execution_events WHERE session_id=? AND event_type='uncertain_retry_prepared'", (session_id,)).fetchone()
        linked_attempt_count = len(execution._retry_original_ids(json.loads(retry_detail[0]))) if retry_detail else 0
    phase = "review"
    used = False
    result_message = ""
    finished_at: float | None = None

    def ensure_pending() -> None:
        """Reject requests after expiry, completion, or token consumption."""
        current = execution.get_status(session_id)
        if phase == "challenge":
            if current["state"] != "needs_human_intervention" or (current.get("confirmation") or {}).get("kind") != "security_challenge_required":
                raise ValueError("The security challenge is no longer pending")
        elif current["state"] != "awaiting_review" or current["review_fingerprint"] != fingerprint:
            raise ValueError("The application review changed or is no longer awaiting approval")
        with execution.closing(execution.db.connect(mode="ro")) as conn:
            retry = conn.execute("SELECT detail_json FROM application_execution_events WHERE session_id=? AND event_type='uncertain_retry_prepared'", (session_id,)).fetchone()
            original_ids = execution._retry_original_ids(json.loads(retry[0])) if retry else []
            if not original_ids or any(execution._session(conn, original_id)["state"] != "submission_uncertain" for original_id in original_ids):
                raise ValueError("An original submission status changed")
            live_grant = conn.execute("SELECT 1 FROM application_submission_grants WHERE session_id=? AND consumed_at IS NULL", (session_id,)).fetchone()
            if live_grant:
                raise ValueError("An authorization already exists for this review")
            latest_attempt = conn.execute("SELECT MAX(id) FROM application_execution_events WHERE session_id=? AND event_type='submission_started'", (session_id,)).fetchone()[0]
            if phase == "review" and latest_attempt is not None:
                completed = conn.execute("SELECT 1 FROM application_execution_events WHERE session_id=? AND event_type='security_challenge_completed' AND id>?", (session_id, latest_attempt)).fetchone()
                if not completed:
                    raise ValueError("A fresh security challenge must be completed before another authorization")

    ensure_pending()

    class Handler(BaseHTTPRequestHandler):
        """Serve token-bound review pages on the loopback interface only."""

        def log_message(self, *args):
            """Suppress default access logs, which include the secret URL token."""
            pass

        def respond(self, code: int, body: str) -> None:
            """Send a no-store page with a restrictive policy and explicit byte length."""
            content = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "strict-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def valid_host(self) -> bool:
            """Require loopback peer and the exact listener Host header."""
            return (self.client_address[0] == "127.0.0.1" and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}")

        @staticmethod
        def safe_origin(value: str | None) -> str:
            """Reduce an Origin header to a safe scheme/authority for diagnostics."""
            if not value:
                return "<missing>"
            if value == "null":
                return "<opaque-null>"
            match = re.fullmatch(r"(https?)://([A-Za-z0-9.:-]{1,255})/?", value)
            return f"{match.group(1)}://{match.group(2)}" if match else "<non-origin-value>"

        def log_decision_headers(self, reason: str) -> None:
            """Log sanitized origin diagnostics without paths or approval tokens."""
            referer = self.headers.get("Referer")
            referrer_origin = "<missing>"
            if referer:
                from urllib.parse import urlsplit
                p = urlsplit(referer)
                referrer_origin = self.safe_origin(f"{p.scheme}://{p.netloc}") if p.scheme and p.netloc else "<invalid>"
            print(f"Approval request {reason}: Origin={self.safe_origin(self.headers.get('Origin'))}; "
                  f"Host={self.safe_origin('http://' + self.headers['Host']) if self.headers.get('Host') else '<missing>'}; "
                  f"Referer-origin={referrer_origin}", flush=True)

        def expired_page(self) -> str:
            """Render the renewal action without recording an approval decision."""
            return f'''<h1>Approval link expired</h1><p>No new approval was recorded. Renew the link to review the decision.</p>
                <form method="post" action="{self.server.base_url}/{token}"><button name="decision" value="renew">Renew approval link</button></form>'''

        def review_page(self) -> str:
            """Render the exact current review snapshot and explicit human choices."""
            return f"""<!doctype html><html><head><title>Application approval</title></head><body>
                <h1>Retry {html.escape(company)} application</h1><p>{html.escape(title)}</p>
                <p>Any of the {linked_attempt_count} previous submissions may have succeeded. Retrying could create a duplicate application.</p>
                <p>Accept acknowledges this risk for all previous attempts and authorizes one submission of the current reviewed application.</p>
                <form method="post" action="{self.server.base_url}/{token}"><button name="decision" value="accept">Accept</button>
                <button name="decision" value="reject">Reject</button></form></body></html>"""

        def challenge_page(self) -> str:
            """Render the separate security-challenge confirmation step."""
            return f"""<!doctype html><html><head><title>Complete security check</title></head><body>
                <h1>Complete the Greenhouse security check</h1>
                <p>Use the open Greenhouse browser window to complete its CAPTCHA or enter its legitimate verification code.</p>
                <p>Job-Pipe will inspect that same browser page. No application submission will be sent by Continue.</p>
                <form method="post" action="{self.server.base_url}/{token}"><button name="decision" value="continue">Continue after verification</button>
                <button name="decision" value="reject">Reject</button></form></body></html>"""

        def rotate_link(self) -> None:
            """Replace an expired token and bind the renewed link to a fresh review."""
            nonlocal token, expires, used
            token = secrets.token_urlsafe(32)
            expires = time.monotonic() + token_ttl
            used = False

        def do_GET(self) -> None:
            """Serve a token page only after host, token, use, and expiry checks."""
            if not self.valid_host() or not secrets.compare_digest(urlsplit(self.path).path, "/" + token):
                self.respond(404, "Invalid approval link.")
                return
            if used:
                self.respond(200, html.escape(result_message or "This decision has already been recorded."))
                return
            if time.monotonic() >= expires:
                self.respond(200, self.expired_page())
                return
            self.respond(200, self.challenge_page() if phase == "challenge" else self.review_page())

        def do_POST(self) -> None:
            """Validate origin and decision freshness before recording one approval."""
            nonlocal phase, fingerprint, used, token, expires, result_message, finished_at
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if not self.valid_host() or not secrets.compare_digest(urlsplit(self.path).path, "/" + token):
                self.log_decision_headers("rejected_host_or_token")
                self.respond(403, "Invalid approval link or host.")
                return
            self.log_decision_headers("received")
            request_origin = self.headers.get("Origin")
            referer = self.headers.get("Referer")
            referer_parts = urlsplit(referer) if referer else None
            referer_origin = f"{referer_parts.scheme}://{referer_parts.netloc}" if referer_parts and referer_parts.scheme and referer_parts.netloc else None
            origin_matches = request_origin == origin or (request_origin == "null" and referer_origin == origin)
            if not origin_matches:
                self.log_decision_headers("rejected_origin")
                self.respond(403, "Decision rejected: browser origin did not match the local approval page.")
                return
            if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
                self.respond(400, "Decision rejected: unsupported form encoding.")
                return
            if used:
                self.respond(409, "This decision was already recorded. " + html.escape(result_message))
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size < 1 or size > 128:
                    raise ValueError
                body = parse_qs(self.rfile.read(size).decode("ascii"), strict_parsing=True)
                decisions = (["continue"], ["reject"], ["renew"]) if phase == "challenge" else (["accept"], ["reject"], ["renew"])
                if set(body) != {"decision"} or body["decision"] not in decisions:
                    raise ValueError
            except (ValueError, UnicodeError):
                self.respond(400, "Invalid decision.")
                return
            if body["decision"] == ["renew"]:
                if time.monotonic() < expires:
                    self.respond(409, "This approval link is still active.")
                    return
                try:
                    ensure_pending()
                except ValueError:
                    self.respond(409, "The review changed or an authorization exists. Renewal is blocked.")
                    return
                self.rotate_link()
                self.send_response(303)
                self.send_header("Location", self.server.base_url + "/" + token)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "strict-origin")
                self.end_headers()
                return
            if time.monotonic() >= expires:
                self.respond(410, self.expired_page())
                return
            used = True
            if body["decision"] == ["reject"]:
                if phase == "challenge":
                    try:
                        execution.cancel(session_id)
                        execution._adapter().close(session_id)
                    except Exception:
                        pass
                result_message = "Rejected. No submission was authorized."
                finished_at = time.monotonic()
                self.respond(200, result_message)
                return
            if body["decision"] == ["continue"]:
                try:
                    result = execution.resume_security_challenge(session_id)
                except Exception as exc:
                    print(f"Security challenge resume stopped: {type(exc).__name__}: {exc}", flush=True)
                    result_message = "Job-Pipe could not verify completion. The browser remains open; no submission was sent."
                    phase = "challenge"
                    self.rotate_link()
                    self.respond(200, self.challenge_page())
                    return
                if result["state"] == "needs_human_intervention":
                    phase = "challenge"
                    self.rotate_link()
                    self.respond(200, self.challenge_page())
                    return
                if result["state"] == "awaiting_review":
                    phase = "review"
                    current_review = execution.review(session_id)
                    fingerprint = current_review["fingerprint"]
                    self.rotate_link()
                    self.respond(200, self.review_page())
                    return
                finished_at = time.monotonic()
                result_message = "Application recovery stopped. No additional submission was sent."
                self.respond(200, html.escape(result_message))
                return
            try:
                phrase = f"SUBMIT {company.strip()} {fingerprint[:12]}"
                execution.issue_submission_grant(session_id, fingerprint, phrase, duplicate_acknowledged=True)
            except Exception as exc:
                result_message = "Approval could not be recorded. No submission was attempted."
                finished_at = time.monotonic()
                self.respond(409, result_message)
                print(f"Approval stopped: {type(exc).__name__}: {exc}", flush=True)
                return
            try:
                result = execution.submit(session_id)
                print(f"Retry result: {result['state']}", flush=True)
                if result["state"] == "needs_human_intervention" and (result.get("confirmation") or {}).get("kind") == "security_challenge_required":
                    phase = "challenge"
                    self.rotate_link()
                    self.respond(200, self.challenge_page())
                    return
                result_message = {"confirmed_submitted": "Confirmed: the employer's application confirmation was recorded.",
                                  "failed": "Submission failed. Job-Pipe recorded the failure.",
                                  "submission_uncertain": "Submission outcome is uncertain. Do not retry; employer receipt could not be confirmed.",
                                  "awaiting_review": "Submission was not attempted because the reviewed application changed."}.get(result["state"], "Submission status requires inspection in Job-Pipe.")
            except Exception as exc:
                print(f"Retry stopped: {type(exc).__name__}: {exc}", flush=True)
                result_message = "Submission status requires inspection in Job-Pipe. Do not retry automatically."
            finished_at = time.monotonic()
            self.respond(200, html.escape(result_message))

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.base_url = f"http://127.0.0.1:{server.server_port}"
        server.timeout = 1
        print(f"http://127.0.0.1:{server.server_port}/{token}", flush=True)
        while finished_at is None or time.monotonic() - finished_at < result_ttl:
            server.handle_request()
