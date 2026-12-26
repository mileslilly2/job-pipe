"""Validate, stage, and index Neon Crawler structured employment exports.

The producer's fixed v1 schemas are bundled locally. Validation never fetches
URLs or opens the Job-Pipe workspace, and integrity hashes do not authenticate
an export's publisher.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from jobpipe.discovery.external_contracts import ExternalAcquisitionError, check_staged_references

_ROOT = Path(__file__).parent
_SCHEMA = json.loads((_ROOT / "structured-export-v1.schema.json").read_text())
_DOMAIN = {name: json.loads((_ROOT / f"record-{name}-v1.json").read_text())
           for name in ("employment", "funding")}
_VALIDATORS = {kind: Draft202012Validator({"$defs": _SCHEMA["$defs"], "$ref": f"#/$defs/{kind}"},
                                       format_checker=FormatChecker())
               for kind in ("manifest", "attempt", "record")}
_STREAMS = ("attempts", "records")


def _canonical(value: Any) -> bytes:
    """Encode producer canonical JSON, including its terminating newline."""
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False) + "\n").encode("ascii")


def _read_json(raw: bytes) -> Any:
    """Reject ambiguous or noncanonical JSON, including duplicate keys."""
    try:
        value = json.loads(raw)
        if _canonical(value) != raw:
            raise ValueError("noncanonical JSON")
        return value
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ExternalAcquisitionError("invalid canonical structured JSON") from exc


def _identity(*parts: Any) -> str:
    """Derive the producer's domain-separated identity from a canonical tuple."""
    return hashlib.sha256(_canonical(parts)[:-1]).hexdigest()


def _validate(kind: str, value: Any) -> None:
    """Apply the producer-owned envelope schema without echoing untrusted data."""
    error = next(_VALIDATORS[kind].iter_errors(value), None)
    if error:
        raise ExternalAcquisitionError(f"invalid structured {kind} schema ({error.validator})")


def _valid_url(value: str) -> bool:
    """Reject ambiguous HTTP URLs and producer-noncanonical authority forms."""
    try:
        if not value.isascii() or re.search(r"[\x00-\x20\x7f\\]", value):
            return False
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
        return bool(parts.scheme in {"http", "https"} and host and not parts.username and not parts.password
                    and not parts.fragment and parts.path.startswith("/") and parts.netloc == parts.netloc.lower()
                    and not host.endswith(".") and "%" not in host and ".." not in host
                    and port != 0 and port != {"http": 80, "https": 443}[parts.scheme]
                    and not parts.netloc.endswith(":") and not re.search(r"(?:^|/)\.{1,2}(?:/|$)", parts.path))
    except ValueError:
        return False


