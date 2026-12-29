"""Deterministic cross-channel opportunity duplicate evidence.

URL novelty, document identity, producer record identity, and actual opportunity
identity are separate. This module only proposes reviewable matches; it never
merges records, allocates IDs, or changes application history.
"""
from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "l.l.c", "ltd", "limited", "corp", "corporation",
    "co", "company", "gmbh", "mbh", "ag", "sa", "s.a", "srl", "s.r.l", "bv", "b.v",
    "plc", "llp", "lp", "pte", "pvt", "private", "group", "holdings", "holding",
    "software", "technologies", "technology", "tech", "labs", "lab", "solutions",
}
REMOTE_TOKENS = {"remote", "worldwide", "global", "anywhere", "telecommute", "wfh"}
LOCATION_NOISE = {"remote", "hybrid", "onsite", "on-site", "work", "from", "home", "usa", "us", "united", "states", "uk", "united", "kingdom", "canada", "germany", "poland", "india", "japan", "spain", "estonia", "israel"}


def _words(value: Any) -> list[str]:
    """Normalize text into lowercase alphanumeric tokens."""
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower())
    return [token for token in text.split() if token]


def normalize_company(value: Any) -> str:
    """Return a conservative employer comparison key without legal suffixes.

    This is a review aid, not canonical employer resolution: different
    subsidiaries and staffing agencies remain separate official identities.
    """
    tokens = _words(value)
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens) or " ".join(_words(value))


TITLE_NOISE = {"remote", "hybrid", "onsite", "on-site", "f", "m", "d", "w", "x", "fulltime", "full-time"}


def normalize_title(value: Any) -> str:
    """Normalize a posting title for deterministic similarity comparisons."""
    tokens = []
    for token in _words(value):
        if token in TITLE_NOISE:
            continue
        tokens.append(token)
    return " ".join(tokens)


def normalize_location(value: Any) -> list[str]:
    """Return normalized location tokens for compatibility evidence."""
    return _words(value)


def title_similarity(left: Any, right: Any) -> float:
    """Return a 0–1 normalized title similarity ratio."""
    a, b = normalize_title(left), normalize_title(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def location_relation(left: Any, right: Any) -> str:
    """Classify two location strings as same, compatible, different, or unknown."""
    a, b = normalize_location(left), normalize_location(right)
    if not a or not b:
        return "unknown"
    if set(a) & REMOTE_TOKENS and set(b) & REMOTE_TOKENS:
        return "compatible_remote"
    if a == b or " ".join(a) == " ".join(b):
        return "same"
    a_words, b_words = set(a) - LOCATION_NOISE, set(b) - LOCATION_NOISE
    if a_words and b_words and a_words & b_words:
        return "compatible"
    if (set(a) & REMOTE_TOKENS) or (set(b) & REMOTE_TOKENS):
        return "compatible_remote"
    return "different"


def canonical_url(value: Any) -> str | None:
    """Normalize an HTTP(S) posting URL for exact comparison only."""
    if not value:
        return None
    try:
        parts = urlsplit(str(value).strip())
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return None
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in {"ref", "source", "trk", "src"}]
        path = parts.path.rstrip("/") or "/"
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "&".join(f"{k}={v}" for k, v in query), ""))
    except ValueError:
        return None


def requisition_identifiers(urls: list[str | None], provider: str | None = None,
                           external_id: str | None = None) -> list[str]:
    """Extract stable requisition/postings identifiers from URLs and provider fields."""
    found: set[str] = set()
    provider = str(provider or "").lower()
    if provider in {"greenhouse", "lever"} and external_id:
        found.add(f"{provider}:{str(external_id).strip().lower()}")
    for url in urls:
        if not url:
            continue
        try:
            parts = urlsplit(str(url))
        except ValueError:
            continue
        host = (parts.hostname or "").lower()
        path = parts.path or ""
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        for key in ("gh_jid", "jobId", "job_id", "requisitionId", "requisition_id", "reqId", "req"):
            if query.get(key) and re.fullmatch(r"[0-9A-Za-z_-]{3,64}", str(query[key])):
                found.add(f"req:{query[key]}")
        match = re.search(r"/(?:jobs|job|positions|position|openings|opening)/(?:[^/]*-)?(\d{4,})(?:/|$)", path)
        if match:
            if "greenhouse" in host:
                board = path.strip("/").split("/")[0] if path.strip("/") else "board"
                found.add(f"greenhouse:{board}:{match.group(1)}")
            else:
                found.add(f"job-number:{match.group(1)}")
        match = re.search(r"/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:/|$)", path)
        if match:
            prefix = "lever" if "lever" in host else "ashby" if "ashby" in host else "uuid"
            found.add(f"{prefix}:{match.group(1).lower()}")
    return sorted(found)


def opportunity_profile(facts: dict[str, Any], *, source_url: str | None = None,
                        apply_url: str | None = None) -> dict[str, Any]:
    """Build comparison fields from one stored observation facts mapping."""
    urls = [value for value in (source_url, apply_url, facts.get("source_url"), facts.get("apply_url"), facts.get("review_url")) if value]
    return {
        "employer": facts.get("company") or facts.get("employer"),
        "title": facts.get("title"),
        "location": facts.get("location"),
        "source_urls": sorted(set(filter(None, (canonical_url(url) for url in urls)))),
        "source_url": source_url or facts.get("source_url"),
        "apply_url": apply_url or facts.get("apply_url"),
        "provider": facts.get("provider"),
        "external_id": facts.get("external_id"),
        "requisition_ids": requisition_identifiers(urls, facts.get("provider"), facts.get("external_id")),
        "source_ids": sorted(set(facts.get("sources") or [])),
        "record_ids": facts.get("producer_record_ids") or [],
    }


