"""Idempotency receipts and workspace serialization for opportunity actions.

External agents may retry bounded requests or issue concurrent calls. Each
request with a ``request_id`` is bound to one operation and canonical argument
hash; exact retries return the prior receipt and conflicting reuse fails closed.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
import re
from typing import Any, Callable, Iterator

from jobpipe.core.persistence.database import connect
from jobpipe.core.utils import now_iso, root_dir


def _canonical(value: Any) -> str:
    """Serialize arguments/results deterministically for request hashing."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def request_hash(payload: Any) -> str:
    """Hash an operation's canonical request payload."""
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


@contextmanager
def _action_lock() -> Iterator[None]:
    """Serialize opportunity mutations across local processes."""
    directory = root_dir() / ".jobpipe"
    if directory.is_symlink():
        raise ValueError("Unsafe workspace state directory")
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / "opportunity-actions.lock"
    if path.is_symlink():
        raise ValueError("Unsafe opportunity action lock")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            raise ValueError("Could not serialize opportunity action") from exc
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


action_lock = _action_lock


def run_idempotent(operation: str, request_id: str | None, arguments: dict[str, Any],
                   action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one bounded action once per ``(operation, request_id)``.

    Args:
        operation: Stable operation name such as ``"verify_batch"``.
        request_id: Optional caller idempotency key (1–100 safe characters).
        arguments: Canonical arguments used to detect conflicting reuse.
        action: Zero-argument callable performing the operation.

    Returns:
        The action result with ``request_id`` and ``idempotent_replay`` fields.
        Exact retries return the stored receipt without re-running side effects.

    Raises:
        ValueError: If the request identifier or workspace lock is invalid.
        ServiceError: If a request ID is reused with different arguments.
    """
    if request_id is None:
        result = action()
        result.setdefault("idempotent_replay", False)
        return result
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", request_id):
        raise ValueError("request_id must contain 1–100 letters, digits, dot, colon, dash or underscore")
    digest = request_hash(arguments | {"operation": operation})
    with _action_lock():
        with closing(connect(mode="ro")) as conn:
            prior = conn.execute(
                "SELECT request_hash,result_json FROM opportunity_action_receipts WHERE operation=? AND request_id=?",
                (operation, request_id),
            ).fetchone()
        if prior:
            if prior["request_hash"] != digest:
                from jobpipe.core.errors import ServiceError
                raise ServiceError("invalid_arguments", "Request ID already belongs to different opportunity action arguments")
            stored = json.loads(prior["result_json"])
            stored.update({"request_id": request_id, "idempotent_replay": True})
            return stored
        result = action()
        result.setdefault("idempotent_replay", False)
        result["request_id"] = request_id
        with closing(connect(mode="rw")) as conn:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""INSERT INTO opportunity_action_receipts
                (operation,request_id,request_hash,result_json,created_at) VALUES(?,?,?,?,?)""",
                (operation, request_id, digest, _canonical(result), now_iso()))
            conn.commit()
        return result
