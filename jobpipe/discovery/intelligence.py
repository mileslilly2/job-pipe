"""Validate and persist Neon Crawler's independent intelligence sidecar.

The recipient keeps producer observations immutable and derives a deterministic
current view by record identity. It never creates canonical jobs or interprets
an unverified destination as an application route.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterator

from jsonschema import Draft202012Validator, FormatChecker

from jobpipe.core.persistence.database import connect
from jobpipe.discovery.external_contracts import ExternalAcquisitionError

SCHEMA_PATH = Path(__file__).with_name("intelligence-export-v1.schema.json")
_SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
_MANIFEST_VALIDATOR = Draft202012Validator(_SCHEMA, format_checker=FormatChecker())
_OBSERVATION_VALIDATOR = Draft202012Validator(
    {"$defs": _SCHEMA["$defs"], "$ref": "#/$defs/observation"}, format_checker=FormatChecker()
)
MAX_STREAM_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys so validation has one unambiguous value."""
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ExternalAcquisitionError("duplicate JSON field in intelligence export")
        value[key] = item
    return value


def _canonical(value: Any) -> bytes:
    """Encode a producer-compatible canonical JSON value with its line ending."""
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False) + "\n").encode("ascii")


def _producer_id(record_id: str, intelligence_version: str, revision: str) -> str:
    """Reproduce Neon Crawler's domain-separated immutable observation ID."""
    raw = json.dumps(("document-intelligence-v1", record_id, intelligence_version, revision),
                     sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                     allow_nan=False).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def _reject_constant(_: str) -> None:
    """Reject nonstandard JSON numeric constants such as NaN and Infinity."""
    raise ValueError("nonstandard JSON constant")


def _json(raw: bytes, label: str) -> Any:
    """Parse strict UTF-8 JSON and reject duplicate keys and nonstandard constants."""
    try:
        return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ExternalAcquisitionError(f"invalid {label} JSON") from exc


def _utc_timestamp(value: str) -> bool:
    """Check producer timestamps are aware and normalized to UTC."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.utcoffset() == timedelta(0)
    except (TypeError, ValueError):
        return False


def _safe_root(path: str | Path) -> Path:
    """Require the producer's exact three-file inventory without symlinks."""
    root = Path(path).expanduser()
    expected = {"manifest.json", "observations.jsonl", "checksums.sha256"}
    if root.is_symlink() or not root.is_dir():
        raise ExternalAcquisitionError("intelligence bundle must be a real directory")
    members = list(root.iterdir())
    if {item.name for item in members} != expected or any(item.is_symlink() or not item.is_file() for item in members):
        raise ExternalAcquisitionError("invalid intelligence bundle inventory")
    if any(item.stat().st_size > (MAX_STREAM_BYTES if item.name.endswith(".jsonl") else 16_384) for item in members):
        raise ExternalAcquisitionError("intelligence bundle exceeds recipient size limits")
    return root.resolve(strict=True)


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    """Yield producer rows while bounding each allocation to one JSONL line."""
    with path.open("rb") as stream:
        line_number = 0
        while line := stream.readline(MAX_LINE_BYTES + 1):
            line_number += 1
            if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                raise ExternalAcquisitionError("intelligence row exceeds line limit")
            value = _json(line, "intelligence row")
            if not isinstance(value, dict) or set(value) != {"cursor", "data"}:
                raise ExternalAcquisitionError("invalid intelligence cursor row")
            if line != _canonical(value):
                raise ExternalAcquisitionError("intelligence rows must use producer canonical JSON")
            yield value