def match_opportunity_profiles(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """Compare two opportunity profiles and return reviewable duplicate evidence.

    Args:
        left: Profile mapping with employer, title, location, URLs and identifiers.
        right: Second profile mapping in the same shape.

    Returns:
        A deterministic mapping with ``match`` boolean, ``strength``
        (``exact``, ``strong``, ``potential``, or ``none``), human-readable
        ``evidence`` strings, and the fields compared. No automatic merge is
        implied; callers retain both discoveries for review.
    """
    evidence: list[str] = []
    matched_fields: dict[str, Any] = {}
    left_urls = set(left.get("source_urls") or filter(None, [canonical_url(left.get("source_url")), canonical_url(left.get("apply_url"))]))
    right_urls = set(right.get("source_urls") or filter(None, [canonical_url(right.get("source_url")), canonical_url(right.get("apply_url"))]))
    shared_urls = sorted(left_urls & right_urls)
    left_ids = set(left.get("requisition_ids") or requisition_identifiers([left.get("source_url"), left.get("apply_url")], left.get("provider"), left.get("external_id")))
    right_ids = set(right.get("requisition_ids") or requisition_identifiers([right.get("source_url"), right.get("apply_url")], right.get("provider"), right.get("external_id")))
    shared_ids = sorted(left_ids & right_ids)
    provider_match = bool(left.get("provider") and left.get("provider") == right.get("provider")
                          and left.get("external_id") and left.get("external_id") == right.get("external_id"))
    if provider_match:
        matched_fields["provider_identity"] = {"provider": left.get("provider"), "external_id": left.get("external_id")}
        evidence.append("matching provider and external posting identifier")
    if shared_urls:
        matched_fields["canonical_urls"] = shared_urls
        evidence.append("matching normalized posting URL identity")
    if shared_ids:
        matched_fields["requisition_identifiers"] = shared_ids
        evidence.append("matching requisition/posting identifier: " + ", ".join(shared_ids))
    left_company = normalize_company(left.get("employer"))
    right_company = normalize_company(right.get("employer"))
    company_match = bool(left_company and left_company == right_company)
    # A core prefix equality covers labels such as "Kraken Tech" vs "Kraken"
    # while keeping unrelated short labels separate.
    if not company_match and left_company and right_company:
        prefix_match = (len(left_company) >= 4 and
                        (left_company.startswith(right_company + " ") or right_company.startswith(left_company + " ")))
        company_match = prefix_match
    similarity = title_similarity(left.get("title"), right.get("title"))
    location = location_relation(left.get("location"), right.get("location"))
    if company_match:
        matched_fields["employer"] = {"left": left.get("employer"), "right": right.get("employer"),
                                      "normalized": left_company}
    if similarity >= 0.80:
        matched_fields["title"] = {"left": left.get("title"), "right": right.get("title"),
                                   "similarity": round(similarity, 4)}
    if location in {"same", "compatible", "compatible_remote"}:
        matched_fields["location"] = {"left": left.get("location"), "right": right.get("location"),
                                      "relation": location}
    if provider_match or shared_urls:
        strength = "exact"
    elif shared_ids:
        strength = "strong"
        evidence.append("shared requisition identifier; identity still unconfirmed")
    elif company_match and similarity >= 0.85:
        strength = "strong" if location == "same" else "potential"
        evidence.append("normalized employer and title similarity" +
                        (" with matching location" if location == "same" else " without confirmed location match"))
        evidence.append("identity unconfirmed; review before any merge")
    elif company_match and similarity >= 0.80 and location == "same":
        strength = "potential"
        evidence.append("normalized employer, similar title, and matching location")
        evidence.append("identity unconfirmed; review before any merge")
    elif not company_match and similarity >= 0.92 and location == "same" and left_company and right_company:
        strength = "potential"
        evidence.append("near-identical title and matching location with differing employer labels")
        evidence.append("identity unconfirmed; review before any merge")
    else:
        strength = "none"
    # Conflicts are retained as evidence rather than merged.
    if strength != "none" and location == "different":
        evidence.append("locations differ; retain separate records until review")
    if left.get("provider") and right.get("provider") and left.get("external_id") and right.get("external_id") and provider_match is False and left.get("provider") == right.get("provider"):
        if left.get("external_id") != right.get("external_id"):
            evidence.append("different provider external identifiers for the same provider")
    return {"match": strength != "none", "strength": strength, "evidence": list(dict.fromkeys(evidence)),
            "matched_fields": matched_fields,
            "compared": {"employer_equal": company_match, "title_similarity": round(similarity, 4),
                         "location_relation": location, "shared_urls": bool(shared_urls),
                         "shared_identifiers": bool(shared_ids)}}


def review_evidence(profile_left: dict[str, Any], profile_right: dict[str, Any]) -> str:
    """Render one deterministic evidence line for a potential duplicate pair."""
    result = match_opportunity_profiles(profile_left, profile_right)
    if not result["match"]:
        return "unrelated identity evidence"
    parts = list(result["evidence"])
    if result["compared"]["title_similarity"]:
        parts.append(f"title similarity {result['compared']['title_similarity']:.2f}")
    if not any(word in " ".join(parts).lower() for word in ("unconfirmed", "conflict", "differ")):
        parts.append("identity unconfirmed")
    return "; ".join(parts)
