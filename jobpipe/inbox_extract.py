"""Bounded deterministic extraction from untrusted Gmail message payloads."""
from __future__ import annotations

import base64
from email.utils import parseaddr
from html.parser import HTMLParser
import re
from typing import Any
from .discovery_index import normalize_url

MAX_TEXT = 1024 * 1024
MAX_CANDIDATES = 50


class SafeHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.href: str | None = None
        self.link_text: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "head"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag in {"p", "div", "li", "br", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.link_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "head"} and self.hidden:
            self.hidden -= 1
            return
        if not self.hidden and tag == "a" and self.href:
            self.links.append((" ".join(" ".join(self.link_text).split()), self.href))
            self.href = None

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)
            if self.href:
                self.link_text.append(data)


def decode_message(message: dict[str, Any]) -> tuple[str, list[tuple[str, str]], bool]:
    texts: list[str] = []
    htmls: list[str] = []
    size = 0
    limited = False

    def visit(part: dict[str, Any], depth: int) -> None:
        nonlocal size, limited
        if depth > 10:
            limited = True
            return
        if "body" in part and not isinstance(part["body"], dict):
            limited = True
        body = part.get("body") if isinstance(part.get("body"), dict) else {}
        if part.get("filename") or body.get("attachmentId"):
            return
        mime = str(part.get("mimeType") or "").lower()
        data = body.get("data")
        if data and mime in {"text/plain", "text/html"}:
            try:
                if not isinstance(data, str) or len(data) > MAX_TEXT * 2:
                    limited = True
                    return
                raw = base64.b64decode(data + "=" * (-len(data) % 4), altchars=b"-_", validate=True)
                size += len(raw)
                if size > MAX_TEXT:
                    limited = True
                    return
                text = raw.decode("utf-8", errors="replace")
                (texts if mime == "text/plain" else htmls).append(text)
            except (ValueError, TypeError):
                limited = True
        if "parts" in part and not isinstance(part["parts"], list):
            limited = True
        parts = part.get("parts") if isinstance(part.get("parts"), list) else []
        for child in parts:
            if isinstance(child, dict):
                visit(child, depth + 1)

    if "payload" in message and not isinstance(message["payload"], dict):
        limited = True
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    visit(payload, 0)
    links: list[tuple[str, str]] = []
    html_text: list[str] = []
    for html in htmls:
        parser = SafeHTML()
        try:
            parser.feed(html)
            html_text.append("".join(parser.parts))
            links.extend(parser.links[:MAX_CANDIDATES * 5])
        except (ValueError, RecursionError):
            limited = True
    text = "\n".join(texts or html_text)
    if not links:
        prior = ""
        for line in text.splitlines():
            urls = re.findall(r"https?://[^\s<>\"']+", line)
            for url in urls[:MAX_CANDIDATES * 5 - len(links)]:
                label = line.replace(url, "").strip(" -|:<>\t") or prior
                links.append((label, url.rstrip(".,)>")))
            if line.strip() and not urls:
                prior = line.strip()[:250]
    return text[:MAX_TEXT], links, limited