def _check_row(stream: str, row: dict[str, Any], crawl_id: str, attempts: dict[str, dict[str, Any]]) -> None:
    """Check producer identities and evidence consistency for one stream row."""
    # 1. Validate the envelope, source provenance and versioned extractor identity.
    kind = "attempt" if stream == "attempts" else "record"
    _validate(kind, row)
    source, extractor = row["source"], row["extractor"]
    try:
        timestamps = [datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (source["acquired_at"], row["extracted_at"])]
        source_valid = _valid_url(source["source_url"])
        time_valid = all(value.utcoffset() == timedelta(0) for value in timestamps)
    except ValueError:
        source_valid = time_valid = False
    if source["crawl_id"] != crawl_id or (source["retained"] and not source["content_hash"]) or not source_valid or not time_valid:
        raise ExternalAcquisitionError("invalid structured acquisition reference")
    if extractor["schema"] not in _DOMAIN or extractor["schema_version"] != 1:
        raise ExternalAcquisitionError("unsupported structured record schema")
    attempt_id = _identity("extraction-v1", source["acquisition_id"], extractor["id"],
                           extractor["version"], extractor["schema"], extractor["schema_version"],
                           row["config_hash"], row["revision"])
    if kind == "attempt":
        if row["id"] != attempt_id or ((row["record_count"] == 0) != (row["status"] in {"unsupported", "failed"})):
            raise ExternalAcquisitionError("invalid extraction identity or status")
        attempts[attempt_id] = row
        return
    if row["extraction_id"] != attempt_id or row["id"] != _identity("structured-record-v1", attempt_id, row["locator"]) or not source["retained"]:
        raise ExternalAcquisitionError("invalid structured record identity")
    attempt = attempts.get(attempt_id)
    if attempt and (any(attempt[key] != row[key] for key in ("source", "extractor", "extracted_at", "config_hash", "revision")) or (attempt["status"] == "success" and row["validation"] != "valid") or (attempt["status"] == "invalid" and row["validation"] != "invalid")):
        raise ExternalAcquisitionError("extraction reference mismatch")
    # 2. Check each normalized domain value against its selected field evidence.
    schema = _DOMAIN[extractor["schema"]]
    values, evidence = row["values"], row["evidence"]
    if values.keys() != schema["properties"].keys() or evidence.keys() - values.keys():
        raise ExternalAcquisitionError("invalid structured domain fields")
    for field, value in values.items():
        selected = [entry["normalized"] for entry in evidence.get(field, []) if entry["selected"]]
        if selected != ([] if value is None else [value]):
            raise ExternalAcquisitionError("selected field provenance mismatch")
        if (value is not None or field not in schema["required"]) and not Draft202012Validator(schema["properties"][field], format_checker=FormatChecker()).is_valid(value):
            raise ExternalAcquisitionError("invalid structured domain value")
    destination = values.get("application_url")
    if destination and not _valid_url(destination):
        raise ExternalAcquisitionError("invalid structured application URL")
    missing = {key for key in schema["required"] if values[key] is None}
    status = "valid" if not missing else "invalid" if missing & evidence.keys() else "partial"
    if row["validation"] != status or (row["assessment"] == "individual" and (status != "valid" or not values.get("description"))):
        raise ExternalAcquisitionError("inconsistent structured validation status")


def validate_bundle(path: str | Path) -> dict[str, Any]:
    """Validate one bounded structured export without touching workspace state.

    Args:
        path: Local directory containing exactly one producer export slice.
    Returns:
        Manifest, stream counts, cursor ranges, and checksum-file digest.
    Raises:
        ExternalAcquisitionError: The inventory, schema, identity, or bytes are invalid.
    """
    # 1. Establish a fixed, bounded inventory before trusting manifest paths.
    root = Path(path).expanduser()
    names = {"manifest.json", "checksums.sha256", *(f"{s}.jsonl" for s in _STREAMS)}
    if root.is_symlink() or not root.is_dir():
        raise ExternalAcquisitionError("structured bundle must be a real directory")
    members = list(root.iterdir())
    if {item.name for item in members} != names or any(item.is_symlink() or not item.is_file() for item in members):
        raise ExternalAcquisitionError("invalid structured bundle inventory")
    if any(item.stat().st_size > (64 * 1024 * 1024 if item.suffix == ".jsonl" else 8192) for item in members):
        raise ExternalAcquisitionError("structured bundle member exceeds size limit")
    manifest_bytes = (root / "manifest.json").read_bytes()
    manifest = _read_json(manifest_bytes)
    _validate("manifest", manifest)
    try:
        stamp = datetime.fromisoformat(manifest["crawl_created_at"].replace("Z", "+00:00"))
        if stamp.utcoffset() != timedelta(0):
            raise ValueError("timestamp is not UTC")
    except ValueError as exc:
        raise ExternalAcquisitionError("invalid structured crawl timestamp") from exc
    digests = {name: manifest["files"][name]["sha256"] for name in ("attempts.jsonl", "records.jsonl")}
    digests["manifest.json"] = hashlib.sha256(manifest_bytes).hexdigest()
    expected = "".join(f"{digests[name]}  {name}\n" for name in sorted(digests)).encode("ascii")
    checks = (root / "checksums.sha256").read_bytes()
    if checks != expected:
        raise ExternalAcquisitionError("structured checksum inventory mismatch")
    # 2. Verify canonical bytes, independent cursor intervals and row identities.
    attempts: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    per_attempt: dict[str, int] = {}
    for stream in _STREAMS:
        item = manifest["files"][f"{stream}.jsonl"]
        previous, count, size = item["after"], 0, 0
        digest = hashlib.sha256()
        identities: set[str] = set()
        with (root / f"{stream}.jsonl").open("rb") as handle:
            while line := handle.readline(1024 * 1024 + 1):
                count += 1
                size += len(line)
                if count > manifest["limit"] or len(line) > 1024 * 1024 or not line.endswith(b"\n"):
                    raise ExternalAcquisitionError("structured stream exceeds limits")
                entry = _read_json(line)
                if not isinstance(entry, dict) or entry.keys() != {"cursor", "data"} or type(entry["cursor"]) is not int or not previous < entry["cursor"] <= item["next_after"]:
                    raise ExternalAcquisitionError("invalid structured cursor sequence")
                row = entry["data"]
                _check_row(stream, row, manifest["crawl_id"], attempts)
                if stream == "records" and row["extraction_id"] in attempts:
                    extraction_id = row["extraction_id"]
                    per_attempt[extraction_id] = per_attempt.get(extraction_id, 0) + 1
                    if per_attempt[extraction_id] > attempts[extraction_id]["record_count"]:
                        raise ExternalAcquisitionError("structured extraction record count conflicts")
                if row["id"] in identities:
                    raise ExternalAcquisitionError("duplicate structured identity")
                identities.add(row["id"])
                previous = entry["cursor"]
                digest.update(line)
        if (previous, count, size, digest.hexdigest()) != (item["next_after"], item["count"], item["bytes"], item["sha256"]):
            raise ExternalAcquisitionError("structured stream integrity mismatch")
        counts[stream] = count
    return {"valid": True, "manifest": manifest, "counts": counts,
            "bundle_sha256": hashlib.sha256(checks).hexdigest()}


