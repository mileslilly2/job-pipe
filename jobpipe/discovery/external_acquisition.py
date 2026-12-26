"""Validate and stage portable Neon Crawler acquisition exports.

This module owns the recipient boundary for export schema v1. Records stay in
an external observation layer and are never promoted into employment records.
"""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterator

from jsonschema import Draft202012Validator, FormatChecker

from jobpipe.core.persistence.database import connect
from jobpipe.discovery.external_contracts import ExternalAcquisitionError, check_staged_references

STREAMS = ("sources", "documents", "links", "content")
CURSOR_STREAMS = ("sources", "documents", "links")
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_LINE_BYTES = 24 * 1024 * 1024
MAX_RECORDS = 10_000
SCHEMA_PATH = Path(__file__).with_name("external-acquisition-export-v1.schema.json")
_VALIDATOR = Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")), format_checker=FormatChecker())



def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys so schema checks see one unambiguous value."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ExternalAcquisitionError(f"duplicate JSON field {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    """Reject JavaScript NaN and infinity tokens that are outside JSON."""
    raise ExternalAcquisitionError(f"invalid JSON numeric constant {value}")


def _canonical(record: dict[str, Any]) -> str:
    """Serialize one verified record consistently for conflict detection."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _stable_id(*parts: Any) -> str:
    """Match the producer's canonical tuple identity calculation."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


def _safe_bundle(path: Path) -> Path:
    """Return a resolved export directory after rejecting linked paths."""
    supplied = path.expanduser()
    # 1. Reject a linked or non-directory root before trusting its inventory.
    if supplied.is_symlink() or not supplied.is_dir():
        raise ExternalAcquisitionError("bundle must be a real directory, not a symlink")
    root = supplied.resolve(strict=True)
    expected = {"manifest.json", "checksums.sha256", *(f"{name}.jsonl" for name in STREAMS)}
    actual: set[str] = set()
    # 2. Restrict traversal to regular files with the producer's fixed names.
    for item in root.iterdir():
        if item.name not in expected or item.is_symlink() or not item.is_file():
            raise ExternalAcquisitionError("bundle contains an unexpected or unsafe member")
        actual.add(item.name)
    # 3. Require a complete inventory so no declared stream can be skipped.
    if actual != expected:
        raise ExternalAcquisitionError("bundle inventory is incomplete")
    return root


def _read_manifest(root: Path) -> tuple[dict[str, Any], str]:
    manifest_path = root / "manifest.json"
    # 1. Bound this control file before allocating its contents.
    if manifest_path.stat().st_size > 1024 * 1024:
        raise ExternalAcquisitionError("manifest exceeds 1 MiB")
    raw = manifest_path.read_bytes()
    # 2. Reject duplicate keys and non-JSON numeric constants before schema checks.
    try:
        manifest = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExternalAcquisitionError("manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise ExternalAcquisitionError("manifest must be an object")
    # 3. Version dispatch is explicit; never interpret a future schema as v1.
    if manifest.get("schema_version") != 1:
        raise ExternalAcquisitionError("unsupported Neon Crawler export schema version")
    errors = sorted(_VALIDATOR.iter_errors({**manifest, "files": manifest.get("files", {})}), key=lambda e: list(e.path))
    if errors:
        raise ExternalAcquisitionError(f"invalid manifest: {errors[0].message}")
    return manifest, hashlib.sha256(raw).hexdigest()


def _checksums(root: Path, manifest: dict[str, Any]) -> str:
    """Verify exact inventory, producer hashes, sizes, and stream counts."""
    checks_path = root / "checksums.sha256"
    # 1. Bound both aggregate and per-stream bytes before reading any JSONL.
    if checks_path.stat().st_size > 16_384:
        raise ExternalAcquisitionError("checksums.sha256 exceeds 16 KiB")
    total = checks_path.stat().st_size
    # 2. Recount lines as well as hashing exact bytes; the manifest is untrusted.
    for name in ("manifest.json", *(f"{stream}.jsonl" for stream in STREAMS)):
        file_path = root / name
        size = file_path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_BUNDLE_BYTES:
            raise ExternalAcquisitionError("bundle exceeds recipient byte limits")
        if name == "manifest.json":
            continue
        entry = manifest["files"][name]
        if size != entry["bytes"] or _hash_file(file_path) != entry["sha256"]:
            raise ExternalAcquisitionError(f"checksum or byte count mismatch for {name}")
        count = sum(1 for _ in _records(file_path))
        if count != entry["count"] or count > MAX_RECORDS:
            raise ExternalAcquisitionError(f"record count mismatch or limit exceeded for {name}")
    # 3. The producer checksum file covers the exact fixed inventory including manifest.
    digests = {f"{name}.jsonl": manifest["files"][f"{name}.jsonl"]["sha256"] for name in STREAMS}
    digests["manifest.json"] = hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest()
    expected = "".join(f"{digests[name]}  {name}\n" for name in sorted(digests))
    try:
        checks = checks_path.read_text(encoding="ascii")
    except UnicodeDecodeError as exc:
        raise ExternalAcquisitionError("checksums.sha256 must contain ASCII") from exc
    if checks != expected:
        raise ExternalAcquisitionError("checksums.sha256 does not match the exact bundle inventory")
    return hashlib.sha256((root / "checksums.sha256").read_bytes()).hexdigest()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _records(path: Path) -> Iterator[dict[str, Any]]:
    """Yield bounded JSONL objects without loading a stream into memory."""
    with path.open("rb") as handle:
        number = 0
        # 1. Limit each read itself; checking length after an unbounded readline is too late.
        while raw := handle.readline(MAX_LINE_BYTES + 1):
            number += 1
            if len(raw) > MAX_LINE_BYTES or not raw.endswith(b"\n"):
                raise ExternalAcquisitionError(f"{path.name}:{number} exceeds line limit or lacks newline")
            try:
                value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ExternalAcquisitionError(f"{path.name}:{number} is not valid JSON") from exc
            if not isinstance(value, dict):
                raise ExternalAcquisitionError(f"{path.name}:{number} must be an object")
            yield value


def _validate_records(root: Path, manifest: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    content_ids: set[str] = set()
    seen: dict[str, set[str]] = {stream: set() for stream in STREAMS}
    expected_content: dict[str, int] = {}
    # 1. Validate each row and its producer identity while collecting cross-stream refs.
    for stream in STREAMS:
        count = 0
        for record in _records(root / f"{stream}.jsonl"):
            # The producer schema defines row schemas separately; apply them directly.
            schema_def = _VALIDATOR.schema["$defs"][stream]
            row_validator = Draft202012Validator(schema_def, format_checker=FormatChecker())
            errors = list(row_validator.iter_errors(record))
            if errors:
                raise ExternalAcquisitionError(f"invalid {stream} record: {sorted(errors, key=lambda e: list(e.path))[0].message}")
            if record.get("crawl_id") != manifest["crawl_id"]:
                raise ExternalAcquisitionError(f"{stream} record has a different crawl identity")
            if record["id"] in seen[stream]:
                raise ExternalAcquisitionError(f"duplicate {stream} identity")
            seen[stream].add(record["id"])
            if stream == "sources":
                valid_id = record["id"] == _stable_id("seed", record["profile"], record["original_url"], record["provenance"])
                if record["profile"] != manifest["profile"] or not valid_id:
                    raise ExternalAcquisitionError("invalid source identity")
            elif stream == "documents":
                document_id = _stable_id("document", manifest["crawl_id"], record["normalized_url"])
                if record["document_id"] != document_id or record["id"] != _stable_id("attempt", document_id, record["attempt"]):
                    raise ExternalAcquisitionError("invalid document attempt identity")
                if record["retained"]:
                    if record.get("content_hash") is None or record.get("content_length") is None:
                        raise ExternalAcquisitionError("retained document lacks content identity or length")
                    if expected_content.setdefault(record["content_hash"], record["content_length"]) != record["content_length"]:
                        raise ExternalAcquisitionError("conflicting content lengths for one digest")
            elif stream == "links" and record["id"] != _stable_id("link", record["parent_id"], record["target_url"], record["original_url"]):
                raise ExternalAcquisitionError("invalid link identity")
            if stream == "content":
                try:
                    body = base64.b64decode(record["body_base64"], validate=True)
                except (ValueError, base64.binascii.Error) as exc:
                    raise ExternalAcquisitionError("content contains invalid base64") from exc
                if (len(body) != record["content_length"] or len(body) != expected_content.get(record["id"])
                        or hashlib.sha256(body).hexdigest() != record["id"]):
                    raise ExternalAcquisitionError("content identity or length mismatch")
                content_ids.add(record["id"])
            count += 1
        counts[stream] = count
    # 2. Cursors are opaque, but a recipient never accepts a backwards interval.
    for stream in CURSOR_STREAMS:
        entry = manifest["files"][f"{stream}.jsonl"]
        if entry["next_after"] < entry["after"]:
            raise ExternalAcquisitionError(f"{stream} cursor moves backwards")
    # Content may be omitted by policy, but every included body must be referenced.
    # 3. Validate retained-body coverage only after document refs and content IDs are known.
    referenced_content = {r["content_hash"] for r in _records(root / "documents.jsonl")
                          if r.get("content_hash") and r.get("retained")}
    if not content_ids <= referenced_content:
        raise ExternalAcquisitionError("unreferenced retained content is present")
    if manifest["includes_content"] and content_ids != referenced_content:
        raise ExternalAcquisitionError("included content does not cover all retained document references")
    if not manifest["includes_content"] and content_ids:
        raise ExternalAcquisitionError("content records are present in a metadata-only export")
    return counts


def validate_bundle(path: str | Path) -> dict[str, Any]:
    """Validate an export without changing workspace state.

    Args:
        path: Explicit directory containing one Neon Crawler export-v1 slice.
    Returns:
        A bounded summary with producer, cursor, inventory, and bundle digest.
    """
    # 1. Establish a safe fixed inventory before interpreting manifest paths or records.
    root = _safe_bundle(Path(path))
    manifest, _ = _read_manifest(root)
    # 2. Verify bytes/counts, then cross-record identity and body references.
    digest = _checksums(root, manifest)
    counts = _validate_records(root, manifest)
    return {"valid": True, "schema_version": 1, "crawl_id": manifest["crawl_id"],
            "producer_version": manifest["producer_version"], "counts": counts,
            "cursors": {name: {"after": manifest["files"][f"{name}.jsonl"]["after"],
                               "next_after": manifest["files"][f"{name}.jsonl"]["next_after"]}
                        for name in CURSOR_STREAMS}, "bundle_sha256": digest}


def import_bundle(path: str | Path) -> dict[str, Any]:
    """Atomically stage a verified slice and advance its independent cursors.

    The validation pass is read-only. One immediate SQLite transaction then
    inserts records, import history, and source/document/link checkpoints.
    Existing identities must match byte-for-byte canonical JSON or the entire
    slice rolls back. Replays with the same bundle digest return without writes.

    Args:
        path: Explicit local export directory. The caller chooses the artifact.
    Returns:
        Verified counts/cursors and whether records were newly imported.
    Raises:
        ExternalAcquisitionError: On contract, cursor, or identity conflicts.
        sqlite3.Error: On persistence errors; the open transaction is rolled back.
    """
    # 1. Fully validate before opening the writer transaction, keeping bad inputs cheap.
    root = _safe_bundle(Path(path))
    summary = validate_bundle(root)
    manifest, _ = _read_manifest(root)
    crawl_id = manifest["crawl_id"]
    stamp = datetime.now(timezone.utc).isoformat()
    inserted = {name: 0 for name in STREAMS}
    with closing(connect()) as conn:
        try:
            # 2. Serialize importers and recognize an exact replay before cursor checks.
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute("SELECT id FROM external_acquisition_imports WHERE bundle_sha256=?", (summary["bundle_sha256"],)).fetchone()
            if prior:
                conn.rollback()
                return {**summary, "imported": False, "idempotent_replay": True, "import_id": prior[0]}
            # 3. Reject skipped/overlapping slices independently for each cursor stream.
            for stream in CURSOR_STREAMS:
                start = manifest["files"][f"{stream}.jsonl"]["after"]
                current = conn.execute("SELECT next_after FROM external_acquisition_cursors WHERE crawl_id=? AND stream=?", (crawl_id, stream)).fetchone()
                if current and current[0] != start:
                    raise ExternalAcquisitionError(f"{stream} cursor starts at {start}, recipient expects {current[0]}")
                if not current and start != 0:
                    raise ExternalAcquisitionError(f"{stream} cursor begins at {start} without an imported checkpoint")
            # 4. Insert sources, attempts, link edges and bodies; conflicting IDs abort all.
            for stream in STREAMS:
                table = {"sources": "external_acquisition_sources", "documents": "external_acquisition_documents",
                         "links": "external_acquisition_links", "content": "external_acquisition_content"}[stream]
                for record in _records(root / f"{stream}.jsonl"):
                    record_id = record["id"]
                    encoded = _canonical(record)
                    if stream == "content":
                        body = base64.b64decode(record["body_base64"], validate=True)
                        existing = conn.execute("SELECT content_length,body FROM external_acquisition_content WHERE crawl_id=? AND id=?", (crawl_id,record_id)).fetchone()
                        if existing and (existing[0] != len(body) or existing[1] != body):
                            raise ExternalAcquisitionError(f"conflicting content identity {record_id}")
                        if not existing:
                            conn.execute("INSERT INTO external_acquisition_content VALUES(?,?,?,?)", (crawl_id,record_id,len(body),body))
                            inserted[stream] += 1
                    else:
                        existing = conn.execute(f"SELECT record_json FROM {table} WHERE crawl_id=? AND id=?", (crawl_id, record_id)).fetchone()
                    if stream != "content" and existing:
                        if existing[0] != encoded:
                            raise ExternalAcquisitionError(f"conflicting {stream} identity {record_id}")
                    elif stream == "documents" and not existing:
                        conn.execute("INSERT INTO external_acquisition_documents VALUES(?,?,?,?,?)", (crawl_id,record_id,record["document_id"],record.get("content_hash"),encoded))
                        inserted[stream] += 1
                    elif stream == "links" and not existing:
                        conn.execute("INSERT INTO external_acquisition_links VALUES(?,?,?,?)", (crawl_id,record_id,record["parent_id"],encoded))
                        inserted[stream] += 1
                    elif stream == "sources" and not existing:
                        conn.execute("INSERT INTO external_acquisition_sources VALUES(?,?,?)", (crawl_id,record_id,encoded))
                        inserted[stream] += 1
            # Resolve already staged structured references before committing the
            # acquisition slice so conflicting dependencies cannot advance cursors.
            check_staged_references(conn, crawl_id)
            # 5. Detect bundle mutation during import before persisting checkpoints.
            if validate_bundle(root)["bundle_sha256"] != summary["bundle_sha256"]:
                raise ExternalAcquisitionError("bundle changed during import")
            # 6. Checkpoint only after all records pass, then commit one durable unit.
            for stream in CURSOR_STREAMS:
                next_after = manifest["files"][f"{stream}.jsonl"]["next_after"]
                conn.execute("INSERT INTO external_acquisition_cursors VALUES(?,?,?,?) ON CONFLICT(crawl_id,stream) DO UPDATE SET next_after=excluded.next_after,updated_at=excluded.updated_at", (crawl_id,stream,next_after,stamp))
            cursor_json = json.dumps(summary["cursors"], sort_keys=True)
            cur = conn.execute("INSERT INTO external_acquisition_imports(crawl_id,bundle_sha256,producer_version,imported_at,source_count,document_count,link_count,content_count,cursors_json) VALUES(?,?,?,?,?,?,?,?,?)", (crawl_id,summary["bundle_sha256"],manifest["producer_version"],stamp,*[summary["counts"][n] for n in STREAMS],cursor_json))
            conn.commit()
            return {**summary, "imported": True, "idempotent_replay": False, "import_id": cur.lastrowid, "inserted": inserted}
        except Exception:
            conn.rollback()
            raise


def import_inbox_bundle(name: str) -> dict[str, Any]:
    """Import a bundle selected by one name under the fixed MCP inbox directory.

    Args:
        name: Single directory name; paths and separators are rejected.
    Returns:
        The standard import summary after contract validation and commit.
    """
    # 1. Keep MCP's selection to one validated basename, never a client path.
    if not name or name in {".", ".."} or "/" in name or "\\" in name or Path(name).name != name:
        raise ExternalAcquisitionError("bundle name must be one directory name")
    base = Path.cwd()
    jobpipe_dir = base / ".jobpipe"
    acquisition_dir = jobpipe_dir / "external-acquisition"
    inbox = base / ".jobpipe" / "external-acquisition" / "inbox"
    # 2. Reject linked inbox ancestors as well as a linked selected bundle.
    if jobpipe_dir.is_symlink() or acquisition_dir.is_symlink() or inbox.is_symlink() or not inbox.is_dir():
        raise ExternalAcquisitionError("external acquisition inbox is unavailable")
    candidate = inbox / name
    if candidate.is_symlink() or candidate.resolve().parent != inbox.resolve():
        raise ExternalAcquisitionError("bundle path is unsafe")
    # 3. Reuse the same verifier/transaction path as the explicit CLI importer.
    return import_bundle(candidate)


def history(limit: int = 100) -> dict[str, Any]:
    """List bounded import summaries without exposing stored body content.

    Args:
        limit: Maximum number of newest import rows to return.
    Returns:
        Import metadata and decoded independent cursor summaries.
    """
    with closing(connect(mode="ro")) as conn:
        rows = conn.execute("SELECT * FROM external_acquisition_imports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [{**dict(row), "cursors": json.loads(row["cursors_json"])} for row in rows], "total": len(rows)}


def cursors(crawl_id: str | None = None) -> dict[str, Any]:
    """Report independent producer stream checkpoints.

    Args:
        crawl_id: Optional opaque producer crawl ID filter.
    Returns:
        Ordered cursor rows; absent streams have no row yet.
    """
    with closing(connect(mode="ro")) as conn:
        rows = conn.execute("SELECT crawl_id,stream,next_after,updated_at FROM external_acquisition_cursors WHERE (? IS NULL OR crawl_id=?) ORDER BY crawl_id,stream", (crawl_id,crawl_id)).fetchall()
    return {"items": [dict(row) for row in rows], "total": len(rows)}


def documents(crawl_id: str, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """List bounded acquisition document metadata, retaining raw fields.

    Args:
        crawl_id: Producer crawl identity.
        limit: Maximum number of records to return.
        offset: Number of stable-ID-ordered records to skip.
    Returns:
        Untrusted producer records; body bytes are excluded.
    """
    with closing(connect(mode="ro")) as conn:
        rows = conn.execute("SELECT record_json FROM external_acquisition_documents WHERE crawl_id=? ORDER BY id LIMIT ? OFFSET ?", (crawl_id,limit,offset)).fetchall()
    return {"items": [json.loads(row[0]) for row in rows], "total": len(rows), "offset": offset, "limit": limit}


def inspect_document(crawl_id: str, attempt_id: str) -> dict[str, Any]:
    """Inspect one attempt and content availability without returning bytes.

    Args:
        crawl_id: Producer crawl identity.
        attempt_id: Opaque producer attempt ID.
    Returns:
        The original record and a retained-body presence/byte-count summary.
    Raises:
        ExternalAcquisitionError: If the attempt does not exist.
    """
    with closing(connect(mode="ro")) as conn:
        row = conn.execute("SELECT record_json FROM external_acquisition_documents WHERE crawl_id=? AND id=?", (crawl_id,attempt_id)).fetchone()
        if not row:
            raise ExternalAcquisitionError("acquisition attempt not found")
        record = json.loads(row[0])
        content = conn.execute("SELECT content_length FROM external_acquisition_content WHERE crawl_id=? AND id=?", (crawl_id,record.get("content_hash"))).fetchone() if record.get("content_hash") else None
    return {"document": record, "content_available": bool(content), "retained_bytes": content[0] if content else None}


def provenance(crawl_id: str, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    """Return bounded seed registrations and link edges for one producer crawl.

    Args:
        crawl_id: Producer crawl identity.
        limit: Maximum rows from each provenance stream.
        offset: Shared stable-ID offset applied independently to both streams.
    Returns:
        Seed and link records with their original references and decisions.
    """
    with closing(connect(mode="ro")) as conn:
        sources = conn.execute("SELECT record_json FROM external_acquisition_sources WHERE crawl_id=? ORDER BY id LIMIT ? OFFSET ?", (crawl_id,limit,offset)).fetchall()
        links = conn.execute("SELECT record_json FROM external_acquisition_links WHERE crawl_id=? ORDER BY id LIMIT ? OFFSET ?", (crawl_id,limit,offset)).fetchall()
    return {"crawl_id": crawl_id, "sources": [json.loads(row[0]) for row in sources],
            "links": [json.loads(row[0]) for row in links], "limit": limit, "offset": offset}


def statistics() -> dict[str, Any]:
    """Report staged record counts and stored content bytes by acquisition.

    Returns:
        Counts for distinct staging populations; it does not infer extracted
        employment candidates or canonical jobs from acquired web documents.
    """
    with closing(connect(mode="ro")) as conn:
        totals = {name: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for name, table in {
            "sources": "external_acquisition_sources", "documents": "external_acquisition_documents",
            "links": "external_acquisition_links", "content": "external_acquisition_content"}.items()}
        bytes_total = conn.execute("SELECT coalesce(sum(content_length),0) FROM external_acquisition_content").fetchone()[0]
        crawls = conn.execute("SELECT count(DISTINCT crawl_id) FROM external_acquisition_imports").fetchone()[0]
    return {"crawls": crawls, "counts": totals, "retained_content_bytes": bytes_total,
            "canonical_jobs_created": 0, "employment_candidates_extracted": 0}
