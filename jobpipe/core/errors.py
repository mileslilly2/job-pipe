"""Shared errors used across Job-Pipe's local service boundaries.

Keeping the structured error type in core lets domain services report stable
error codes without importing the adapter-facing use-case facade.
"""


class ServiceError(ValueError):
    """An expected operation failure with a stable machine-readable code.

    Args:
        code: Stable identifier used by CLI, web, workflow, and MCP adapters.
        message: Human-readable explanation suitable for a local operator.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
