"""Structured exit codes and error types for mcpshimkit."""

from __future__ import annotations

from typing import Any

EXIT_OK = 0
EXIT_BLOCKED = 1
EXIT_UNABLE = 2


class McpShimKitError(Exception):
    """Base error carrying an explicit three-state exit code and machine code."""

    exit_code: int = EXIT_UNABLE
    status: str = "unable"

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "exit_code": self.exit_code,
            "error": {
                "code": self.code,
                "message": self.message,
            },
        }
        if self.details:
            payload["error"]["details"] = self.details
        return payload


class BlockedError(McpShimKitError):
    """Policy violation, tool error, or strict output guard block (exit 1)."""

    exit_code = EXIT_BLOCKED
    status = "blocked"


class UnableError(McpShimKitError):
    """Invalid CLI arguments, unsafe/malformed input, or existing create-only output (exit 2)."""

    exit_code = EXIT_UNABLE
    status = "unable"
