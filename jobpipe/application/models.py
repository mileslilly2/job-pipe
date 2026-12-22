"""Strict agent contracts for supervised application execution.

This module defines the public Pydantic models used to validate execution
inputs and outputs. It performs validation only: no execution, I/O, or
application actions occur here.

Models:
    ExecutionInput: Base contract for execution input payloads. Enables strict
        validation (no type coercion) and forbids unknown fields. It has no
        fields of its own.
    StartInput: Input for starting an execution for a job. Requires ``job_id``
        (a positive integer identifier; no unit is defined) and rejects unknown
        fields. A missing, zero, negative, non-integer, or coercible-only value
        raises a Pydantic validation error under strict mode.
    SessionInput: Input for operating on a session. Requires ``session_id``,
        a string of exactly 36 characters, and rejects unknown fields. Length is
        the only constraint enforced here; the format is not otherwise
        validated, so callers must rely on the upstream identifier contract.
        Invalid length, type, or unknown fields raise a Pydantic validation
        error.
    ExecutionOutput: Root model wrapping a mapping of string keys to arbitrary
        values. It has no field-specific schema, units, or invariants beyond
        being a valid ``dict[str, Any]``; invalid payloads raise a Pydantic
        validation error.

Assumptions and invariants:
    * Models perform validation only; they do not execute applications or I/O.
    * Input models enforce strict typing and contain no undeclared fields;
        serialized input must use the declared field names and JSON types.
    * Constraints are local to individual fields; cross-field consistency and
        external identifier semantics are out of scope.
"""
from __future__ import annotations

from typing import Any
from pydantic import BaseModel, ConfigDict, Field, RootModel


class ExecutionInput(BaseModel):
    """Base input contract: strict types, no coercion, and no extra fields."""

    model_config = ConfigDict(extra="forbid", strict=True)


class StartInput(ExecutionInput):
    """Input for starting execution of a job.

    ``job_id`` is a strictly typed positive integer identifier (no unit).
    Violations of the type, positivity bound, required presence, or unknown
    fields raise a Pydantic validation error.
    """

    job_id: int = Field(gt=0)


class SessionInput(ExecutionInput):
    """Input for addressing an execution session.

    ``session_id`` is a strictly typed string with exactly 36 characters.
    Only length is validated; the identifier format is assumed to be managed
    elsewhere. Invalid type, length, required presence, or unknown fields raise
    a Pydantic validation error.
    """

    session_id: str = Field(min_length=36, max_length=36)


class ExecutionOutput(RootModel[dict[str, Any]]):
    """Execution output modeled as a root ``dict[str, Any]``.

    Keys are strings and values are arbitrary. No units or field-level
    invariants are defined here; payloads that do not validate as this mapping
    raise a Pydantic validation error.
    """