def _rows(path: Path):
    """Yield already validated stream payloads, retaining their producer identities."""
    with path.open("rb") as handle:
        for line in handle:
            yield _read_json(line)["data"]



def import_bundle(path: str | Path) -> dict[str, Any]:
    """Stage a verified slice and advance both stream cursors atomically.

    Identical receipts replay without changing state. Existing identities must
    have identical canonical payloads; cursor gaps or mutations roll back all
    changes. Missing acquisition or extraction references remain unresolved.

    Args:
        path: Local producer export directory.
    Returns:
        Import receipt and per-stream insert counts.
    Raises:
        ExternalAcquisitionError: Validation, identity, or cursor conflict.
    """
    from contextlib import closing
    from datetime import datetime, timezone
    from jobpipe.core.persistence.database import connect

    # 1. Validate completely before acquiring the database writer lock.
    root = Path(path)
    summary = validate_bundle(root)
    manifest = summary["manifest"]
    crawl = manifest["crawl_id"]
    stamp = datetime.now(timezone.utc).isoformat()
    inserted = {name: 0 for name in _STREAMS}
    with closing(connect(mode="rw")) as conn:
        try:
            # 2. Serialize writers, recognize exact replays, and enforce checkpoints.
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute("SELECT id FROM structured_imports WHERE bundle_sha256=?", (summary["bundle_sha256"],)).fetchone()
            if prior:
                conn.rollback()
                return {**summary, "idempotent_replay": True, "import_id": prior[0]}
            for stream in _STREAMS:
                start = manifest["files"][f"{stream}.jsonl"]["after"]
                old = conn.execute("SELECT next_after FROM structured_cursors WHERE crawl_id=? AND stream=?", (crawl, stream)).fetchone()
                if start != (old[0] if old else 0):
                    raise ExternalAcquisitionError(f"{stream} cursor does not match checkpoint")
            # 3. Persist immutable producer identities or roll back on any conflict.
            for stream in _STREAMS:
                table = "structured_attempts" if stream == "attempts" else "structured_records"
                for row in _rows(root / f"{stream}.jsonl"):
                    encoded = _canonical(row).decode("ascii").rstrip("\n")
                    prior_row = conn.execute(f"SELECT record_json FROM {table} WHERE crawl_id=? AND id=?", (crawl, row["id"])).fetchone()
                    if prior_row and prior_row[0] != encoded:
                        raise ExternalAcquisitionError("conflicting structured identity")
                    if prior_row:
                        continue
                    if stream == "attempts":
                        conn.execute("INSERT INTO structured_attempts VALUES(?,?,?)", (crawl, row["id"], encoded))
                    else:
                        conn.execute("INSERT INTO structured_records VALUES(?,?,?,?,NULL,?)", (crawl, row["id"], row["extraction_id"], encoded, "unresolved"))
                    inserted[stream] += 1
            # 4. Check newly available references and detect artifact mutation
            # before committing receipts and both independent stream cursors.
            check_staged_references(conn, crawl)
            if validate_bundle(root)["bundle_sha256"] != summary["bundle_sha256"]:
                raise ExternalAcquisitionError("structured bundle changed during import")
            for stream in _STREAMS:
                end = manifest["files"][f"{stream}.jsonl"]["next_after"]
                conn.execute("INSERT INTO structured_cursors VALUES(?,?,?,?) ON CONFLICT(crawl_id,stream) DO UPDATE SET next_after=excluded.next_after,updated_at=excluded.updated_at", (crawl, stream, end, stamp))
            cur = conn.execute("INSERT INTO structured_imports(bundle_sha256,crawl_id,imported_at,manifest_json) VALUES(?,?,?,?)", (summary["bundle_sha256"], crawl, stamp, json.dumps(manifest)))
            conn.commit()
            return {**summary, "idempotent_replay": False, "import_id": cur.lastrowid, "inserted": inserted}
        except Exception:
            conn.rollback()
            raise


