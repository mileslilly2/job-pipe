"""Contract and persistence tests for Neon Crawler export-v1 recipient staging."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path
import shutil

import pytest

from jobpipe.core.persistence.database import connect, initialize_schema
from jobpipe.discovery.external_acquisition import ExternalAcquisitionError, cursors, import_bundle, validate_bundle

FIXTURE = Path(__file__).parent / "fixtures" / "neon-crawler-export-v1"


def _workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Initialize an isolated recipient DB without touching the active workspace."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(tmp_path)
    with connect() as conn:
        initialize_schema(conn)


def _bundle(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "export"
    shutil.copytree(FIXTURE, target)
    return target


def _rewrite_bundle(bundle: Path, manifest: dict, streams: dict[str, list[dict]]) -> None:
    """Rebuild a valid small v1 slice after deterministic test mutations."""
    for name in ("sources", "documents", "links", "content"):
        payload = b"".join((json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode() for row in streams[name])
        (bundle / f"{name}.jsonl").write_bytes(payload)
        entry = manifest["files"][f"{name}.jsonl"]
        entry.update(bytes=len(payload), count=len(streams[name]), sha256=hashlib.sha256(payload).hexdigest())
    manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    (bundle / "manifest.json").write_bytes(manifest_bytes)
    digests = {f"{name}.jsonl": manifest["files"][f"{name}.jsonl"]["sha256"] for name in streams}
    digests["manifest.json"] = hashlib.sha256(manifest_bytes).hexdigest()
    (bundle / "checksums.sha256").write_text("".join(f"{digests[name]}  {name}\n" for name in sorted(digests)))


def test_authentic_fixture_import_is_idempotent_and_preserves_provenance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _workspace(monkeypatch, tmp_path / "workspace")
    bundle = _bundle(tmp_path)
    assert validate_bundle(bundle)["counts"] == {"sources": 1, "documents": 4, "links": 3, "content": 2}
    first = import_bundle(bundle)
    replay = import_bundle(bundle)
    assert first["imported"] is True
    assert replay["idempotent_replay"] is True
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM external_acquisition_documents").fetchone()[0] == 4
        record = json.loads(conn.execute("SELECT record_json FROM external_acquisition_documents WHERE document_id=(SELECT document_id FROM external_acquisition_documents WHERE record_json LIKE '%archive%' LIMIT 1)").fetchone()[0])
        assert record["crawl_id"] == "4b7c10222c1a448c98c842df17b6aedd"
        assert record["original_url"] == "https://example.org/archive"
        assert record["final_url"] == "https://example.org/archive"
        assert conn.execute("SELECT count(*) FROM discovered_jobs").fetchone()[0] == 0


def test_checksum_failure_changes_neither_rows_nor_cursors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _workspace(monkeypatch, tmp_path / "workspace")
    bundle = _bundle(tmp_path)
    with (bundle / "documents.jsonl").open("ab") as handle:
        handle.write(b" ")
    with pytest.raises(ExternalAcquisitionError, match="checksum"):
        import_bundle(bundle)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT count(*) FROM external_acquisition_imports").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM external_acquisition_cursors").fetchone()[0] == 0


def test_unsupported_version_is_rejected_and_symlink_member_is_rejected(tmp_path: Path) -> None:
    bundle = _bundle(tmp_path)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["schema_version"] = 2
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ExternalAcquisitionError, match="unsupported"):
        validate_bundle(bundle)
    clean = _bundle(tmp_path / "linked")
    source = clean / "sources.jsonl"
    source.unlink()
    source.symlink_to(clean / "documents.jsonl")
    with pytest.raises(ExternalAcquisitionError, match="unsafe"):
        validate_bundle(clean)


def test_representative_v060_database_migration_preserves_application_history(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _workspace(monkeypatch, tmp_path / "workspace")
    with connect() as conn:
        conn.execute("INSERT INTO jobs(provider,external_id,title,company,discovered_at,created_at,updated_at) VALUES('manual','prior','Prior role','Example','2026-01-01','2026-01-01','2026-01-01')")
        job_id = conn.execute("SELECT id FROM jobs WHERE external_id='prior'").fetchone()[0]
        conn.execute("INSERT INTO applications(job_id,status,followup_at,created_at,updated_at) VALUES(?,'applied','2026-01-09','2026-01-02','2026-01-02')", (job_id,))
        conn.commit()
    with connect() as conn:
        initialize_schema(conn)
        application = conn.execute("SELECT status,followup_at FROM applications WHERE job_id=?", (job_id,)).fetchone()
        assert tuple(application) == ("applied", "2026-01-09")
        assert conn.execute("SELECT count(*) FROM external_acquisition_documents").fetchone()[0] == 0


def test_incremental_independent_cursors_and_conflict_rollback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _workspace(monkeypatch, tmp_path / "workspace")
    first = _bundle(tmp_path / "first")
    import_bundle(first)
    second = _bundle(tmp_path / "second")
    manifest = json.loads((second / "manifest.json").read_text())
    records = {name: [json.loads(line) for line in (second / f"{name}.jsonl").read_text().splitlines()]
               for name in ("sources", "documents", "links", "content")}
    records = {name: [] for name in records}
    for name, after in (("sources", 1), ("documents", 4), ("links", 3)):
        manifest["files"][f"{name}.jsonl"].update(after=after, next_after=after)
    _rewrite_bundle(second, manifest, records)
    result = import_bundle(second)
    assert result["imported"] is True
    assert {item["stream"]: item["next_after"] for item in cursors()["items"]} == {"sources": 1, "documents": 4, "links": 3}

    conflict = _bundle(tmp_path / "conflict")
    manifest = json.loads((conflict / "manifest.json").read_text())
    source = json.loads((conflict / "sources.jsonl").read_text())
    source["original_url"] = "https://example.org/second-seed"
    source["normalized_url"] = source["original_url"]
    source["provenance"] = "incremental seed"
    source["id"] = hashlib.sha256(json.dumps(("seed", source["profile"], source["original_url"], source["provenance"]), ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
    manifest["files"]["sources.jsonl"].update(after=1, next_after=2)
    manifest["files"]["documents.jsonl"].update(after=4, next_after=4)
    manifest["files"]["links.jsonl"].update(after=3, next_after=3)
    manifest["includes_content"] = False
    streams = {name: [] for name in ("sources", "documents", "links", "content")}
    streams["sources"] = [source]
    conflicting_document = json.loads((conflict / "documents.jsonl").read_text().splitlines()[0])
    conflicting_document["retrieved_at"] = "2026-12-24T00:00:00.000000+00:00"
    streams["documents"] = [conflicting_document]
    manifest["files"]["documents.jsonl"].update(after=4, next_after=5)
    _rewrite_bundle(conflict, manifest, streams)
    with pytest.raises(ExternalAcquisitionError, match="conflicting documents"):
        import_bundle(conflict)
    with connect(mode="ro") as conn:
        assert conn.execute("SELECT next_after FROM external_acquisition_cursors WHERE stream='sources'").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM external_acquisition_imports").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM external_acquisition_sources").fetchone()[0] == 1
