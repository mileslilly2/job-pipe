"""Strict agent contracts for supervised application execution."""
from __future__ import annotations

from typing import Any
from pydantic import BaseModel, ConfigDict, Field, RootModel


class ExecutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartInput(ExecutionInput):
    job_id: int = Field(gt=0)


class SessionInput(ExecutionInput):
    session_id: str = Field(min_length=36, max_length=36)


class ExecutionOutput(RootModel[dict[str, Any]]):
    pass