def _observed_destination(record: dict[str, Any]) -> dict[str, Any] | None:
    """Retain an explicitly labelled destination in selected evidence.

    This recognizes explicitly labelled application URLs or email contacts in
    selected description evidence. It makes no request and makes no claim that
    the destination is live, verified, or actually accepts applications.
    """
    from jobpipe.discovery.index import normalize_url

    description = record["values"].get("description") or ""
    evidence = [item for item in record["evidence"].get("description", [])
                if item["selected"] and item["kind"] == "observed" and item["normalized"] == description]
    matches = re.findall(r"(?i)(?:\bapply\s*:|\bto apply,?\s+please submit the form:)\s*(https?://[^\s<>]+)", description)
    urls = {url for value in matches if (url := normalize_url(value))}
    emails = set(re.findall(r"(?i)\bto apply,?\s+email\b[^.!?\n]{0,120}?\b([a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})", description))
    if not evidence or len(urls) + len(emails) != 1:
        return None
    target = {"url": next(iter(urls)), "kind": "url"} if urls else {"email": next(iter(emails)), "kind": "email"}
    return {**target, "status": "observed_unverified", "field": "description",
            "evidence": evidence, "acquisition_id": record["source"]["acquisition_id"]}


def _remote_flag(record: dict[str, Any]) -> bool | None:
    """Interpret only unambiguous, observed remote-work evidence.

    Hybrid, negated, and inferred descriptions remain unknown; this avoids
    turning a mention of remote work into a positive eligibility assertion.
    """
    selected = record["evidence"].get("remote_work", [])
    if not any(item["selected"] and item["kind"] == "observed" and not item["warning"] for item in selected):
        return None
    value = (record["values"]["remote_work"] or "").casefold()
    if re.search(r"\b(?:hybrid|onsite|on-site)\b", value):
        return False if value.strip() in {"onsite", "on-site"} else None
    if (re.search(r"\b(?:not|no|non|without)\b.{0,24}\b(?:remote|telecommute)\b", value) or
            re.search(r"\b(?:remote|telecommute)\b.{0,24}\b(?:not|unavailable|prohibited)\b", value)):
        return None
    if re.search(r"\b(?:remote|telecommute)\b", value):
        return True
    return None


