from __future__ import annotations

import json
from typing import Any


class DocmostConnectError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 500,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.details = details or {}

    def __str__(self) -> str:
        """Keep structured gateway failures useful when MCP serializes exceptions."""
        prefix = f"{self.code}: {self.message}"
        if not self.details:
            return prefix
        return f"{prefix}; details={json.dumps(self.details, ensure_ascii=False, sort_keys=True)}"


def upstream_error(status_code: int) -> DocmostConnectError:
    if status_code == 401:
        return DocmostConnectError(
            "DOCMOST_AUTH_FAILED", "Docmost authentication failed", status_code=502
        )
    if status_code == 403:
        return DocmostConnectError("DOCMOST_FORBIDDEN", "Docmost denied access", status_code=403)
    if status_code == 404:
        return DocmostConnectError("PAGE_NOT_FOUND", "Resource not found", status_code=404)
    if status_code == 429:
        return DocmostConnectError(
            "DOCMOST_RATE_LIMITED",
            "Docmost rate limit exceeded",
            status_code=503,
            retryable=True,
        )
    if status_code >= 500:
        return DocmostConnectError(
            "DOCMOST_UNAVAILABLE",
            "Docmost is temporarily unavailable",
            status_code=503,
            retryable=True,
        )
    return DocmostConnectError("DOCMOST_REQUEST_FAILED", "Docmost request failed", status_code=502)
