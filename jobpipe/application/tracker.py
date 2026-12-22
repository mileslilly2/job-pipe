"""Local application-status and follow-up tracking contracts.

This module validates status values and delegates application-record persistence
to database helpers.  It does not define the record schema or enforce a
transition graph: every status in ``ALLOWED_STATUSES`` can be passed to
``update_status`` regardless of the currently stored status.

Public names:
    ApplicationStatus: Imported status annotation used by the allowlist; its
        definition belongs to ``jobpipe.models``.
    ALLOWED_STATUSES: Runtime status allowlist, in declared iteration order.
    DEFAULT_FOLLOWUP_DAYS: Number of days between an ``applied`` update and its
        automatically assigned follow-up time.
    due_followups: Delegate a due-follow-up query to the persistence layer.
    update_status: Persist a status and notes, and schedule a follow-up for
        ``applied`` updates.

There are no locally enforced terminal statuses or automatic status advances.
Follow-up times are generated in UTC; database-specific query, locking, and
transaction behavior remains the responsibility of the persistence helpers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobpipe.core.persistence import due_followups as db_due_followups, set_followup_at, set_status
from jobpipe.core.models import ApplicationStatus


# Valid persisted status strings; checked before either database-helper call.
ALLOWED_STATUSES: tuple[ApplicationStatus, ...] = (
    "saved",
    "analyzed",
    "ready_to_apply",
    "applied",
    "rejected",
    "interview",
    "offer",
    "ignored",
    "archived",
)

# Offset used for automatic follow-ups, measured in 24-hour days.
DEFAULT_FOLLOWUP_DAYS = 7


def _default_followup_at() -> str:
    """Return seven days from now in UTC as a second-precision ISO 8601 string.

    The value includes an explicit UTC offset (``+00:00``); microseconds are
    discarded to truncate the value to whole seconds.  A fresh value is computed
    on every call.
    """
    return (datetime.now(UTC) + timedelta(days=DEFAULT_FOLLOWUP_DAYS)).isoformat(timespec="seconds")


def due_followups(limit: int = 20):
    """Return the persistence layer's due-follow-up query result unchanged.

    Args:
        limit: Query limit forwarded unchanged to ``db_due_followups``;
            defaults to 20.  This wrapper performs no type or range validation.

    Returns:
        The unmodified return value of ``db_due_followups(limit)``.  Its record
        and container types are defined by the database layer, not this module.

    Each call forwards a fresh query; the wrapper adds no validation, caching,
    persistence writes, or error handling of its own.  Interpretation of "due",
    invalid-limit behavior, and database exceptions are delegated to the helper.
    """
    return db_due_followups(limit)


def update_status(job_id: int, status: str, notes: str = "") -> None:
    """Persist an application status and conditionally schedule a follow-up.

    Args:
        job_id: Application identifier forwarded unchanged to both persistence
            helpers.  It is not otherwise validated here.
        status: A string equal to one of ``"saved"``, ``"analyzed"``,
            ``"ready_to_apply"``, ``"applied"``, ``"rejected"``,
            ``"interview"``, ``"offer"``, ``"ignored"``, or ``"archived"``.
        notes: Text forwarded unchanged with the status; defaults to the empty
            string.  No content or length validation is performed here.

    Returns:
        None.  Persistence-helper return values are discarded.

    State transitions and persistence:
        The current status is not read, so every allowed value is accepted from
        every prior state, including a repeat of the same state.  Status and
        notes are persisted first.  For ``"applied"`` only, the follow-up is
        then set to the current UTC time plus seven days, represented at second
        precision in ISO 8601 format.  Other statuses make no follow-up write
        through this function and therefore do not clear or reschedule it here.

    Idempotency and errors:
        No idempotency or no-op check is performed: every valid call invokes the
        status writer, and every repeated ``"applied"`` call computes and stores
        a new follow-up timestamp.  An invalid status raises ``ValueError`` with
        ``"Unsupported status: <status>"`` before either persistence call.
        Helper exceptions propagate.  In particular, if follow-up persistence
        fails after an ``"applied"`` status write, this function does not undo
        that earlier write.
    """
    # 1. Reject unsupported values before making any persistence changes.
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    # 2. Record the requested state directly; no previous-state check is needed.
    set_status(job_id, status, notes)
    if status == "applied":
        # 3. Applied applications get a fresh UTC follow-up seven days out.
        set_followup_at(job_id, _default_followup_at())