def integrate() -> dict[str, int]:
    """Resolve staged evidence and index eligible employment observations atomically.

    Each candidate must have its exact acquisition and extraction attempt. A
    disagreement is rejected; missing dependencies remain staged for a later
    run. Funding records stay in staging and are never sent to discovery.

    Returns:
        Counts of integrated, unresolved, unsupported, and validation-pending records.
    Raises:
        ExternalAcquisitionError: Stored references conflict with producer evidence.
    """
    from contextlib import closing
    from jobpipe.core.persistence.database import connect
    from jobpipe.discovery.index import add_observation, flag_ambiguous_posting_url

    counts = {"integrated": 0, "updated": 0, "unchanged": 0, "unresolved": 0, "unsupported": 0, "needs_validation": 0}
    with closing(connect(mode="rw")) as conn:
        try:
            # 1. Resolve all staged dependencies within one writer transaction.
            conn.execute("BEGIN IMMEDIATE")
            for stored in conn.execute("SELECT * FROM structured_records ORDER BY crawl_id,id").fetchall():
                record = json.loads(stored["record_json"])
                if record["extractor"]["schema"] != "employment":
                    counts["unsupported"] += 1
                    conn.execute("UPDATE structured_records SET resolution='unsupported_type' WHERE crawl_id=? AND id=?", (stored["crawl_id"], stored["id"]))
                    continue
                source = record["source"]
                attempt_row = conn.execute("SELECT record_json FROM structured_attempts WHERE crawl_id=? AND id=?", (stored["crawl_id"], record["extraction_id"])).fetchone()
                acquisition_row = conn.execute("SELECT record_json FROM external_acquisition_documents WHERE crawl_id=? AND id=?", (stored["crawl_id"], source["acquisition_id"])).fetchone()
                if not attempt_row or not acquisition_row:
                    counts["unresolved"] += 1
                    continue
                attempt, acquisition = json.loads(attempt_row[0]), json.loads(acquisition_row[0])
                if any(attempt[key] != record[key] for key in ("source", "extractor", "extracted_at", "config_hash", "revision")) or any(source[a] != acquisition[b] for a, b in (("document_id", "document_id"), ("source_url", "final_url"), ("acquired_at", "retrieved_at"), ("content_hash", "content_hash"), ("retained", "retained"))):
                    raise ExternalAcquisitionError("structured acquisition or extraction reference conflicts")
                if record["validation"] != "valid" or record["assessment"] != "individual":
                    counts["needs_validation"] += 1
                    conn.execute("UPDATE structured_records SET resolution='needs_validation' WHERE crawl_id=? AND id=?", (stored["crawl_id"], stored["id"]))
                    continue
                # 2. Preserve producer facts without treating inference or a
                # posting page as a verified application destination.
                values = record["values"]
                destination = _observed_destination(record)
                application_url = values["application_url"]
                application_observed = any(item["selected"] and item["kind"] == "observed" and item["normalized"] == application_url
                                           for item in record["evidence"].get("application_url", []))
                destination_status = ("observed_unverified" if application_observed or destination else
                                      "inferred_unverified" if application_url else "missing")
                facts = {"observed_application_destination": destination, "provider": "external_structured", "external_id": values["external_id"],
                         "title": values["title"], "company": values["employer"],
                         "description": values["description"], "location": values["location"],
                         "remote_type": values["remote_work"], "geographic_restrictions": values["geographic_restrictions"],
                         "employment_type": values["employment_type"], "salary_text": values["compensation"],
                         "compensation_currency": values["compensation_currency"], "experience": values["experience"],
                         "education": values["education"], "skills": values["skills"], "posted_at": values["posting_date"],
                         "expires_at": values["expiration_date"], "availability": values["availability"],
                         "source_url": source["source_url"], "review_url": source["source_url"],
                         "apply_url": application_url if application_observed else None,
                         "producer_application_url": application_url,
                         "application_url_unknown": not application_observed,
                         "application_destination_unknown": destination_status != "observed_unverified",
                         "application_destination_status": destination_status,
                         "discovered_at": source["acquired_at"]}
                remote = _remote_flag(record)
                if remote is not None:
                    facts["remote"] = remote
                else:
                    facts["remote_evidence_unknown"] = True
                # A single page can contain several postings. Its URL is not a
                # safe identity in that case, even if every record is valid.
                occurrences = conn.execute("""SELECT count(DISTINCT json_extract(record_json,'$.locator'))
                    FROM structured_records WHERE
                    json_extract(record_json,'$.source.source_url')=? AND
                    json_extract(record_json,'$.extractor.schema')='employment'""",
                    (source["source_url"],)).fetchone()[0]
                facts["posting_url_identity_safe"] = occurrences == 1
                if occurrences > 1:
                    flag_ambiguous_posting_url(conn, source["source_url"])
                clean_facts = {key: value for key, value in facts.items() if value is not None and value != ""}
                encoded_facts = json.dumps(clean_facts, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
                if stored["discovery_id"] is not None and conn.execute(
                    "SELECT 1 FROM job_observations WHERE source_type='external_structured' AND source_id=? AND document_id=? AND facts_json=?",
                    (f"neon:{stored['crawl_id']}", record["id"], encoded_facts)).fetchone():
                    counts["unchanged"] += 1
                    continue
                # 3. Reuse discovery identities and append only changed evidence.
                did, _ = add_observation(conn, facts, source_type="external_structured", source_id=f"neon:{stored['crawl_id']}", document_id=record["id"], observed_at=source["acquired_at"], use_url_identity=occurrences == 1, target_discovery_id=stored["discovery_id"])
                conn.execute("UPDATE structured_records SET resolution='integrated', discovery_id=? WHERE crawl_id=? AND id=?", (did, stored["crawl_id"], stored["id"]))
                counts["updated" if stored["discovery_id"] is not None else "integrated"] += 1
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return counts


def inspect(limit: int = 20, offset: int = 0, crawl_id: str | None = None,
            record_id: str | None = None) -> dict[str, Any]:
    """Return a bounded page of staged records and their original provenance.

    Args:
        limit: Maximum number of records, between 1 and 100.
        offset: Number of matching records to skip.
        crawl_id: Optional producer crawl identity.
        record_id: Optional producer record identity.
    Returns:
        A record page, total count, stream checkpoints and import receipts.
    """
    from contextlib import closing
    from jobpipe.core.persistence.database import connect
    if not 1 <= limit <= 100 or offset < 0:
        raise ExternalAcquisitionError("invalid structured inspection bounds")
    with closing(connect(mode="ro")) as conn:
        where = "(? IS NULL OR crawl_id=?) AND (? IS NULL OR id=?)"
        params = (crawl_id, crawl_id, record_id, record_id)
        rows = conn.execute(f"SELECT * FROM structured_records WHERE {where} ORDER BY crawl_id,id LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        total = conn.execute(f"SELECT count(*) FROM structured_records WHERE {where}", params).fetchone()[0]
        cursors = [dict(row) for row in conn.execute("SELECT * FROM structured_cursors ORDER BY crawl_id,stream")]
        history = [dict(row) for row in conn.execute("SELECT id,bundle_sha256,crawl_id,imported_at FROM structured_imports ORDER BY id DESC LIMIT 100")]
        records = []
        for row in rows:
            item = dict(row)
            item["record"] = json.loads(item.pop("record_json"))
            review = conn.execute("SELECT status,note,reviewed_at FROM structured_reviews WHERE crawl_id=? AND record_id=? ORDER BY id DESC LIMIT 1", (item["crawl_id"], item["id"])).fetchone()
            item["content_review"] = dict(review) if review else None
            records.append(item)
        return {"records": records, "total": total, "limit": limit, "offset": offset,
                "cursors": cursors, "history": history}


def _inbox_bundle(name: str) -> Path:
    """Resolve one basename beneath the fixed acquisition MCP inbox."""
    if not name or name in {".", ".."} or "/" in name or "\\" in name or Path(name).name != name:
        raise ExternalAcquisitionError("bundle name must be one directory name")
    base = Path.cwd()
    parts = (base / ".jobpipe", base / ".jobpipe" / "external-acquisition", base / ".jobpipe" / "external-acquisition" / "inbox")
    if any(part.is_symlink() for part in parts) or not parts[-1].is_dir():
        raise ExternalAcquisitionError("external acquisition inbox is unavailable")
    candidate = parts[-1] / name
    if candidate.is_symlink() or candidate.resolve().parent != parts[-1].resolve():
        raise ExternalAcquisitionError("bundle path is unsafe")
    return candidate


def validate_inbox_bundle(name: str) -> dict[str, Any]:
    """Validate a named inbox bundle without modifying workspace state."""
    return validate_bundle(_inbox_bundle(name))


def import_inbox_bundle(name: str) -> dict[str, Any]:
    """Import a named bundle from the fixed acquisition inbox transactionally."""
    return import_bundle(_inbox_bundle(name))


def assess(discovery_id: int) -> dict[str, Any]:
    """Assess an unverified discovery with existing applicant and fit services.

    Scores are the established deterministic Job-Pipe scores, not producer
    extraction confidence. A positive eligibility result is provisional until
    the posting and its requirements are verified; no tracker state is changed.

    Args:
        discovery_id: Existing public discovery identity.
    Returns:
        Fit and eligibility evidence together with the review limitation.
    """
    from jobpipe.assessment.context import selected_profile
    from jobpipe.assessment.eligibility import assess_eligibility, load_applicant
    from jobpipe.assessment.learning import load_learned_weights
    from jobpipe.assessment.score import score_job_fit_v1
    from jobpipe.discovery.index import get_discovery

    # 1. Read only public evidence and the selected applicant snapshot.
    job = get_discovery(discovery_id, include_private=False)
    profile = selected_profile()
    applicant, raw = load_applicant()
    eligibility = assess_eligibility(job, applicant, profile, raw).model_dump()
    # 2. The shared eligibility engine also treats search preferences and
    # experience bounds as exclusions. Keep those checks as evidence but do
    # not present them as legal or geographic ineligibility for this review.
    canonical_status = eligibility["status"]
    checks = eligibility["checks"]
    hard_checks = {name for name in ("work_authorization", "internship")
                   if checks.get(name, {}).get("status") == "ineligible"}
    location = checks.get("location", {})
    if location.get("status") == "ineligible" and any(
        phrase in concern for concern in location.get("concerns", [])
        for phrase in ("Verified residence is outside", "Verified state is outside")
    ):
        hard_checks.add("location")
    eligibility["canonical_status"] = canonical_status
    eligibility["status"] = "ineligible" if hard_checks else "needs_review"
    eligibility["hard_exclusion_checks"] = sorted(hard_checks)
    eligibility["recommended_next_action"] = ("Review the explicit restriction and supporting applicant facts."
        if hard_checks else "Verify the current posting and its requirements; review competitive and preference conflicts separately.")
    score, notes = score_job_fit_v1({**job, "primary_role_family": job.get("role_family"),
                                   "canonical_seniority": job.get("seniority")},
                                  learned_weights=load_learned_weights(), profile=profile)
    return {"discovery_id": discovery_id, "fit": {"score": score, "notes": notes,
            "method": "canonical_jobpipe_scorer"}, "eligibility": eligibility,
            "verification_required": True, "posting_url": job.get("source_url"),
            "application_url": job.get("apply_url"),
            "observed_application_destination": job.get("observed_application_destination")}


def statistics() -> dict[str, Any]:
    """Summarize structured employment yield and destination evidence by host.

    Counts reflect staged observations, not unique positions, confirmed current
    openings, or applicant suitability. Source text and retained bodies are not
    returned. Only the most common 100 hosts are included.
    """
    from collections import Counter, defaultdict
    from contextlib import closing
    from jobpipe.core.persistence.database import connect

    # 1. Count observations without exposing their source text or body bytes.
    counts: Counter[str] = Counter()
    hosts: dict[str, Counter[str]] = defaultdict(Counter)
    with closing(connect(mode="ro")) as conn:
        for row in conn.execute("""SELECT r.record_json,r.resolution,r.discovery_id,
            (SELECT status FROM structured_reviews v WHERE v.crawl_id=r.crawl_id AND v.record_id=r.id ORDER BY id DESC LIMIT 1) AS review
            FROM structured_records r"""):
            record = json.loads(row["record_json"])
            if record["extractor"]["schema"] != "employment":
                counts["unsupported_type"] += 1
                continue
            host = urlsplit(record["source"]["source_url"]).hostname or "unknown"
            counter = hosts[host]
            counts["employment"] += 1
            counter["employment"] += 1
            review = row["review"] or "unreviewed"
            counts[f"content_review_{review}"] += 1
            if record["validation"] == "valid":
                counts["valid"] += 1
                counter["valid"] += 1
            if row["discovery_id"] is not None:
                counts["integrated"] += 1
                counter["integrated"] += 1
            application_url = record["values"].get("application_url")
            observed = bool(_observed_destination(record) or (application_url and any(
                item["selected"] and item["kind"] == "observed" and item["normalized"] == application_url
                for item in record["evidence"].get("application_url", []))))
            if not observed:
                counts["missing_destination"] += 1
                counter["missing_destination"] += 1
            else:
                counts["observed_destination"] += 1
                counter["observed_destination"] += 1
            state = record["values"].get("availability") or "unknown"
            counts[f"availability_{state}"] += 1
        counts["unique_employers"] = conn.execute("""SELECT count(DISTINCT lower(trim(json_extract(record_json,'$.values.employer'))))
            FROM structured_records WHERE json_extract(record_json,'$.extractor.schema')='employment'
            AND nullif(trim(json_extract(record_json,'$.values.employer')),'') IS NOT NULL""").fetchone()[0]
    # 2. Bound the returned host list independently of the stored population.
    return {"counts": dict(counts), "sources": [{"host": host, **dict(values)} for host, values in
            sorted(hosts.items(), key=lambda item: (-item[1]["employment"], item[0]))[:100]]}


def record_review(crawl_id: str, record_id: str, status: str, note: str) -> dict[str, Any]:
    """Append an operator-supplied content review without asserting availability.

    Args:
        crawl_id: Producer crawl identity.
        record_id: Staged producer occurrence identity.
        status: ``confirmed_individual`` or ``needs_validation``.
        note: Bounded provenance for the review, such as a report reference.
    Returns:
        The newly recorded review identity and status.
    Raises:
        ExternalAcquisitionError: A record, status, or review note is invalid.
    """
    from contextlib import closing
    from datetime import datetime, timezone
    from jobpipe.core.persistence.database import connect
    # 1. Restrict review labels and retain a bounded source for the claim.
    if status not in {"confirmed_individual", "needs_validation"} or not note.strip() or len(note) > 1000:
        raise ExternalAcquisitionError("invalid structured content review")
    with closing(connect(mode="rw")) as conn:
        with conn:
            if not conn.execute("SELECT 1 FROM structured_records WHERE crawl_id=? AND id=? AND json_extract(record_json,'$.extractor.schema')='employment'", (crawl_id, record_id)).fetchone():
                raise ExternalAcquisitionError("structured record not found")
            # 2. Exact retries are idempotent; corrections append history.
            current = conn.execute("SELECT id,status,note FROM structured_reviews WHERE crawl_id=? AND record_id=? ORDER BY id DESC LIMIT 1", (crawl_id, record_id)).fetchone()
            if current and current["status"] == status and current["note"] == note:
                return {"review_id": current["id"], "status": status, "idempotent_replay": True}
            row = conn.execute("INSERT INTO structured_reviews(crawl_id,record_id,status,note,reviewed_at) VALUES(?,?,?,?,?)", (crawl_id,record_id,status,note,datetime.now(timezone.utc).isoformat()))
            return {"review_id": row.lastrowid, "status": status, "idempotent_replay": False}