def validate_bundle(path: str | Path) -> dict[str, Any]:
    """Validate one intelligence v1 sidecar without changing workspace state.

    Args:
        path: Directory containing one producer-published sidecar slice.
    Returns:
        Contract metadata, observation count, cursor interval, and bundle digest.
    Raises:
        ExternalAcquisitionError: If schema, identity, ordering, or integrity fails.
    """
    # 1. Establish an exact, bounded inventory before trusting manifest paths.
    root = _safe_root(path)
    manifest_path = root / "manifest.json"
    raw_manifest = manifest_path.read_bytes()
    manifest = _json(raw_manifest, "intelligence manifest")
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ExternalAcquisitionError("unsupported intelligence sidecar schema version")
    error = next(_MANIFEST_VALIDATOR.iter_errors(manifest), None)
    if error:
        raise ExternalAcquisitionError(f"invalid intelligence manifest ({error.validator})")
    if raw_manifest != _canonical(manifest):
        raise ExternalAcquisitionError("intelligence manifest is not producer canonical JSON")
    if not _utc_timestamp(manifest["crawl_created_at"]) or not _utc_timestamp(manifest["created_at"]):
        raise ExternalAcquisitionError("intelligence manifest timestamps must be UTC")
    # 2. Verify the manifest and checksum list against the fixed producer names.
    checksums = (root / "checksums.sha256").read_bytes()
    expected_checksums = "".join(
        f"{digest}  {name}\n" for name, digest in sorted({
            "manifest.json": hashlib.sha256(raw_manifest).hexdigest(),
            "observations.jsonl": manifest["files"]["observations.jsonl"]["sha256"],
        }.items())
    ).encode("ascii")
    if checksums != expected_checksums:
        raise ExternalAcquisitionError("intelligence checksum inventory mismatch")
    # 3. Stream rows in canonical form; no bundle-sized JSON list is allocated.
    stream = root / "observations.jsonl"
    inventory = manifest["files"]["observations.jsonl"]
    digest = hashlib.sha256()
    previous = inventory["after"]
    count = 0
    seen: set[str] = set()
    for row in _rows(stream):
        cursor, observation = row["cursor"], row["data"]
        if type(cursor) is not int or cursor <= previous or cursor > inventory["next_after"]:
            raise ExternalAcquisitionError("invalid intelligence cursor sequence")
        error = next(_OBSERVATION_VALIDATOR.iter_errors(observation), None)
        if error:
            raise ExternalAcquisitionError(f"invalid intelligence observation ({error.validator})")
        if observation["source"]["crawl_id"] != manifest["crawl_id"]:
            raise ExternalAcquisitionError("intelligence observation crawl identity mismatch")
        if (not _utc_timestamp(observation["observed_at"]) or
            not _utc_timestamp(observation["source"]["acquired_at"]) or
            not _utc_timestamp(observation["availability"]["observed_at"]) or
            (observation["availability"]["source_observed_at"] is not None and
             not _utc_timestamp(observation["availability"]["source_observed_at"]))):
            raise ExternalAcquisitionError("intelligence observation timestamps must be UTC")
        if observation["id"] != _producer_id(observation["record_id"],
                                               observation["intelligence_version"], observation["revision"]):
            raise ExternalAcquisitionError("invalid intelligence observation identity")
        if observation["id"] in seen:
            raise ExternalAcquisitionError("duplicate intelligence observation identity")
        seen.add(observation["id"])
        previous = cursor
        count += 1
        digest.update(_canonical(row))
    # 4. Reconcile count, byte length, digest, and exclusive cursor endpoint.
    size = stream.stat().st_size
    if (count, size, digest.hexdigest(), previous) != (
        inventory["count"], inventory["bytes"], inventory["sha256"], inventory["next_after"]
    ):
        raise ExternalAcquisitionError("intelligence stream inventory mismatch")
    if count > manifest["limit"] or (not count and inventory["next_after"] != inventory["after"]):
        raise ExternalAcquisitionError("intelligence stream cursor or count is inconsistent")
    return {"valid": True, "manifest": manifest, "count": count,
            "after": inventory["after"], "next_after": inventory["next_after"],
            "bundle_sha256": hashlib.sha256(checksums).hexdigest()}


