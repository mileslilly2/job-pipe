"""Shared strict request-model bases used by domain and adapter contracts.

Keeping these Pydantic bases in core prevents discovery and workflow models
from importing an interface adapter merely to inherit validation defaults.
The MCP contract module re-exports the same classes for existing imports.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Pagination(Input):
    limit: int = Field(default=20, ge=1, le=100, description="Maximum results, from 1 to 100.")
    offset: int = Field(default=0, ge=0, description="Zero-based result offset.")
