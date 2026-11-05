"""Visible Playwright adapter for the standard Greenhouse hosted application form."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .application_browser import GREENHOUSE_HOSTS, HumanIntervention, validate_greenhouse_url
from .utils import root_dir


class PlaywrightGreenhouseAdapter:
    """One Chromium backend; every operation reopens the session's persistent context."""

    def __init__(self, *, headless: bool = False, fixture_html: str | None = None) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Install Job-Pipe's browser extra and Chromium to use application execution") from exc
        self._sync_playwright = sync_playwright
        self._headless = headless
        self._fixture_html = fixture_html
        self._contexts: dict[str, tuple[Any, Any, Any, Any]] = {}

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
            def guard(route):
                request_url = route.request.url
                if self._fixture_html is not None:
                    if request_url == url:
                        route.fulfill(status=200, content_type="text/html", body=self._fixture_html)
                    else:
                        route.abort()
                    return
                parts = urlsplit(request_url)
                if (parts.scheme == "https" and (parts.hostname or "").lower().rstrip(".") in GREENHOUSE_HOSTS
                        and parts.username is None and parts.password is None and parts.port in {None, 443}):
                    route.continue_()
                else:
                    route.abort()
            page.route("**/*", guard)
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            self._validate_location(page.url, target_parts)
            return manager, playwright, context, page
        except Exception:
            playwright.stop()
            raise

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
        form = page.locator("form#application_form")
        if form.count() != 1:
            return {"supported": False, "diagnostic": "Expected one Greenhouse form with id application_form.", "captcha": captcha,
                    "authentication_required": authentication, "fields": [], "unanswered": []}
        inspected = form.evaluate("""form => {
          const nodes = [...form.querySelectorAll('input,textarea,select,button')];
          const groups = new Map(); const result = [];
          for (const e of nodes) {
            const type = (e.type || e.tagName).toLowerCase();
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
            const label = e.labels?.[0]?.innerText?.trim() || e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.name || e.id || '';
            const sensitive = /authorize|sponsor|attest|consent|demographic|race|ethnicity|gender|sexual orientation|pronoun|disability|veteran|legally|citizen|immigration|birth date|date of birth|\\bage\\b|background check/i.test(label);
            result.push({id:e.id || e.name || `field-${result.length}`, name:e.name || '', label, type, required:Boolean(e.required || e.getAttribute('aria-required')==='true'),
              options:e.tagName==='SELECT' ? [...e.options].map(o=>({value:o.value,label:o.label})) : [], accept:e.accept || '', sensitive,
              current_value:type==='file' ? [...e.files].map(f=>f.name) : (type==='checkbox' ? e.checked : e.value)});
          }
          const fields = [...result, ...groups.values()];
          const unsupported = fields.filter(f => !['text','email','tel','url','textarea','select-one','checkbox','radio','file'].includes(f.type));
          const submitControls = [...form.querySelectorAll('button[type="submit"],input[type="submit"]')].map(e=>({
            label:(e.innerText || e.value || e.getAttribute('aria-label') || '').trim(), enabled:!e.disabled}));
          return {fields, unsupported, submitControls};
        }""")
        fields = inspected["fields"]
        unanswered = []
        for field in fields:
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
                context.close()
                playwright.stop()

    @staticmethod
    def _label_locator(page, label: str):
        return page.get_by_label(label, exact=True)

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
                locator = self._label_locator(page, field["label"])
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
                else:
                    locator.fill(str(value))
            for upload in uploads:
                field = next((f for f in inspection["fields"] if f["type"] == "file" and upload["kind"] in f["label"].casefold()), None)
                if field:
                    path = Path(upload["path"])
                    if not path.is_file() or path.suffix.lower() not in {".pdf", ".doc", ".docx"} or hashlib.sha256(path.read_bytes()).hexdigest() != upload["sha256"]:
                        raise HumanIntervention("document_changed", "The associated package document changed or is unavailable")
                    self._label_locator(page, field["label"]).set_input_files(str(path))
            page.locator("form#application_form").evaluate("form => { for (const e of form.querySelectorAll('input,textarea,select')) e.dispatchEvent(new Event('change',{bubbles:true})); }")
            filled = self._inspect_page(page)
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
                context.close()
                playwright.stop()

    @staticmethod
    def _form_fingerprint(form: dict[str, Any]) -> str:
        packed = json.dumps(form, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(packed.encode()).hexdigest()

    def submit(self, session_id: str, url: str, answers: dict[str, Any], uploads: list[dict[str, str]], expected_fingerprint: str | None) -> dict[str, Any]:
        manager, playwright, context, page = self._open(session_id, url)
        keep_open = False
        try:
            body = page.locator("body").inner_text(timeout=10000).casefold()
            if any(text in body for text in ("application has been submitted", "thank you for applying", "application received")):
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
                locator = self._label_locator(page, field["label"])
                if locator.count() != 1:
                    return {"confirmed":False,"submitted":False,"kind":"changed_form","sanitized":"A reviewed form label is missing or ambiguous"}
                if field["type"] == "select-one":
                    locator.select_option(label=str(value))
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
                field = next((f for f in inspection["fields"] if f["type"] == "file" and upload["kind"] in f["label"].casefold()), None)
                if field:
                    path = Path(upload["path"])
                    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != upload["sha256"]:
                        return {"confirmed":False,"submitted":False,"kind":"changed_document","sanitized":"A reviewed package document changed"}
                    self._label_locator(page, field["label"]).set_input_files(str(path))
            refreshed = self._inspect_page(page)
            if refreshed["validation_errors"] or refreshed["unanswered"]:
                return {"confirmed":False,"submitted":False,"kind":"validation","sanitized":"Required fields or form validation changed after review"}
            form = {k:v for k,v in refreshed.items() if k in {"supported","variant","fields","unanswered","validation_errors","unsupported_controls","submit_controls"}}
            if expected_fingerprint and self._form_fingerprint(form) != expected_fingerprint:
                return {"confirmed":False,"submitted":False,"kind":"changed_form","sanitized":"The live form fingerprint no longer matches the human-reviewed snapshot"}
            controls = page.get_by_role("button", name=re.compile(r"^(submit application|submit)$", re.I))
            if controls.count() != 1:
                return {"confirmed":False,"submitted":False,"kind":"unsupported","sanitized":"A unique supported submission control was not found"}
            controls.click(timeout=15000)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            body = page.locator("body").inner_text(timeout=10000).casefold()
            if any(text in body for text in ("application has been submitted", "thank you for applying", "application received")):
                return {"confirmed":True,"submitted":True,"kind":"confirmation_page","sanitized":"Recognized Greenhouse application confirmation page"}
            keep_open = True
            self._contexts[session_id] = (manager, playwright, context, page)
            return {"confirmed":False,"submitted":True,"kind":"unknown","sanitized":"Submission action occurred but no affirmative confirmation was found"}
        finally:
            if not keep_open:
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
                locator = self._label_locator(page, field["label"])
                if field["type"] == "select-one":
                    locator.select_option(label=str(value))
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
                field = next((f for f in inspection["fields"] if f["type"] == "file" and upload["kind"] in f["label"].casefold()), None)
                if field:
                    self._label_locator(page, field["label"]).set_input_files(upload["path"])
            current = self._inspect_page(page)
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