def import_bundle(path: str | Path) -> dict[str, Any]:
    """Atomically stage an intelligence slice after both producer dependencies.

    The acquisition and structured recipients must already contain the exact
    source acquisition and immutable structured record. Funding rows are kept
    for history but never become employment discovery entries.

    Args:
        path: Valid intelligence sidecar directory.
    Returns:
        The durable import receipt and inserted observation count.
    Raises:
        ExternalAcquisitionError: On missing dependencies, cursor gaps, or conflicts.
    """
    # 1. Validate all bytes before holding SQLite's single-writer lock.
    root = Path(path).expanduser()
    summary = validate_bundle(root)
    manifest = summary["manifest"]
    crawl = manifest["crawl_id"]
    imported_at = datetime.now(timezone.utc).isoformat()
    inserted = 0
    with closing(connect(mode="rw")) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            # 2. Exact replay is safe; a new slice must start at this stream's own checkpoint.
            prior = conn.execute("SELECT id FROM intelligence_imports WHERE bundle_sha256=?",
                                 (summary["bundle_sha256"],)).fetchone()
            if prior:
                conn.rollback()
                return {**summary, "idempotent_replay": True, "import_id": prior[0], "inserted": 0}
            cursor = conn.execute("SELECT next_after FROM intelligence_cursors WHERE crawl_id=?", (crawl,)).fetchone()
            if summary["after"] != (cursor[0] if cursor else 0):
                raise ExternalAcquisitionError("intelligence cursor does not match checkpoint")
            # 3. Resolve both producer dependencies and compare immutable provenance exactly.
            for row in _rows(root / "observations.jsonl"):
                observation = row["data"]
                record_id = observation["record_id"]
                structured = conn.execute(
                    "SELECT record_json FROM structured_records WHERE crawl_id=? AND id=?", (crawl, record_id)
                ).fetchone()
                if structured is None:
                    raise ExternalAcquisitionError("intelligence dependency missing: structured record")
                record = json.loads(structured[0])
                source, record_source = observation["source"], record["source"]
                if any(source[key] != record_source[key] for key in
                       ("crawl_id", "document_id", "acquisition_id", "source_url", "acquired_at", "content_hash", "retained")):
                    raise ExternalAcquisitionError("intelligence source does not match immutable structured record")
                acquisition = conn.execute(
                    "SELECT record_json FROM external_acquisition_documents WHERE crawl_id=? AND id=?",
                    (crawl, source["acquisition_id"]),
                ).fetchone()
                if acquisition is None:
                    raise ExternalAcquisitionError("intelligence dependency missing: acquisition attempt")
                acquired = json.loads(acquisition[0])
                if (acquired["document_id"] != source["document_id"] or
                    acquired["final_url"] != source["source_url"] or
                    acquired["retrieved_at"] != source["acquired_at"] or
                    acquired["content_hash"] != source["content_hash"] or
                    acquired["retained"] != source["retained"]):
                    raise ExternalAcquisitionError("intelligence source does not match acquisition evidence")
                encoded = _canonical(observation).decode("ascii").rstrip("\n")
                previous = conn.execute("SELECT record_json FROM intelligence_observations WHERE crawl_id=? AND id=?",
                                        (crawl, observation["id"])).fetchone()
                if previous and previous[0] != encoded:
                    raise ExternalAcquisitionError("conflicting intelligence observation identity")
                if previous:
                    continue
                conn.execute("""INSERT INTO intelligence_observations
                    (crawl_id,id,record_id,observed_at,source_document_id,analyzer_id,analyzer_version,record_json)
                    VALUES(?,?,?,?,?,?,?,?)""", (crawl, observation["id"], record_id, observation["observed_at"],
                    source["document_id"], observation["extractor"]["id"], observation["extractor"]["version"], encoded))
                inserted += 1
            # 4. Recheck the input, then commit rows, receipt, and cursor as one state transition.
            if validate_bundle(root)["bundle_sha256"] != summary["bundle_sha256"]:
                raise ExternalAcquisitionError("intelligence bundle changed during import")
            conn.execute("INSERT INTO intelligence_cursors VALUES(?,?,?) ON CONFLICT(crawl_id) DO UPDATE SET next_after=excluded.next_after,updated_at=excluded.updated_at",
                         (crawl, summary["next_after"], imported_at))
            cur = conn.execute("""INSERT INTO intelligence_imports
                (bundle_sha256,crawl_id,imported_at,manifest_json,observation_count,cursor_after,cursor_next_after)
                VALUES(?,?,?,?,?,?,?)""", (summary["bundle_sha256"], crawl, imported_at,
                json.dumps(manifest, sort_keys=True), summary["count"], summary["after"], summary["next_after"]))
            conn.commit()
            return {**summary, "idempotent_replay": False, "import_id": cur.lastrowid, "inserted": inserted}
        except Exception:
            conn.rollback()
            raise