def classify(sender: str, subject: str, text: str) -> tuple[str, list[str]]:
    content = " ".join((subject, text[:12000])).lower()
    rules = [
        ("rejection", r"\b(?:not (?:moving forward|selected|proceeding)|unfortunately.{0,80}(?:application|position|role)|(?:your )?application.{0,80}(?:unsuccessful|not successful|not selected|declined)|decided to (?:pursue|move forward with) other candidates)\b"),
        ("interview_invitation", r"\b(?:invite you (?:to|for) (?:an? )?interview|schedule (?:an? |your )?interview|interview invitation)\b"),
        ("assessment_invitation", r"\b(?:complete (?:an? |the |your )?(?:(?:online|technical|coding) )?(?:assessment|coding challenge)|assessment invitation|invite you to (?:an? )?(?:(?:online|technical) )?assessment)\b"),
        ("application_confirmation", r"\b(?:received your application|application (?:has been |was )?received|thank you for (?:applying|your application)|thanks for applying)\b"),
        ("offer", r"\b(?:offer you (?:the |a )?(?:position|role)|offer of employment|employment offer)\b"),
        ("followup_request", r"\b(?:please (?:provide|send|confirm).{0,80}(?:application|availability|resume|résumé)|additional information (?:is )?required)\b"),
        ("job_alert", r"\b(?:job alert|jobs for you|new jobs (?:for|matching)|jobs matching your)\b"),
        ("freelance_invitation", r"\b(?:freelance (?:opportunity|project|contract)|invite you to (?:a |this )?project)\b"),
        ("recruiter_outreach", r"\b(?:recruiter|recruiting|staffing|my client|our client).{0,160}\b(?:role|position|opportunity|contract|job)\b"),
    ]
    for category, pattern in rules:
        match = re.search(pattern, content, re.I | re.S)
        if match:
            return category, ["matched employment phrase: " + " ".join(match.group(0).split())[:120]]
    address = parseaddr(sender)[1].casefold()
    domain = address.rpartition("@")[2]
    if (domain == "linkedin.com" or domain.endswith(".linkedin.com")) and re.search(r"\b(?:jobs|roles|opportunities)\b", subject, re.I):
        return "job_alert", ["recognized job-alert sender and subject"]
    if re.search(r"(?:recruit|staffing|talent)", address) and re.search(r"\b(?:role|position|contract|project|job|opportunity)\b", content):
        return "recruiter_outreach", ["recruiter sender and employment context"]
    if re.search(r"\b(?:your application|your candidacy|job opportunity)\b", content):
        return "other_employment", ["employment context requires review"]
    return "unrelated", []


def extract(message: dict[str, Any]) -> dict[str, Any]:
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    raw_headers = payload.get("headers") if isinstance(payload.get("headers"), list) else []
    headers = {str(h.get("name", "")).lower(): str(h.get("value", "")) for h in raw_headers if isinstance(h, dict)}
    subject, sender = headers.get("subject", "")[:500], headers.get("from", "")[:500]
    text, links, limited = decode_message(message)
    category, evidence = classify(sender, subject, text)
    candidates: list[dict[str, Any]] = []
    if category == "job_alert":
        for label, url in links:
            label = " ".join(label.split())[:250]
            if not normalize_url(url):
                continue
            if not label or len(label) < 4 or re.search(r"^(?:view|apply|unsubscribe|privacy|settings|see all|learn more|logo)\b", label, re.I):
                continue
            if not re.search(r"\b(?:engineer|developer|analyst|specialist|support|technician|contractor|architect|manager|consultant|designer|scientist|evaluator|automation|operator)\b", label, re.I):
                continue
            # Recognize explicit title/company separators only; never infer a company.
            parts = re.split(r"\s+(?:at|@|\|)\s+", label, maxsplit=1, flags=re.I)
            candidates.append({"title": parts[0], "company": parts[1] if len(parts) > 1 else None,
                               "source_url": url, "lead_type": "unverified_job_lead"})
            if len(candidates) >= MAX_CANDIDATES:
                limited = True
                break
    elif category in {"recruiter_outreach", "freelance_invitation"}:
        title_match = re.search(r"(?:role|position|opportunity|project)\s*[:\-]\s*([^\n]{4,180})", text, re.I)
        salary = re.search(r"(?:\$\s?[\d,.]+\s*(?:[-–]\s*\$?\s?[\d,.]+)?\s*(?:/\s*(?:hr|hour|year)|per\s+(?:hour|year))?)", text, re.I)
        relevant_lines = [line.strip() for line in text.splitlines()
                          if re.search(r"\b(?:role|position|contract|salary|compensation|rate|remote|onsite|hybrid|duration|project|client|experience)\b|\$", line, re.I)]
        excerpt = " ".join(" ".join(relevant_lines).split())[:2000]
        excerpt = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[email redacted]", excerpt)
        candidates.append({"title": title_match.group(1).strip() if title_match else None,
                           "description": excerpt or None,
                           "salary_text": salary.group(0) if salary else None,
                           "lead_type": "unverified_job_lead" if title_match else "general_recruiter_outreach"})
    return {"sender": sender, "subject": subject, "classification": category,
            "evidence": evidence, "candidates": candidates, "limited": limited}
