"""Error codes and the uniform response envelope returned by every tool.

Every tool returns:
    {"ok": true,  "data": {...}, "error": null}
    {"ok": false, "data": null,  "error": {"code": "...", "message": "...", "hint": "..."}}
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"
    PATH_NOT_FOUND = "PATH_NOT_FOUND"
    NOT_A_DIRECTORY = "NOT_A_DIRECTORY"
    PATH_NOT_ALLOWED = "PATH_NOT_ALLOWED"
    PROTECTED_PATH = "PROTECTED_PATH"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    TIMEOUT = "TIMEOUT"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    INVALID_TOKEN = "INVALID_TOKEN"
    ITEM_NOT_FOUND = "ITEM_NOT_FOUND"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class CleanerError(Exception):
    """Expected, user-facing failure. Converted to a structured error response."""

    def __init__(self, code: ErrorCode, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code.value, "message": self.message, "hint": self.hint}


def ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data, "error": None}


def fail(code: ErrorCode, message: str, hint: str | None = None) -> dict[str, Any]:
    return {"ok": False, "data": None, "error": CleanerError(code, message, hint).to_dict()}