def inspect(crawl_id: str | None = None, record_id: str | None = None,
            limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """Read bounded observation history and deterministic latest projections.

    Args:
        crawl_id: Optional 32-character producer crawl identity.
        record_id: Optional immutable structured-record SHA-256 identity.
        limit: Maximum rows to return (1 to 500).
        offset: Number of rows to skip.
    Returns:
        Historical observations, current rows, independent cursors and receipts.
    Raises:
        ExternalAcquisitionError: If pagination bounds are invalid.
    """
    if not 1 <= limit <= 500 or offset < 0:
        raise ExternalAcquisitionError("invalid intelligence inspection bounds")
    # 1. Select history in a stable bounded order and independently find each latest observation.
    where = "(? IS NULL OR crawl_id=?) AND (? IS NULL OR record_id=?)"
    params = (crawl_id, crawl_id, record_id, record_id)
    with closing(connect(mode="ro")) as conn:
        rows = conn.execute(f"SELECT * FROM intelligence_observations WHERE {where} ORDER BY observed_at,id LIMIT ? OFFSET ?",
                            (*params, limit, offset)).fetchall()
        total = conn.execute(f"SELECT count(*) FROM intelligence_observations WHERE {where}", params).fetchone()[0]
        outer_where = "(? IS NULL OR i.crawl_id=?) AND (? IS NULL OR i.record_id=?)"
        current = conn.execute(f"""SELECT i.* FROM intelligence_observations i
            JOIN (SELECT crawl_id,record_id,max(observed_at) AS newest FROM intelligence_observations
                  WHERE {where} GROUP BY crawl_id,record_id) latest
            ON latest.crawl_id=i.crawl_id AND latest.record_id=i.record_id AND latest.newest=i.observed_at
            WHERE {outer_where} AND i.id=(SELECT max(i2.id) FROM intelligence_observations i2
                 WHERE i2.crawl_id=i.crawl_id AND i2.record_id=i.record_id AND i2.observed_at=i.observed_at)
            ORDER BY i.crawl_id,i.record_id LIMIT ? OFFSET ?""", (*params, *params, limit, offset)).fetchall()
        current_total = conn.execute(f"""SELECT count(*) FROM
            (SELECT crawl_id,record_id FROM intelligence_observations WHERE {where} GROUP BY crawl_id,record_id)""",
            params).fetchone()[0]
        receipts = [dict(row) for row in conn.execute(
            "SELECT id,bundle_sha256,crawl_id,imported_at,observation_count,cursor_after,cursor_next_after FROM intelligence_imports WHERE (? IS NULL OR crawl_id=?) ORDER BY id DESC LIMIT 100",
            (crawl_id, crawl_id))]
        cursors = [dict(row) for row in conn.execute(
            "SELECT * FROM intelligence_cursors WHERE (? IS NULL OR crawl_id=?) ORDER BY crawl_id", (crawl_id, crawl_id))]
    decode = lambda row: {**dict(row), "observation": json.loads(row["record_json"])}
    return {"observations": [decode(row) for row in rows], "current": [decode(row) for row in current],
            "total": total, "current_total": current_total, "limit": limit, "offset": offset,
            "cursors": cursors, "history": receipts}


def _inbox_bundle(name: str) -> Path:
    """Resolve one plain bundle name inside the private intelligence inbox."""
    if not name or name in {".", ".."} or Path(name).name != name or "/" in name or "\\" in name:
        raise ExternalAcquisitionError("bundle name must be one directory name")
    base = Path.cwd() / ".jobpipe" / "intelligence" / "inbox"
    if any(part.is_symlink() for part in (Path.cwd() / ".jobpipe", Path.cwd() / ".jobpipe" / "intelligence", base)) or not base.is_dir():
        raise ExternalAcquisitionError("intelligence inbox is unavailable")
    candidate = base / name
    if candidate.is_symlink() or candidate.resolve().parent != base.resolve():
        raise ExternalAcquisitionError("bundle path is unsafe")
    return candidate


def validate_inbox_bundle(name: str) -> dict[str, Any]:
    """Validate a named inbox bundle without changing workspace state."""
    return validate_bundle(_inbox_bundle(name))


def import_inbox_bundle(name: str) -> dict[str, Any]:
    """Import a validated named inbox bundle transactionally."""
    return import_bundle(_inbox_bundle(name))


def review_destination(crawl_id: str, record_id: str, observation_id: str,
                       candidate_index: int, status: str, evidence: str) -> dict[str, Any]:
    """Append a human-reviewed destination classification to one immutable candidate.

    Args:
        crawl_id: Producer crawl identity.
        record_id: Immutable structured-record identity.
        observation_id: Exact sidecar observation identity.
        candidate_index: Zero-based candidate position within that observation.
        status: One supported human review outcome.
        evidence: Short explanation or public reference for the decision.
    Returns:
        The review receipt and candidate fields, without contacting its destination.
    Raises:
        ExternalAcquisitionError: For missing candidates, unsupported statuses, or invalid bounds.
    """
    # 1. Validate the decision and bind it to an exact immutable observation candidate.
    allowed = {"verified_application_route", "requires_authentication", "requires_human_review", "invalid", "unavailable"}
    if status not in allowed or candidate_index < 0 or not evidence.strip() or len(evidence) > 1000:
        raise ExternalAcquisitionError("invalid application destination review")
    with closing(connect(mode="rw")) as conn:
        row = conn.execute("SELECT record_json FROM intelligence_observations WHERE crawl_id=? AND id=? AND record_id=?",
                           (crawl_id, observation_id, record_id)).fetchone()
        if row is None:
            raise ExternalAcquisitionError("intelligence observation not found")
        observation = json.loads(row[0])
        candidates = observation["application_destinations"]
        if candidate_index >= len(candidates):
            raise ExternalAcquisitionError("application destination candidate not found")
        candidate = candidates[candidate_index]
        if candidate["type"] in {"posting_review_url", "unknown", "general_careers_page"} and status == "verified_application_route":
            raise ExternalAcquisitionError("posting and general careers pages cannot be verified as application routes")
        if not (candidate.get("url") or candidate.get("email")):
            raise ExternalAcquisitionError("destination candidate has no usable URL or email")
        reviewed_at = datetime.now(timezone.utc).isoformat()
        cur = conn.execute("""INSERT INTO intelligence_destination_reviews
            (crawl_id,record_id,observation_id,candidate_index,status,evidence,reviewed_at)
            VALUES(?,?,?,?,?,?,?)""", (crawl_id, record_id, observation_id, candidate_index,
            status, evidence.strip(), reviewed_at))
        conn.commit()
    return {"review_id": cur.lastrowid, "crawl_id": crawl_id, "record_id": record_id,
            "observation_id": observation_id, "candidate_index": candidate_index,
            "status": status, "evidence": evidence.strip(), "reviewed_at": reviewed_at,
            "destination": candidate, "external_action_performed": False}

