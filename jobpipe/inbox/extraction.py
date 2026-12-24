"""Bounded deterministic extraction from untrusted Gmail message payloads."""
from __future__ import annotations

import base64
import html
from email.utils import parseaddr
from html.parser import HTMLParser
import re
from typing import Any
from jobpipe.discovery.providers.normalization import utc_date
from jobpipe.discovery.index import _alert_identity, normalize_url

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
            if self.href:
                self.link_text.append("\n")
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.link_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "head"} and self.hidden:
            self.hidden -= 1
            return
        if not self.hidden and tag == "a" and self.href:
            self.links.append(("".join(self.link_text).strip(), self.href))
            self.href = None

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)
            if self.href:
                self.link_text.append(data)


class AlertCards(HTMLParser):
    """Read explicitly marked card containers without crossing card boundaries."""
    CARD_CLASSES = {"job-card", "job-alert-card", "job-card-container"}
    FIELD_CLASSES = {"job-title": "title", "job-card-title": "title", "company": "company",
                     "company-name": "company", "job-company": "company", "job-location": "location",
                     "location": "location", "employment-type": "employment_type"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str | None, bool]] = []
        self.card: dict[str, Any] | None = None
        self.cards: list[tuple[str, str]] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "head"}:
            self.hidden += 1
        classes = set((dict(attrs).get("class") or "").lower().split())
        root = not self.hidden and self.card is None and bool(classes & self.CARD_CLASSES)
        if root:
            self.card = {"fields": {}, "links": []}
        field = next((self.FIELD_CLASSES[c] for c in sorted(classes) if c in self.FIELD_CLASSES), None)
        if tag not in {"br", "img", "hr", "meta", "input", "link"}:
            self.stack.append((tag, field, root))
        if self.card is not None and not self.hidden and tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.card["links"].append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "head"} and self.hidden:
            self.hidden -= 1
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, _, root = self.stack.pop()
        if root and self.card is not None:
            fields = {k: " ".join("".join(v).split()) for k, v in self.card["fields"].items()}
            links = list(dict.fromkeys(u for u in self.card["links"] if normalize_url(u)))
            if fields.get("title") and len(links) == 1:
                label = "\n".join([fields["title"]] + [prefix + fields[k] for k, prefix in (("company", "🏢 "), ("location", "📍 "), ("employment_type", "📄 ")) if fields.get(k)])
                self.cards.append((label, links[0]))
            self.card = None

    def handle_data(self, data: str) -> None:
        if self.card is None or self.hidden:
            return
        field = next((item[1] for item in reversed(self.stack) if item[1]), None)
        if field:
            self.card["fields"].setdefault(field, []).append(data)


