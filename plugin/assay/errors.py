"""Errors carried to the CLI as {"ok": false, "error": {"code", "message"}}."""
from __future__ import annotations


class QAError(Exception):
    code = "error"

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class Conflict(QAError):
    code = "conflict"

    def __init__(self, message: str, current: dict | None = None):
        super().__init__(message)
        self.current = current

    def to_dict(self) -> dict:
        d = super().to_dict()
        if self.current is not None:
            d["current"] = self.current
        return d


class NotFound(QAError):
    code = "not_found"


class Invalid(QAError):
    code = "invalid"


class NotApproved(QAError):
    code = "not_approved"


class Unavailable(QAError):
    code = "unavailable"
