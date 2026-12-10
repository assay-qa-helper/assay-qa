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


class SchemaMismatch(Unavailable):
    """The shared database's schema version does not match this Assay (too new, or too old to migrate here)."""
    code = "schema_mismatch"

    def __init__(self, message: str, db_version: int, client_version: int):
        super().__init__(message)
        self.db_version, self.client_version = db_version, client_version


class PartiallyCreated(QAError):
    """The tracker created the issue, but some later steps (fields, links, attachments) failed. The key exists:
    never create the issue again; finish only `problems`."""
    code = "partially_created"

    def __init__(self, key: str, problems: list[str]):
        super().__init__(f"{key} was created, but " + "; ".join(problems) +
                         ". Do only these by hand (or retry just them); everything else was done.")
        self.key, self.problems = key, list(problems)

    def to_dict(self) -> dict:
        return {**super().to_dict(), "key": self.key, "problems": self.problems}