class MarkedCards(HTMLParser):
    """Associate explicitly marked fields with a single title link in a container."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[dict[str, Any]] = []
        self.cards: list[tuple[str, str]] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "head"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag in {"br", "img", "hr", "meta", "input", "link"}:
            if tag == "br":
                self.handle_data("\n")
            return
        href = dict(attrs).get("href") if tag == "a" else None
        self.stack.append({"tag": tag, "text": "", "links": [], "href": href})

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "head"} and self.hidden:
            self.hidden -= 1
            return
        if self.hidden or not self.stack or self.stack[-1]["tag"] != tag:
            return
        node = self.stack.pop()
        if node["href"] and normalize_url(node["href"]):
            node["links"].append((node["text"].strip(), node["href"]))
        text = node["text"]
        if text.count("🏢") == 1 and text.count("📍") == 1 and len(node["links"]) == 1:
            label, url = node["links"][0]
            prefix = " ".join(text.split("🏢", 1)[0].split())
            linked = " ".join(label.split())
            if linked and prefix.startswith(linked) and not any(item[1] == url for item in self.cards):
                self.cards.append((text, url))
        if self.stack:
            parent = self.stack[-1]
            parent["text"] = (parent["text"] + " " + text)[:4000]
            parent["links"].extend(node["links"][:MAX_CANDIDATES * 5])

    def handle_data(self, data: str) -> None:
        if self.stack and not self.hidden:
            self.stack[-1]["text"] = (self.stack[-1]["text"] + data)[:4000]


def decode_message(message: dict[str, Any]) -> tuple[str, list[tuple[str, str]], bool]:
    """Decode bounded plain-text/HTML bodies and candidate links from Gmail data.

    Attachments are ignored. MIME nesting is capped at ten levels and decoded
    body text is capped by ``MAX_TEXT``; malformed or oversized parts mark the
    result limited instead of causing unbounded parsing.

    Args:
        message: Gmail message resource mapping.

    Returns:
        Combined text, normalized candidate links, and a flag indicating that
        content was skipped or truncated.
    """
    # 1. Visit only bounded MIME bodies; refusing attachments and excessive
    #    nesting keeps extraction local and limits the amount of untrusted text.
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
        cards = AlertCards()
        marked = MarkedCards()
        try:
            parser.feed(html)
            cards.feed(html)
            marked.feed(html)
            html_text.append("".join(parser.parts))
            card_urls = {url for _, url in cards.cards}
            marked_cards = [item for item in marked.cards if item[1] not in card_urls]
            card_urls.update(url for _, url in marked_cards)
            links.extend((cards.cards + marked_cards + [link for link in parser.links if link[1] not in card_urls])[:MAX_CANDIDATES * 5])
        except (ValueError, RecursionError):
            limited = True
    text = "\n".join(texts or html_text)
    if not links or texts:
        prior = ""
        block: list[str] = []
        text_links: list[tuple[str, str]] = []
        for line in text.splitlines():
            if not line.strip():
                block = []
                continue
            urls = re.findall(r"https?://[^\s<>\"']+", line)
            for url in urls[:MAX_CANDIDATES * 5 - len(text_links)]:
                label = line.replace(url, "").strip(" -|:<>\t") or prior
                if block and any(re.match(r"^(?:🏢|📍|📄|company:|location:|employment type:)", part, re.I) for part in block):
                    label = "\n".join(block)
                text_links.append((label, url.rstrip(".,)>")))
                block = []
            if line.strip() and not urls:
                prior = line.strip()[:250]
                block.append(prior)
        if not links:
            links = text_links
        else:
            # Alternative MIME parts may carry richer card fields. Associate only
            # a unique matching posting URL/ID and consistent title and fields.
            for label, url in text_links:
                rich = normalize_card(label, url)
                if not rich.get("company") or not rich.get("location"):
                    continue
                identity = _alert_identity(normalize_url(url))
                matches = [i for i, (_, href) in enumerate(links)
                           if (identity and _alert_identity(normalize_url(href)) == identity)
                           or (normalize_url(url) and normalize_url(url) == normalize_url(href))]
                if len(matches) != 1:
                    continue
                i = matches[0]
                old_label, old_url = links[i]
                old = normalize_card(old_label, old_url)
                def same(a: Any, b: Any) -> bool:
                    return " ".join(str(a or "").casefold().split()) == " ".join(str(b or "").casefold().split())
                old_title = old.get("title") or ""
                rich_title = rich.get("title") or ""
                logo_title = rich_title + " " + rich["company"][0]
                if not (same(old_title, rich_title) or same(old_title, logo_title)
                        or re.match(r"^(?:view|apply)\b", old_title, re.I)):
                    continue
                if any(old.get(field) and rich.get(field) and not same(old[field], rich[field])
                       for field in ("company", "location", "employment_type")):
                    continue
                if not old.get("company") or not old.get("location"):
                    links[i] = (label, old_url)
    return text[:MAX_TEXT], links, limited


def classify(sender: str, subject: str, text: str) -> tuple[str, list[str]]:
    """Classify one message using the fixed local rule set.

    Args:
        sender: Message sender text.
        subject: Message subject text.
        text: Bounded decoded body text.

    Returns:
        A registered event category and the matching rule evidence. Matching is
        deterministic and does not change application or inbox state.
    """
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


def normalize_card(label: str, url: str) -> dict[str, Any]:
    """Extract only explicit card fields; never infer an employer from the sender."""
    raw = html.unescape(label)
    lines = [" ".join(line.split()) for line in raw.splitlines() if line.strip()]
    # Emoji boundaries are useful even when an HTML anchor flattens the card.
    lines = [piece.strip() for line in lines for piece in re.split(r"(?=[🏢📍📄🕐])", line) if piece.strip()]
    title = lines[0] if lines else ""
    fields: dict[str, Any] = {}
    field_patterns = (
        (r"^(?:🏢|company:)\s*", "company"), (r"^(?:📍|location:)\s*", "location"),
        (r"^(?:📄|employment type:)\s*", "employment_type"),
        (r"^(?:salary:|compensation:)\s*", "salary_text"),
        (r"^posted:\s*", "posted_at"), (r"^requirements:\s*", "requirements"),
    )
    for line in lines[1:]:
        for pattern, name in field_patterns:
            if re.match(pattern, line, re.I):
                value = re.sub(pattern, "", line, flags=re.I).strip()
                fields[name] = utc_date(value) if name == "posted_at" else value or None
    ambiguous_initial = False
    if fields.get("company") and "🏢" in raw:
        initial = re.search(r"\s+([A-Za-z])$", title)
        if initial and initial.group(1).casefold() == fields["company"][0].casefold():
            # Roman level I after a role name is a meaningful title suffix.
            if initial.group(1).casefold() == "i" and re.search(r"\b(?:engineer|developer|analyst|specialist|consultant)\s+i$", title, re.I):
                ambiguous_initial = True
            else:
                title = title[:initial.start()].rstrip()
        elif initial:
            ambiguous_initial = True
    flags = []
    if ambiguous_initial:
        flags.append("ambiguous_logo_initial")
    if re.search(r"🏢|📍|🕐|\b(?:view this role|apply now)\b", title, re.I):
        flags.append("title_contamination")
    if not fields.get("company"):
        flags.append("missing_company")
    if not fields.get("location"):
        flags.append("missing_location")
    remote_text = " ".join([title, str(fields.get("location") or "")])
    remote = re.search(r"\b(remote|hybrid|on[ -]?site)\b", remote_text, re.I)
    if remote:
        fields["remote_type"] = remote.group(1).lower()
        fields["remote"] = fields["remote_type"] == "remote"
    method = ("linkedin_card_parser" if _alert_identity(normalize_url(url)) else
              "vaia_card_parser" if any(x in raw for x in ("🏢", "📍", "📄")) else "generic_link_parser")
    provenance = {key: {"source_type": "gmail", "extraction_method": method, "evidence_status": "email_derived_unverified"}
                  for key, value in {"title": title, **fields}.items() if value}
    return {"title": title, **fields, "source_url": url, "lead_type": "unverified_job_lead",
            "extraction_method": method, "extraction_version": "0.3.2.1", "quality_flags": flags,
            "extraction_field_provenance": provenance}


def extract(message: dict[str, Any]) -> dict[str, Any]:
    """Extract bounded, explicitly unverified job leads from one message.

    Args:
        message: Gmail message resource mapping.

    Returns:
        Sender, subject, classification evidence, candidate records, and a
        truncation flag. Extracted leads retain provenance and never become
        verified applicant facts or application status changes.
    """
    # 1. Normalize headers and bounded body evidence before classifying; every
    #    candidate below is derived only from that inspected message content.
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    raw_headers = payload.get("headers") if isinstance(payload.get("headers"), list) else []
    headers = {str(h.get("name", "")).lower(): str(h.get("value", "")) for h in raw_headers if isinstance(h, dict)}
    subject, sender = headers.get("subject", "")[:500], headers.get("from", "")[:500]
    text, links, limited = decode_message(message)
    category, evidence = classify(sender, subject, text)
    candidates: list[dict[str, Any]] = []
    if category == "job_alert":
        for label, url in links:
            label = label[:2000]
            if not normalize_url(url):
                continue
            if not label or len(label) < 4 or re.search(r"^(?:view|apply|unsubscribe|privacy|settings|see all|learn more|logo)\b", label, re.I):
                continue
            # Identified listing permalinks can carry any occupation. Generic
            # mail links still need card structure or a job-title signal.
            if not (_alert_identity(normalize_url(url)) or re.search(r"(?:🏢|company:|\s(?:at|@)\s)", label, re.I)
                    or re.search(r"\b(?:engineer|developer|analyst|specialist|support|technician|contractor|architect|manager|consultant|designer|scientist|evaluator|automation|operator)\b", label, re.I)):
                continue
            # Recognize explicit title/company separators only; never infer a company.
            candidate = normalize_card(label, url)
            if not candidate.get("company"):
                parts = re.split(r"\s+(?:at|@|\|)\s+", candidate["title"], maxsplit=1, flags=re.I)
                candidate["title"] = parts[0]
                if len(parts) > 1:
                    candidate["company"] = parts[1]
                    candidate["quality_flags"].remove("missing_company")
                    candidate["extraction_field_provenance"]["company"] = {"source_type": "gmail", "extraction_method": candidate["extraction_method"], "evidence_status": "email_derived_unverified"}
            candidates.append(candidate)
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
