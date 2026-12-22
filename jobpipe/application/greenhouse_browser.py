"""Visible Playwright adapter for the standard Greenhouse hosted application form."""
from __future__ import annotations

import hashlib
import json
import os
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit, parse_qs

from jobpipe.application.browser_contract import GREENHOUSE_HOSTS, HumanIntervention, validate_greenhouse_url
from jobpipe.core.utils import root_dir

FORM_SELECTOR = "form#application_form, form#application-form"

def _location_autocomplete_request(url: str, method: str, resource_type: str, expected: str | None) -> bool:
    """Allow a geocoder request only for the exact visible location query."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    return bool(expected and method == "GET" and resource_type in {"fetch", "xhr"}
        and parts.scheme == "https" and parts.hostname == "api-geocode-earth-proxy.greenhouse.io"
        and parts.port in {None, 443} and not parts.username and not parts.password and not parts.fragment
        and parts.path == "/v1/autocomplete" and len(url) <= 2048
        and set(query) == {"api_key", "lang", "layers", "text"}
        and all(len(v) == 1 for v in query.values())
        and query["lang"] == ["en"] and query["layers"] == ["locality"]
        and query["text"][0].casefold() == expected.casefold())


def _recaptcha_enterprise_request(url: str, method: str, resource_type: str) -> bool:
    """Allow only the observed public Enterprise loader/runtime endpoints."""
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.port not in {None, 443} or parts.fragment or len(url) > 4096):
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    query = parse_qs(parts.query)
    if host == "www.recaptcha.net":
        if parts.path == "/recaptcha/enterprise.js":
            return (method == "GET" and resource_type == "script" and set(query) == {"render"}
                    and len(query["render"]) == 1 and 1 <= len(query["render"][0]) <= 256)
    if host == "www.gstatic.com":
        if method != "GET" or query:
            return False
        if parts.path == "/recaptcha/api2/logo_48.png":
            return resource_type == "image"
        if re.fullmatch(r"/recaptcha/releases/[A-Za-z0-9_-]{8,96}/recaptcha__[a-z]{2}(?:_[A-Z]{2})?\.js", parts.path):
            return resource_type in {"script", "other"}
        return (resource_type in {"script", "stylesheet"}
                and re.fullmatch(r"/recaptcha/releases/[A-Za-z0-9_-]{8,96}/(?:enterprise\.js|styles__(?:ltr|rtl)\.css)", parts.path) is not None)
    if host in {"www.recaptcha.net", "www.google.com"}:
        if host == "www.recaptcha.net" and parts.path == "/recaptcha/enterprise/webworker.js":
            return (method == "GET" and resource_type == "script" and set(query) == {"hl", "v"}
                    and all(len(v) == 1 for v in query.values()) and len(query["hl"][0]) <= 16 and len(query["v"][0]) <= 96)
        if parts.path == "/recaptcha/enterprise/anchor":
            return method == "GET" and resource_type == "document" and "k" in query and len(query["k"]) == 1
        if parts.path == "/recaptcha/enterprise/reload":
            return method == "POST" and resource_type in {"fetch", "xhr"} and "k" in query and len(query["k"]) == 1
        if parts.path == "/recaptcha/enterprise/bframe":
            return method == "GET" and resource_type == "document" and "k" in query and len(query["k"]) == 1
    return False


def _recaptcha_resource_kind(url: str) -> str:
    """Classify a CAPTCHA resource by route shape without retaining query data."""
    path = urlsplit(url).path
    if path == "/recaptcha/enterprise.js":
        return "enterprise_loader"
    if re.fullmatch(r"/recaptcha/releases/[A-Za-z0-9_-]{8,96}/(?:recaptcha__[a-z]{2}(?:_[A-Z]{2})?\.js|enterprise\.js)", path):
        return "runtime_script"
    if re.fullmatch(r"/recaptcha/releases/[A-Za-z0-9_-]{8,96}/styles__(?:ltr|rtl)\.css", path):
        return "runtime_style"
    if path == "/recaptcha/enterprise/webworker.js":
        return "assessment_worker"
    if path in {"/recaptcha/enterprise/anchor", "/recaptcha/enterprise/bframe"}:
        return "challenge_frame"
    if path == "/recaptcha/api2/logo_48.png":
        return "challenge_image"
    if path == "/recaptcha/enterprise/reload":
        return "assessment_request"
    return "other_recaptcha_resource"


def _request_category(request: Any) -> str:
    """Reduce a browser request to a coarse host category for audit evidence."""
    parts = urlsplit(request.url)
    host = (parts.hostname or "").lower().rstrip(".")
    if host == "api-geocode-earth-proxy.greenhouse.io":
        return "geocoding"
    if host in {"www.recaptcha.net", "www.gstatic.com", "www.google.com"} and "/recaptcha/" in parts.path:
        return "recaptcha_enterprise"
    if host in GREENHOUSE_HOSTS:
        return "greenhouse_other"
    return "other_background"


def _safe_route_identifier(url: str) -> str:
    """Return a bounded route template with no query, identifiers, or free text."""
    parts = urlsplit(url)
    known = {"api", "v1", "v2", "job", "jobs", "application", "applications",
             "candidate", "candidates", "board", "boards", "internal_job_board",
             "submit", "submission", "submissions", "apply", "forms", "validate",
             "verification", "auth", "csrf", "result", "success"}
    segments = []
    for segment in parts.path.split("/"):
        if not segment:
            continue
        lowered = segment.casefold()
        if re.fullmatch(r"[0-9]+", segment) or re.fullmatch(r"[0-9a-fA-F-]{32,36}", segment):
            segments.append("{id}")
        elif lowered in known:
            segments.append(lowered)
        else:
            segments.append("{segment}")
    route = "/" + "/".join(segments)
    return route[:160] or "/"


def _content_type_kind(headers: dict[str, str]) -> str:
    """Map arbitrary response headers to a small, non-sensitive media label."""
    value = next((v for k, v in headers.items() if k.casefold() == "content-type"), "")
    media_type = value.split(";", 1)[0].strip().casefold()
    if media_type in {"application/json", "application/problem+json", "application/vnd.api+json"}:
        return "application/json"
    if media_type == "text/html":
        return "text/html"
    if media_type.startswith("text/"):
        return "text/plain"
    return "other" if media_type else "unknown"


def _request_value_presence(request: Any) -> dict[str, bool]:
    """Inspect only security-related key names and non-empty state, never retain values."""
    # Step 1: Collapse header names to three booleans so credential contents never enter evidence.
    headers = getattr(request, "headers", {}) or {}
    names = {str(key).casefold().replace("-", "_"): value for key, value in headers.items()}
    presence = {
        "csrf_present": any(("csrf" in name or "authenticity_token" in name) and bool(value) for name, value in names.items()),
        "fingerprint_present": any("fingerprint" in name and bool(value) for name, value in names.items()),
        "recaptcha_present": any(("recaptcha" in name or "captcha" in name) and bool(value) for name, value in names.items()),
    }
    # Step 2: Prefer Playwright's parsed payload, then parse only a small raw fallback.
    try:
        data = request.post_data_json
    except Exception:
        data = None
    if data is None:
        try:
            raw = request.post_data
            if raw and len(raw) <= 65536:
                data = json.loads(raw)
        except Exception:
            data = None

    # Step 3: Search nested key names because frameworks commonly wrap form fields.
    def visit(value: Any) -> None:
        """Recurse through containers while retaining only security-key presence."""
        if isinstance(value, dict):
            for key, item in value.items():
                normalized = re.sub(r"[^a-z0-9]", "", str(key).casefold())
                nonempty = item is not None and item is not False and item != ""
                if nonempty:
                    if "csrf" in normalized or "authenticitytoken" in normalized:
                        presence["csrf_present"] = True
                    if "fingerprint" in normalized:
                        presence["fingerprint_present"] = True
                    if "recaptcha" in normalized or "captcha" in normalized:
                        presence["recaptcha_present"] = True
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(data)
    return presence


def _response_failure_details(response: Any, status: int) -> dict[str, Any]:
    """Extract only an allowlisted code and coarse reason from an error response."""
    try:
        headers = response.headers or {}
    except Exception:
        headers = {}
    result: dict[str, Any] = {"content_type": _content_type_kind(headers)}
    code = None
    reason_text = ""
    if status >= 400:
        try:
            body = response.text()
        except Exception:
            body = ""
        body = body[:16384] if isinstance(body, str) else ""
        try:
            parsed = json.loads(body)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            for key in ("error_code", "code"):
                value = parsed.get(key)
                if isinstance(value, str):
                    candidate = value.upper()
                    if re.fullmatch(r"(?:ERR(?:OR)?_|PRECONDITION|CSRF|CAPTCHA|RECAPTCHA|FINGERPRINT|TOKEN|SESSION|APPLICATION|VALIDATION|[0-9]{3})[A-Z0-9_.-]{0,60}", candidate):
                        code = candidate
                if code:
                    break
            for key in ("message", "detail", "description", "error_description"):
                value = parsed.get(key)
                if isinstance(value, str):
                    reason_text += " " + value[:2048]
        if not reason_text:
            # Inspect markup as text in memory; no body fragment is retained.
            reason_text = re.sub(r"<[^>]{0,512}>", " ", body)
    normalized = reason_text.casefold()
    if re.search(r"csrf|authenticity|cross.?site request", normalized):
        reason_class = "csrf"
    elif re.search(r"fingerprint", normalized):
        reason_class = "fingerprint"
    elif re.search(r"recaptcha|re.?captcha|captcha|human verification|bot verification", normalized):
        reason_class = "recaptcha"
    elif re.search(r"session.{0,30}(expired|invalid)|expired.{0,30}session", normalized):
        reason_class = "session_expired"
    elif re.search(r"precondition|required.{0,30}(token|verification|challenge)|missing.{0,30}(token|verification|challenge)", normalized):
        reason_class = "precondition"
    elif status == 428:
        reason_class = "precondition_unspecified"
    elif status >= 500:
        reason_class = "server_error"
    else:
        reason_class = "client_error"
    result["reason_class"] = reason_class
    if code is not None:
        result["error_code"] = code
    return result
GREENHOUSE_UPLOAD_URL = "https://grnhse-prod-jben-us-east-1.s3.amazonaws.com/"
_UPLOAD_FIELDS = {"utf8", "x-amz-server-side-encryption", "success_action_status", "policy", "x-amz-credential", "x-amz-algorithm", "x-amz-date", "x-amz-signature", "key", "authenticity_token", "Content-Type", "file"}


class _SubmissionNetworkEvidence:
    """Collect only bounded, non-identifying request and redirect metadata."""

    def __init__(self, form_action: str | None = None) -> None:
        """Initialize a bounded evidence buffer for one reviewed form action."""
        self.requests: list[dict[str, Any]] = []
        self._ids: dict[Any, int] = {}
        self._form_action = urlsplit(form_action) if form_action else None
        self._objects: dict[Any, int] = {}

    def observe_request(self, request: Any) -> None:
        """Record a sanitized request summary and correlate its redirect chain."""
        parts = urlsplit(request.url)
        parent = request.redirected_from
        category = _request_category(request)
        if self._matches_form_submission(request):
            category = "greenhouse_submission_candidate"
        is_recaptcha = category == "recaptcha_enterprise"
        if len(self.requests) >= 32 or (request.method not in {"POST", "PUT", "PATCH"} and parent not in self._ids and not is_recaptcha):
            return
        if category == "other_background":
            return
        self._ids[request] = len(self.requests)
        if category == "greenhouse_submission_candidate":
            role = "submission_candidate"
        elif parent in self._ids:
            role = "redirect"
        else:
            role = "background"
        host_kind = "recaptcha_enterprise" if category == "recaptcha_enterprise" else "greenhouse"
        entry = {"method": request.method, "host_kind": host_kind, "status": None,
                 "redirect_from": self._ids.get(parent), "role": role, "category": category,
                 "route_id": (_recaptcha_resource_kind(request.url) if is_recaptcha else _safe_route_identifier(request.url))}
        if category == "greenhouse_submission_candidate":
            entry.update(_request_value_presence(request))
        if is_recaptcha:
            entry["verification_challenge"] = _recaptcha_resource_kind(request.url) in {"challenge_frame", "assessment_request"}
        self.requests.append(entry)
        self._objects[request] = len(self.requests) - 1

    def _matches_form_submission(self, request: Any) -> bool:
        """Match the observed form action or its corresponding Greenhouse API route."""
        action = self._form_action
        parts = urlsplit(request.url)
        host = (parts.hostname or "").lower().rstrip(".")
        if (not action or request.method != "POST" or host not in GREENHOUSE_HOSTS
                or host != (action.hostname or "").lower().rstrip(".")):
            return False
        action_path = action.path.rstrip("/")
        if parts.path.rstrip("/") in {action_path, action_path + "/application"}:
            return True
        job_id = action_path.rsplit("/", 1)[-1]
        return bool(job_id.isdigit() and parts.path == f"/internal_job_board/applications/{job_id}")

    def observe_response(self, response: Any) -> None:
        """Attach status and coarse failure evidence to its sanitized request row."""
        index = self._objects.get(response.request)
        if index is not None:
            entry = self.requests[index]
            status = int(response.status)
            entry["status"] = status
            try:
                entry["content_type"] = _content_type_kind(response.headers or {})
            except Exception:
                entry["content_type"] = "unknown"
            try:
                entry["redirected"] = bool(response.request.redirected_from)
            except Exception:
                entry["redirected"] = entry.get("redirect_from") is not None
            if status >= 400:
                entry["error_class"] = "client_error" if status < 500 else "server_error"
                if entry.get("role") == "submission_candidate":
                    entry.update(_response_failure_details(response, status))


def _required_field_presence(inspection: dict[str, Any]) -> list[dict[str, Any]]:
    """Summarize required controls without retaining labels or entered values."""
    result = []
    for field in inspection.get("fields", [])[:64]:
        if not isinstance(field, dict) or not field.get("required"):
            continue
        value = field.get("current_value")
        field_type = field.get("type")
        present = bool(value)
        if field_type == "checkbox":
            present = value is True
        elif field_type == "radio":
            present = value is not None and value != ""
        field_id = str(field.get("id", ""))[:128]
        if not field_id:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_:.\[\]-]{1,128}", field_id):
            field_id = "field-" + hashlib.sha256(field_id.encode()).hexdigest()[:16]
        result.append({"field_id": field_id, "value_present": present})
    return result


def _validation_rejected(requests: list[dict[str, Any]], errors: int, page_state: str) -> bool:
    """Require form errors plus consistent failed-submit evidence to call rejection."""
    candidates = [item for item in requests if item.get("role") == "submission_candidate"]
    if candidates:
        rejected = all(type(item.get("status")) is int and 400 <= item["status"] < 500 for item in candidates)
    else:
        # An unrelated successful mutation is contradictory evidence, not proof
        # that the application itself was rejected.
        rejected = not any(item.get("method") in {"POST", "PUT", "PATCH"}
                           and type(item.get("status")) is int and 200 <= item["status"] < 300
                           for item in requests)
    return bool(errors and page_state == "form" and rejected)


def _greenhouse_static_request(url: str, method: str, resource_type: str) -> bool:
    """Accept only fixed first-party static assets needed to render a form."""
    parts = urlsplit(url)
    if (parts.scheme != "https" or (parts.hostname or "").lower().rstrip(".") != "job-boards.cdn.greenhouse.io"
            or parts.username is not None or parts.password is not None or parts.port not in {None, 443}
            or parts.query or parts.fragment or method != "GET"):
        return False
    extensions = {"script": "js", "stylesheet": "css", "font": "woff2?"}
    extension = extensions.get(resource_type)
    static_asset = bool(extension and re.fullmatch(rf"/assets/[A-Za-z0-9_.-]+\.{extension}", parts.path))
    locale = re.fullmatch(r"/locales/en/[A-Za-z0-9_.-]+\.json", parts.path) is not None and resource_type in {"fetch", "xhr"}
    return static_asset or locale


def _authorized_upload_request(url: str, method: str, resource_type: str, headers: dict[str, str], body: bytes | None, filename: str, digest: str, origin: str) -> bool:
    """Accept only the observed signed upload shape for the currently selected file."""
    # Step 1: Reject anything outside the endpoint, origin, request type, and size envelope.
    content_type = headers.get("content-type", "")
    if (url != GREENHOUSE_UPLOAD_URL or method != "POST" or resource_type != "xhr"
            or headers.get("origin") != origin or not content_type.lower().startswith("multipart/form-data;")
            or not body or len(body) > 21_000_000 or "\n" in content_type or "\r" in content_type):
        return False
    # Step 2: Validate the signed multipart structure and selected artifact identity.
    try:
        message = BytesParser(policy=email_policy).parsebytes(("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + body)
        if not message.is_multipart():
            return False
        parts = list(message.iter_parts())
        names = [part.get_param("name", header="content-disposition") for part in parts]
        if set(names) != _UPLOAD_FIELDS or len(names) != len(_UPLOAD_FIELDS):
            return False
        file_part = next(part for part in parts if part.get_param("name", header="content-disposition") == "file")
        if file_part.get_filename() != filename or any(part.get_filename() for part in parts if part is not file_part):
            return False
        content = file_part.get_payload(decode=True) or b""
        # Chromium may omit file bytes from its intercepted multipart body. If
        # exposed, require the selected document's hash; otherwise the permit
        # remains tied to the validated set_input_files operation and filename.
        return not content or hashlib.sha256(content).hexdigest() == digest
    except (ValueError, TypeError, StopIteration):
        return False


class PlaywrightGreenhouseAdapter:
    """One Chromium backend; every operation reopens the session's persistent context."""

    def __init__(self, *, headless: bool = False, fixture_html: str | None = None,
                 fixture_responses: dict[str, dict[str, Any]] | None = None) -> None:
        """Configure the shared Playwright backend and optional deterministic fixtures."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Install Job-Pipe's browser extra and Chromium to use application execution") from exc
        self._sync_playwright = sync_playwright
        self._headless = headless
        self._fixture_html = fixture_html
        self._fixture_responses = fixture_responses or {}
        self._contexts: dict[str, tuple[Any, Any, Any, Any]] = {}
        self._upload_permits: dict[str, dict[str, Any]] = {}
        self._submission_permits: dict[str, dict[str, bool]] = {}
        self._location_queries: dict[Any, str] = {}
        self._request_observations: dict[str, list[dict[str, Any]]] = {}

    def request_observations(self, session_id: str) -> list[dict[str, Any]]:
        """Return bounded local-only request classifications (no URLs or secrets)."""
        return [dict(item) for item in self._request_observations.get(session_id, [])]

    def _profile(self, session_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f-]{36}", session_id):
            raise ValueError("Invalid execution session identifier")
        base = root_dir() / ".jobpipe" / "application-browser"
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        if base.is_symlink() or not base.resolve().is_relative_to(root_dir().resolve()):
            raise ValueError("Browser profile directory is unsafe")
        profile = base / session_id
        profile.mkdir(mode=0o700, exist_ok=True)
        if profile.is_symlink() or not profile.resolve().is_relative_to(base.resolve()):
            raise ValueError("Browser session profile is unsafe")
        try:
            profile.chmod(0o700)
            base.chmod(0o700)
        except OSError:
            pass
        return profile

    def _open(self, session_id: str, url: str):
        url = validate_greenhouse_url(url)
        target_parts = urlsplit(url)
        saved = self._contexts.get(session_id)
        if saved:
            manager, playwright, context, page = saved
            self._validate_location(page.url, target_parts)
            return manager, playwright, context, page
        manager = self._sync_playwright()
        playwright = manager.start()
        try:
            context = playwright.chromium.launch_persistent_context(str(self._profile(session_id)), headless=self._headless)
            page = context.pages[0] if context.pages else context.new_page()
            observations = self._request_observations.setdefault(session_id, [])
            observed_requests: dict[Any, int] = {}

            def observe_response(response):
                """Attach response status only to a previously observed request."""
                index = observed_requests.get(response.request)
                if index is not None:
                    observations[index]["status"] = int(response.status)

            page.on("response", observe_response)

            def guard(route):
                request_url = route.request.url
                if self._is_application_submission_request(route.request, target_parts):
                    permit = self._submission_permits.get(session_id)
                    if not permit or permit.get("used"):
                        if len(observations) < 64:
                            observations.append({"category": "greenhouse_submission_candidate", "method": "POST",
                                                 "resource_type": route.request.resource_type,
                                                 "decision": "blocked_without_fresh_authorization", "status": None})
                        route.abort()
                        return
                    permit["used"] = True
                if self._fixture_html is not None:
                    if request_url == url and route.request.method == "GET":
                        route.fulfill(status=200, content_type="text/html", body=self._fixture_html)
                    elif response := self._fixture_responses.get(request_url):
                        route.fulfill(status=response.get("status", 200),
                                      content_type=response.get("content_type", "application/json"),
                                      headers=response.get("headers", {}), body=response.get("body", "{}"))
                    elif self._is_application_submission_request(route.request, target_parts):
                        # A local fixture without an explicit response models a
                        # normal accepted HTTP exchange; live traffic is never
                        # involved while fixture_html is configured.
                        route.fulfill(status=200, content_type="application/json", body="{}")
                    else:
                        route.abort()
                    return
                parts = urlsplit(request_url)
                if (parts.scheme == "https" and (parts.hostname or "").lower().rstrip(".") in GREENHOUSE_HOSTS
                        and parts.username is None and parts.password is None and parts.port in {None, 443}):
                    route.continue_()
                elif _greenhouse_static_request(request_url, route.request.method, route.request.resource_type):
                    route.continue_()
                elif _location_autocomplete_request(request_url, route.request.method, route.request.resource_type, self._location_queries.get(page)):
                    route.continue_()
                elif _recaptcha_enterprise_request(request_url, route.request.method, route.request.resource_type):
                    if len(observations) < 64:
                        observations.append({"category":"recaptcha_enterprise", "method":route.request.method,
                                            "resource_type":route.request.resource_type, "resource_kind":_recaptcha_resource_kind(request_url),
                                            "resource_path":urlsplit(request_url).path, "decision":"allowed", "status":None})
                        observed_requests[route.request] = len(observations) - 1
                    route.continue_()
                elif (permit := self._upload_permits.get(session_id)) and not permit["used"] and _authorized_upload_request(
                        request_url, route.request.method, route.request.resource_type, route.request.headers,
                        route.request.post_data_buffer, permit["filename"], permit["sha256"],
                        self._upload_origin(page.url, target_parts)):
                    permit["used"] = True
                    route.continue_()
                else:
                    if (parts.hostname or "").lower().rstrip(".") in {"www.recaptcha.net", "www.google.com", "www.gstatic.com"} and "/recaptcha/" in parts.path and len(observations) < 64:
                        observations.append({"category":"recaptcha_enterprise", "method":route.request.method,
                                            "resource_type":route.request.resource_type, "resource_kind":_recaptcha_resource_kind(request_url),
                                            "resource_path":parts.path,
                                            "host_group": "recaptcha_net" if (parts.hostname or "").lower().rstrip(".") == "www.recaptcha.net" else "google" if (parts.hostname or "").lower().rstrip(".") == "www.google.com" else "gstatic",
                                            "query_keys": sorted(parse_qs(parts.query).keys()), "query_length":len(parts.query), "port":parts.port,
                                            "decision":"blocked_by_policy", "status":None})
                    route.abort()
            page.route("**/*", guard)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            self._validate_location(page.url, target_parts)
            return manager, playwright, context, page
        except Exception:
            playwright.stop()
            raise

    @staticmethod
    def _is_application_submission_request(request: Any, target: Any) -> bool:
        """Recognize the target job's form endpoint or its job-scoped POST route."""
        parts = urlsplit(request.url)
        if ((parts.hostname or "").lower().rstrip(".") not in GREENHOUSE_HOSTS
                or request.method != "POST"):
            return False
        expected_path = target.path.rstrip("/")
        if parts.path.rstrip("/") in {expected_path, expected_path + "/application"}:
            return True
        # Greenhouse's hosted application form can use a JavaScript handler that
        # posts to this job-specific endpoint even when the HTML form declares
        # GET. Tie the exception to the numeric job ID in the reviewed URL.
        job_id = expected_path.rsplit("/", 1)[-1]
        return bool(job_id.isdigit() and parts.path == f"/internal_job_board/applications/{job_id}")

    @staticmethod
    def _upload_origin(url: str, target: Any) -> str:
        """Return a validated Greenhouse origin, or empty string for unsafe URLs."""
        try:
            PlaywrightGreenhouseAdapter._validate_location(url, target)
        except ValueError:
            return ""
        return f"https://{urlsplit(url).hostname}"

    @staticmethod
    def _validate_location(url: str, target=None) -> None:
        parts = urlsplit(url)
        route = re.fullmatch(r"/([A-Za-z0-9_-]+)/jobs/([0-9]+)(?:/[A-Za-z0-9_-]+)?/?", parts.path)
        if (parts.scheme != "https" or (parts.hostname or "").lower().rstrip(".") not in GREENHOUSE_HOSTS
                or parts.username is not None or parts.password is not None or parts.port not in {None, 443} or not route):
            raise ValueError("Greenhouse redirected outside the supported application form")
        if target and (parts.hostname or "").lower().rstrip(".") not in GREENHOUSE_HOSTS:
            raise ValueError("Greenhouse redirected outside the supported application form")
        if target:
            expected = re.fullmatch(r"/([A-Za-z0-9_-]+)/jobs/([0-9]+)(?:/application)?/?", target.path)
            if not expected or route.group(1, 2) != expected.group(1, 2):
                raise ValueError("Greenhouse redirected to a different job application")

    @staticmethod
    def _inspect_page(page) -> dict[str, Any]:
        page_data = page.locator("body").inner_text(timeout=10000).casefold()
        captcha = any(term in page_data for term in ("verify you are human", "i'm not a robot", "captcha", "security challenge"))
        authentication = any(term in page_data for term in ("sign in to continue", "log in to continue", "two-factor authentication"))
        form = page.locator(FORM_SELECTOR)
        if form.count() != 1:
            return {"supported": False, "diagnostic": "Expected exactly one Greenhouse application form.", "captcha": captcha,
                    "authentication_required": authentication, "fields": [], "unanswered": []}
        inspected = form.evaluate("""form => {
          const nodes = [...form.querySelectorAll('input,textarea,select,button')];
          const groups = new Map(); const result = [];
          for (const e of nodes) {
            if (e.getAttribute('aria-hidden') === 'true' && e.tabIndex === -1) continue;
            // The phone widget creates this auxiliary menu search input after hydration;
            // it is not an application answer and remains in the DOM when the menu closes.
            if (e.matches('input.iti__search-input[type="search"][role="combobox"]') && e.closest('.iti__dropdown-content')) continue;
            const type = e.getAttribute('role') === 'combobox' ? 'combobox' : (e.type || e.tagName).toLowerCase();
            if (type === 'hidden') continue;
            if (type === 'radio') {
              if (!groups.has(e.name)) {
                const members = nodes.filter(n => n.type === 'radio' && n.name === e.name);
                const labels = members.map(n => n.labels?.[0]?.innerText?.trim()).filter(Boolean);
                const label = members[0]?.closest('fieldset')?.querySelector('legend')?.innerText?.trim() || labels[0] || e.name;
                const sensitive = /authorize|sponsor|attest|consent|demographic|race|ethnicity|gender|sexual orientation|pronoun|disability|veteran|legally|citizen|immigration|birth date|date of birth|\\bage\\b|background check/i.test(label);
                groups.set(e.name, {id: e.id || e.name, name:e.name, label, type:'radio', required:members.some(n=>n.required), current_value:members.find(n=>n.checked)?.value || null, options:members.map((n,i)=>({value:n.value,label:n.labels?.[0]?.innerText?.trim() || n.value,id:n.id || `${e.name}-${i}`})), sensitive});
              }
              continue;
            }
            if (type === 'submit' || type === 'button') continue;
            const uploadGroup = type === 'file' ? e.closest('[role="group"][aria-labelledby]') : null;
            const uploadLabel = uploadGroup ? document.getElementById(uploadGroup.getAttribute('aria-labelledby'))?.innerText?.trim() : null;
            const label = uploadLabel || e.labels?.[0]?.innerText?.trim() || e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.name || e.id || '';
            const sensitive = /authorize|sponsor|attest|consent|demographic|race|ethnicity|gender|sexual orientation|pronoun|disability|veteran|legally|citizen|immigration|birth date|date of birth|\\bage\\b|background check/i.test(label);
            const selected = type === 'combobox' ? e.closest('.select-shell')?.querySelector('.select__single-value')?.innerText?.trim() || '' : null;
            result.push({id:e.id || e.name || `field-${result.length}`, name:e.name || '', label, type, required:Boolean(e.required || e.getAttribute('aria-required')==='true' || uploadGroup?.getAttribute('aria-required')==='true'),
              options:e.tagName==='SELECT' ? [...e.options].map(o=>({value:o.value,label:o.label})) : [], accept:e.accept || '', sensitive,
              current_value:type==='file' ? [...e.files].map(f=>f.name) : (type==='checkbox' ? e.checked : type==='combobox' ? selected : e.value)});
          }
          // New Greenhouse forms replace the file input during/after upload.
          // Keep required uploads visible to readiness and fingerprint checks.
          for (const group of form.querySelectorAll('[role="group"][aria-labelledby^="upload-label-"]')) {
            if (group.querySelector('input[type="file"]')) continue;
            const labelId = group.getAttribute('aria-labelledby');
            const id = labelId.slice('upload-label-'.length);
            const label = document.getElementById(labelId)?.innerText?.trim() || id;
            const lines = (group.innerText || '').split('\\n').map(s=>s.trim()).filter(Boolean);
            const names = group.querySelector('[role="progressbar"]') ? [] : lines.filter(s=>/\\.(pdf|docx?|txt|rtf)$/i.test(s));
            result.push({id, name:'', label, type:'file', required:group.getAttribute('aria-required')==='true',
              options:[], accept:'', sensitive:false, current_value:names.length === 1 ? names : []});
          }
          const fields = [...result, ...groups.values()];
          const unsupported = fields.filter(f => !['text','email','tel','url','textarea','select-one','checkbox','radio','file','combobox'].includes(f.type));
          const submitControls = [...form.querySelectorAll('button[type="submit"],input[type="submit"]')].map(e=>({
            label:(e.innerText || e.value || e.getAttribute('aria-label') || '').trim(), enabled:!e.disabled}));
          return {fields, unsupported, submitControls};
        }""")
        fields = inspected["fields"]
        for field in fields:
            if field["type"] != "combobox":
                continue
            if field["id"] == "candidate-location" and field["label"].rstrip("* ") == "Location (City)":
                field["autocomplete"] = "location"
                field["options"] = [{"value": field["current_value"], "label": field["current_value"]}] if field["current_value"] else []
                continue
            try:
                locator = page.locator(FORM_SELECTOR).locator(f'[id={json.dumps(field["id"])}]')
                if locator.count() != 1:
                    raise ValueError("Combobox ID is not unique")
                options = page.get_by_role("option")
                for attempt in range(2):
                    locator.click(timeout=5000)
                    try:
                        options.first.wait_for(state="visible", timeout=5000)
                        page.wait_for_timeout(200)
                        break
                    except Exception:
                        locator.press("Escape")
                        page.wait_for_timeout(200)
                        if attempt == 1:
                            raise
                labels = options.all_inner_texts()
                locator.press("Escape")
                if not labels or len(labels) != len(set(labels)):
                    raise ValueError("Combobox choices are empty or ambiguous")
                field["options"] = [{"value": label, "label": label} for label in labels]
            except Exception:
                inspected["unsupported"].append({"id": field["id"], "label": field["label"], "type": "combobox"})
        unanswered = []
        for field in fields:
            if field["required"] and field.get("type") == "file" and not field.get("current_value"):
                unanswered.append({"field_id":field["id"],"label":field["label"],"required":True,"reason":"required document missing"})
            if field["required"] and field.get("type") not in {"file", "checkbox", "radio"} and not field.get("current_value"):
                unanswered.append({"field_id":field["id"],"label":field["label"],"required":True})
            if field.get("required") and field.get("type") == "checkbox" and not field.get("current_value"):
                unanswered.append({"field_id":field["id"],"label":field["label"],"required":True,"reason":"explicit applicant choice required"})
            if field.get("required") and field.get("type") == "radio" and not field.get("current_value"):
                unanswered.append({"field_id":field["id"],"label":field["label"],"required":True,"reason":"explicit applicant choice required"})
        supported_button = (len(inspected["submitControls"]) == 1 and
                            re.fullmatch(r"submit(?: application)?", inspected["submitControls"][0]["label"], re.I) is not None)
        supported = not inspected["unsupported"] and supported_button
        diagnostic = ("Unsupported form controls: " + ", ".join(f["label"] or f["type"] for f in inspected["unsupported"])) if inspected["unsupported"] else "Form lacks one supported Submit control" if not supported_button else None
        return {"supported": supported, "diagnostic": diagnostic, "variant": "greenhouse_application_form_v1", "captcha": captcha,
                "authentication_required": authentication, "fields": fields, "unanswered": unanswered,
                "unsupported_controls": inspected["unsupported"], "submit_controls": inspected["submitControls"],
                "validation_errors": [x.strip() for x in page.locator("[role=alert], .error, .field-error").all_inner_texts() if x.strip()],
                "browser_state":"open"}

    def inspect(self, session_id: str, url: str) -> dict[str, Any]:
        manager, playwright, context, page = self._open(session_id, url)
        keep_open = False
        try:
            result = self._inspect_page(page)
            keep_open = bool(result.get("captcha") or result.get("authentication_required") or not result.get("supported"))
            if keep_open:
                self._contexts[session_id] = (manager, playwright, context, page)
            return result
        finally:
            if not keep_open:
                self._contexts.pop(session_id, None)
                context.close()
                playwright.stop()

    @staticmethod
    def _label_locator(page, label: str):
        return page.get_by_label(label, exact=True)

    @staticmethod
    def _field_locator(page, field: dict[str, Any]):
        """Resolve one unique form control by stable ID, then by exact label."""
        locator = page.locator(FORM_SELECTOR).locator(f'[id={json.dumps(field["id"])}]')
        if locator.count() == 1:
            return locator
        if locator.count() == 0:
            locator = page.get_by_label(field["label"], exact=True)
            if locator.count() == 1:
                return locator
        raise HumanIntervention("ambiguous_label", "A form field ID or label is missing or ambiguous")

    def _choose_combobox(self, page, locator, value: Any) -> None:
        """Select one exact option and clear temporary geocoder query state."""
        locator.click(timeout=5000)
        dynamic_location = locator.get_attribute("id") == "candidate-location"
        if dynamic_location:
            self._location_queries[page] = str(value)
            locator.fill(str(value))
        option = page.get_by_role("option", name=str(value), exact=True)
        try:
            if dynamic_location:
                option.first.wait_for(state="visible", timeout=15000)
            if option.count() != 1:
                raise HumanIntervention("unknown_choice", "The selected dropdown choice is unavailable or ambiguous")
            option.click(timeout=5000)
        finally:
            self._location_queries.pop(page, None)

    @staticmethod
    def _upload_field(fields: list[dict[str, Any]], kind: str) -> dict[str, Any] | None:
        """Return a uniquely matching file field; ambiguity requires human review."""
        phrase = kind.casefold().replace('_', ' ')
        matches = [field for field in fields if field.get('type') == 'file'
                   and phrase in str(field.get('label', '')).casefold().replace('_', ' ')]
        return matches[0] if len(matches) == 1 else None

    @classmethod
    def _verify_uploaded_documents(cls, before: dict[str, Any], after: dict[str, Any], uploads: list[dict[str, str]]) -> None:
        """Confirm every selected document appears in its matching form control."""
        after_fields = {field.get('id'): field for field in after.get('fields', [])}
        matched: set[str] = set()
        for upload in uploads:
            field = cls._upload_field(before.get('fields', []), upload['kind'])
            if not field:
                raise HumanIntervention('document_upload', 'An associated document has no unique matching form upload field')
            observed = after_fields.get(field['id'], {})
            if Path(upload['path']).name not in observed.get('current_value', []):
                raise HumanIntervention('document_upload', 'The form does not show the selected uploaded document')
            matched.add(field['id'])
        if any(field.get('required') and field.get('type') == 'file' and field.get('id') not in matched for field in before.get('fields', [])):
            raise HumanIntervention('document_upload', 'A required upload has no associated document')

    def _attach_document(self, page, session_id: str, field: dict[str, Any], upload: dict[str, str]) -> None:
        """Revalidate a package artifact and upload it through the scoped permit."""
        path = Path(upload["path"])
        if (path.is_symlink() or not path.is_file() or path.suffix.lower() not in {".pdf", ".doc", ".docx"}
                or hashlib.sha256(path.read_bytes()).hexdigest() != upload["sha256"]):
            raise HumanIntervention("document_changed", "The associated package document changed or is unavailable")
        locator = self._field_locator(page, field)
        group = page.locator(FORM_SELECTOR).locator(f'[role="group"][aria-labelledby={json.dumps("upload-label-" + field["id"])}]')
        if self._fixture_html is not None or group.count() != 1:
            locator.set_input_files(str(path))
            return
        self._upload_permits[session_id] = {"filename": path.name, "sha256": upload["sha256"], "used": False}
        try:
            with page.expect_response(lambda response: response.url == GREENHOUSE_UPLOAD_URL and response.request.method == "POST", timeout=30000) as response_info:
                locator.set_input_files(str(path))
            response = response_info.value
            if not 200 <= response.status < 300 or not self._upload_permits[session_id]["used"]:
                raise HumanIntervention("document_upload", "Greenhouse did not confirm the resume upload")
            group.get_by_text(path.name, exact=False).first.wait_for(state="visible", timeout=15000)
            group.locator('[role="progressbar"]').wait_for(state="hidden", timeout=15000)
        except HumanIntervention:
            raise
        except Exception as exc:
            raise HumanIntervention("document_upload", "Greenhouse upload did not reach a confirmed completed state") from exc
        finally:
            self._upload_permits.pop(session_id, None)

    def fill(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]]) -> dict[str, Any]:
        manager, playwright, context, page = self._open(session_id, url)
        keep_open = False
        try:
            inspection = self._inspect_page(page)
            if not inspection["supported"]:
                keep_open = bool(inspection.get("captcha") or inspection.get("authentication_required"))
                if keep_open:
                    self._contexts[session_id] = (manager, playwright, context, page)
                return inspection
            by_id = {field["id"]: field for field in inspection["fields"]}
            for field_id, value in answers.items():
                field = by_id.get(field_id)
                if not field:
                    raise HumanIntervention("unsupported_field", "A stored answer no longer matches the inspected form")
                locator = self._field_locator(page, field)
                if locator.count() != 1:
                    raise HumanIntervention("ambiguous_label", "A form label is missing or ambiguous; complete this field manually")
                if field["type"] == "checkbox":
                    locator.set_checked(bool(value))
                elif field["type"] == "radio":
                    option = next((o for o in field.get("options", []) if str(o["value"]) == str(value) or o["label"] == str(value)), None)
                    if not option:
                        raise HumanIntervention("unknown_choice", "An explicit radio choice is not present in the current form")
                    option_locator = self._label_locator(page, option["label"])
                    if option_locator.count() != 1:
                        raise HumanIntervention("ambiguous_label", "A radio option label is missing or ambiguous")
                    option_locator.check()
                elif field["type"] == "select-one":
                    locator.select_option(label=str(value))
                elif field["type"] == "combobox":
                    self._choose_combobox(page, locator, value)
                else:
                    locator.fill(str(value))
            for upload in uploads:
                field = self._upload_field(inspection["fields"], upload["kind"])
                if field:
                    self._attach_document(page, session_id, field, upload)
            self._dispatch_form_changes(page)
            filled = self._inspect_page(page)
            self._verify_uploaded_documents(inspection, filled, uploads)
            keep_open = bool(filled.get("captcha") or filled.get("authentication_required") or filled.get("validation_errors"))
            if keep_open:
                self._contexts[session_id] = (manager, playwright, context, page)
            filled["form"] = {k:v for k,v in filled.items() if k in {"supported","variant","fields","unanswered","validation_errors","unsupported_controls","submit_controls"}}
            return filled
        except HumanIntervention:
            keep_open = True
            self._contexts[session_id] = (manager, playwright, context, page)
            raise
        finally:
            if not keep_open:
                self._contexts.pop(session_id, None)
                context.close()
                playwright.stop()

    @staticmethod
    def _dispatch_form_changes(page: Any) -> None:
        """Notify the form framework after filling so dependent controls recalculate."""
        page.locator(FORM_SELECTOR).evaluate("form => { for (const e of form.querySelectorAll('input,textarea,select')) e.dispatchEvent(new Event('change',{bubbles:true})); }")

    @staticmethod
    def _review_form(form: dict[str, Any]) -> dict[str, Any]:
        """Keep challenge codes out of persisted form snapshots and fingerprints."""
        reviewed = dict(form)
        fields = []
        for original in form.get("fields", []):
            field = dict(original)
            if re.fullmatch(r"security-input-\d+", str(field.get("id", ""))):
                field["current_value_present"] = bool(field.get("current_value"))
                field.pop("current_value", None)
            fields.append(field)
        reviewed["fields"] = fields
        return reviewed

    @staticmethod
    def _form_fingerprint(form: dict[str, Any]) -> str:
        reviewed = PlaywrightGreenhouseAdapter._review_form(form)
        packed = json.dumps(reviewed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(packed.encode()).hexdigest()

    def submit(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str | None) -> dict[str, Any]:
        manager, playwright, context, page = self._open(session_id, url)
        keep_open = False
        try:
            body = page.locator("body").inner_text(timeout=10000).casefold()
            if page.locator(FORM_SELECTOR).count() == 0 and any(text in body for text in ("application has been submitted", "thank you for applying", "application received")):
                return {"confirmed":True,"kind":"confirmation_page","sanitized":"Recognized Greenhouse application confirmation page"}
            inspection = self._inspect_page(page)
            if not inspection["supported"]:
                keep_open = True
                self._contexts[session_id] = (manager, playwright, context, page)
                return {"confirmed":False,"submitted":False,"kind":"unsupported","sanitized":"Application form changed after review"}
            by_id = {field["id"]: field for field in inspection["fields"]}
            for field_id, value in answers.items():
                field = by_id.get(field_id)
                if not field:
                    return {"confirmed":False,"submitted":False,"kind":"changed_form","sanitized":"A reviewed field is no longer present"}
                locator = self._field_locator(page, field)
                if locator.count() != 1:
                    return {"confirmed":False,"submitted":False,"kind":"changed_form","sanitized":"A reviewed form label is missing or ambiguous"}
                if field["type"] == "select-one":
                    locator.select_option(label=str(value))
                elif field["type"] == "combobox":
                    self._choose_combobox(page, locator, value)
                elif field["type"] == "checkbox":
                    locator.set_checked(bool(value))
                elif field["type"] == "radio":
                    option = next((o for o in field.get("options", []) if str(o["value"]) == str(value) or o["label"] == str(value)), None)
                    if not option:
                        return {"confirmed":False,"submitted":False,"kind":"changed_form","sanitized":"A reviewed radio choice is no longer present"}
                    self._label_locator(page, option["label"]).check()
                else:
                    locator.fill(str(value))
            for upload in uploads:
                field = self._upload_field(inspection["fields"], upload["kind"])
                if field:
                    self._attach_document(page, session_id, field, upload)
            self._dispatch_form_changes(page)
            refreshed = self._inspect_page(page)
            try:
                self._verify_uploaded_documents(inspection, refreshed, uploads)
            except HumanIntervention:
                return {"confirmed":False,"submitted":False,"kind":"changed_document","sanitized":"The reviewed upload is missing or unconfirmed"}
            if refreshed["validation_errors"] or refreshed["unanswered"]:
                return {"confirmed":False,"submitted":False,"kind":"validation","sanitized":"Required fields or form validation changed after review"}
            form = {k:v for k,v in refreshed.items() if k in {"supported","variant","fields","unanswered","validation_errors","unsupported_controls","submit_controls"}}
            if expected_fingerprint and self._form_fingerprint(form) != expected_fingerprint:
                return {"confirmed":False,"submitted":False,"kind":"changed_form","sanitized":"The live form fingerprint no longer matches the human-reviewed snapshot"}
            controls = page.get_by_role("button", name=re.compile(r"^(submit application|submit)$", re.I))
            if controls.count() != 1:
                return {"confirmed":False,"submitted":False,"kind":"unsupported","sanitized":"A unique supported submission control was not found"}
            # Record only an allowlisted summary. Never retain URL paths, query
            # strings, headers, bodies, page text, field values, or filenames.
            form_action = page.locator(FORM_SELECTOR).evaluate("form => form.action")
            network = _SubmissionNetworkEvidence(form_action)
            requests = network.requests
            page.on("request", network.observe_request)
            page.on("response", network.observe_response)
            self._submission_permits[session_id] = {"used": False}
            try:
                controls.click(timeout=15000)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:
                    pass
                page.wait_for_timeout(1500)
                state = self._inspect_page(page)
                body = page.locator("body").inner_text(timeout=10000).casefold()
            except Exception:
                keep_open = True
                self._contexts[session_id] = (manager, playwright, context, page)
                return {"confirmed": False, "submitted": True, "kind": "unknown",
                        "sanitized": "Submission outcome could not be established",
                        "requests": requests, "page_state": "unavailable"}
            finally:
                self._submission_permits.pop(session_id, None)
                page.remove_listener("request", network.observe_request)
                page.remove_listener("response", network.observe_response)
            page_state = "form" if state.get("supported") else "other"
            validation_alerts = [text for text in state.get("validation_errors", [])
                                 if re.search(r"\b(required|invalid|error|must|cannot|unable|missing)\b|please\s+(?:enter|select|provide|correct|upload|fill)", text, re.I)]
            errors = len(validation_alerts)
            unanswered = len(state.get("unanswered") or [])
            diagnostics = {"requests": requests, "page_state": page_state,
                           "validation_error_count": min(errors, 100), "unanswered_count": min(unanswered, 100),
                           "required_field_state": _required_field_presence(state),
                           "review_fingerprint_matched": True,
                           "redirect_occurred": any(item.get("role") == "redirect" or item.get("redirect_from") is not None for item in requests),
                           "verification_challenge_occurred": any(item.get("verification_challenge") is True for item in requests)}
            if page.locator(FORM_SELECTOR).count() == 0 and any(text in body for text in ("application has been submitted", "thank you for applying", "application received")):
                return {"confirmed":True,"submitted":True,"kind":"confirmation_page","sanitized":"Recognized Greenhouse application confirmation page", **diagnostics, "page_state": "confirmation"}
            captcha_rejection = any(item.get("role") == "submission_candidate" and item.get("error_code") == "CAPTCHA-FAILED" for item in requests)
            if captcha_rejection:
                keep_open = True
                self._contexts[session_id] = (manager, playwright, context, page)
                try:
                    page.bring_to_front()
                except Exception:
                    pass
                return {"confirmed":False,"submitted":True,"kind":"security_challenge_required",
                        "sanitized":"Greenhouse requires human security verification; complete the visible browser challenge.", **diagnostics}
            # A visible validation alert with no successful submission response
            # is a clear rejection; contradictory evidence remains uncertain.
            if _validation_rejected(requests, errors, page_state):
                return {"confirmed":False,"submitted":True,"kind":"validation_rejected","sanitized":"Application form displayed a validation error", **diagnostics}
            keep_open = True
            self._contexts[session_id] = (manager, playwright, context, page)
            return {"confirmed":False,"submitted":True,"kind":"unknown","sanitized":"Submission action occurred but no affirmative confirmation was found", **diagnostics}
        finally:
            if not keep_open:
                self._contexts.pop(session_id, None)
                context.close()
                playwright.stop()

    def resume_security_challenge(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]]) -> dict[str, Any]:
        """Continue a CAPTCHA pause in the same open page; never submit the form."""
        manager, playwright, context, page = self._open(session_id, url)
        keep_open = True
        try:
            page.bring_to_front()
            inspection = self._inspect_page(page)
            security_fields = [field for field in inspection.get("fields", [])
                               if re.fullmatch(r"security-input-\d+", str(field.get("id", "")))]
            try:
                challenge_frame_visible = any(
                    page.locator('iframe[src*="/recaptcha/enterprise/bframe"]').nth(index).is_visible()
                    for index in range(page.locator('iframe[src*="/recaptcha/enterprise/bframe"]').count()))
            except Exception:
                challenge_frame_visible = True
            body = page.locator("body").inner_text(timeout=10000).casefold()
            rejected_text = bool(re.search(r"captcha.{0,40}(failed|invalid|incorrect)|verification.{0,40}(failed|invalid|incorrect)|security code.{0,40}(failed|invalid|incorrect)", body))
            security_incomplete = any(not field.get("current_value") for field in security_fields)
            if security_incomplete or challenge_frame_visible or rejected_text or not inspection.get("supported"):
                self._contexts[session_id] = (manager, playwright, context, page)
                return {"resolved": False, "kind": "security_challenge_pending",
                        "sanitized": "Complete the visible security challenge in the same browser, then continue.",
                        "challenge_control_count": min(len(security_fields), 16)}

            by_id = {field.get("id"): field for field in inspection.get("fields", [])}
            for field_id, value in answers.items():
                field = by_id.get(field_id)
                if not field:
                    return {"resolved": False, "kind": "form_changed",
                            "sanitized": "A reviewed application field is no longer present; inspect the form again."}
                if field.get("current_value") not in (None, "", [], False):
                    continue
                locator = self._field_locator(page, field)
                if field["type"] == "checkbox":
                    locator.set_checked(bool(value))
                elif field["type"] == "radio":
                    option = next((o for o in field.get("options", []) if str(o["value"]) == str(value) or o["label"] == str(value)), None)
                    if not option:
                        return {"resolved": False, "kind": "form_changed", "sanitized": "A reviewed choice is no longer available."}
                    self._label_locator(page, option["label"]).check()
                elif field["type"] == "select-one":
                    locator.select_option(label=str(value))
                elif field["type"] == "combobox":
                    self._choose_combobox(page, locator, value)
                else:
                    locator.fill(str(value))
            current = self._inspect_page(page)
            try:
                self._verify_uploaded_documents(inspection, current, uploads)
            except HumanIntervention:
                for upload in uploads:
                    field = self._upload_field(current.get("fields", []), upload["kind"])
                    if field and not field.get("current_value"):
                        self._attach_document(page, session_id, field, upload)
                current = self._inspect_page(page)
                self._verify_uploaded_documents(inspection, current, uploads)
            self._dispatch_form_changes(page)
            current = self._inspect_page(page)
            if current.get("unanswered") or current.get("validation_errors") or not current.get("supported"):
                self._contexts[session_id] = (manager, playwright, context, page)
                return {"resolved": False, "kind": "application_form_incomplete",
                        "sanitized": "Security verification ended, but the application form still needs review.",
                        "required_field_state": _required_field_presence(current)}
            self._contexts[session_id] = (manager, playwright, context, page)
            form = {k: v for k, v in current.items() if k in {"supported", "variant", "fields", "unanswered", "validation_errors", "unsupported_controls", "submit_controls"}}
            form = self._review_form(form)
            return {"resolved": True, "kind": "security_challenge_completed", "form": form,
                    "required_field_state": _required_field_presence(current)}
        except Exception:
            self._contexts[session_id] = (manager, playwright, context, page)
            raise
        finally:
            if not keep_open:
                self._contexts.pop(session_id, None)
                context.close()
                playwright.stop()

    def close(self, session_id: str) -> None:
        # Persistent profile data remains on disk for safe local recovery.
        saved = self._contexts.pop(session_id, None)
        if saved:
            manager, playwright, context, _page = saved
            context.close()
            playwright.stop()

    def review_window(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str) -> None:
        manager, playwright, context, page = self._open(session_id, url)
        try:
            inspection = self._inspect_page(page)
            by_id = {field["id"]: field for field in inspection.get("fields", [])}
            for field_id, value in answers.items():
                field = by_id.get(field_id)
                if not field:
                    raise ValueError("Reviewed form changed; re-inspect before approval")
                locator = self._field_locator(page, field)
                if field["type"] == "select-one":
                    locator.select_option(label=str(value))
                elif field["type"] == "combobox":
                    self._choose_combobox(page, locator, value)
                elif field["type"] == "checkbox":
                    locator.set_checked(bool(value))
                elif field["type"] == "radio":
                    option = next((o for o in field.get("options", []) if str(o["value"]) == str(value) or o["label"] == str(value)), None)
                    if not option:
                        raise ValueError("Reviewed radio choice is unavailable; re-inspect before approval")
                    self._label_locator(page, option["label"]).check()
                else:
                    locator.fill(str(value))
            for upload in uploads:
                field = self._upload_field(inspection["fields"], upload["kind"])
                if field:
                    self._attach_document(page, session_id, field, upload)
            self._dispatch_form_changes(page)
            current = self._inspect_page(page)
            self._verify_uploaded_documents(inspection, current, uploads)
            form = {k:v for k,v in current.items() if k in {"supported","variant","fields","unanswered","validation_errors","unsupported_controls","submit_controls"}}
            if self._form_fingerprint(form) != expected_fingerprint:
                raise ValueError("Live browser form changed since the review snapshot was prepared")
            print("Review the prepared application in the visible browser. Return here after inspection.")
            input("Press Enter when finished reviewing (this does not submit): ")
        finally:
            context.close()
            self._contexts.pop(session_id, None)
            playwright.stop()

    def inspect_confirmation(self, session_id: str, url: str) -> dict[str, Any]:
        manager, playwright, context, page = self._open(session_id, url)
        try:
            body = page.locator("body").inner_text(timeout=10000).casefold()
            if any(text in body for text in ("application has been submitted", "thank you for applying", "application received")):
                return {"confirmed":True,"kind":"confirmation_page","sanitized":"Recognized Greenhouse application confirmation page"}
            self._contexts[session_id] = (manager, playwright, context, page)
            return {"confirmed":False,"kind":"unknown","sanitized":"No affirmative submission confirmation was found"}
        finally:
            if session_id not in self._contexts:
                context.close()
                playwright.stop()

