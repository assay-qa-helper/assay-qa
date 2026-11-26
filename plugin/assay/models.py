"""Records returned by the service. JSON-serialisable through to_dict()."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


def _plain(v: Any) -> Any:
    if isinstance(v, (UUID, datetime)):
        return str(v) if isinstance(v, UUID) else v.isoformat()
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


class Record:
    def to_dict(self) -> dict:
        return _plain(asdict(self))


@dataclass(frozen=True)
class User(Record):
    id: UUID
    name: str
    email: str | None = None


@dataclass(frozen=True)
class Project(Record):
    id: UUID
    key: str
    name: str
    settings: dict
    settings_version: int


@dataclass(frozen=True)
class Source(Record):
    id: UUID
    project_key: str
    kind: str
    title: str
    content: str
    origin: str
    metadata: dict
    author: str
    created_at: datetime


@dataclass(frozen=True)
class SearchHit(Record):
    kind: str  # 'source' | 'knowledge'
    id: UUID
    title: str
    snippet: str
    rank: float


@dataclass(frozen=True)
class Citation(Record):
    source_id: UUID
    quote: str


@dataclass(frozen=True)
class KnowledgeRevision(Record):
    id: UUID
    item_id: UUID
    project_key: str
    type: str
    version: int
    title: str
    body: str
    status: str
    citations: list[Citation]
    author: str
    created_at: datetime


@dataclass(frozen=True)
class Question(Record):
    id: UUID
    project_key: str
    text: str
    status: str
    resolution: str | None
    source_ids: list[UUID]
    knowledge_item_ids: list[UUID]
    author: str
    resolved_by: str | None
    resolved_revision_id: UUID | None
    created_at: datetime


@dataclass(frozen=True)
class Step(Record):
    action: str
    expected: str


@dataclass(frozen=True)
class TestVersion(Record):
    __test__ = False  # not a pytest class
    id: UUID
    key: str
    project_key: str
    version: int
    title: str
    preconditions: str
    steps: list[Step]
    story_ref: str | None
    status: str
    knowledge_revision_ids: list[UUID]
    author: str
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class Evidence(Record):
    id: UUID
    run_id: UUID
    label: str
    sha256: str
    size_bytes: int
    media_type: str
    path: str


@dataclass(frozen=True)
class Run(Record):
    id: UUID
    test_key: str
    test_version: int
    environment: str
    method: str
    driver: str | None
    status: str
    actual: str | None
    verdict: str | None
    observations: list[str]
    evidence: list[Evidence]
    author: str
    created_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class Session(Record):
    id: UUID
    project_key: str
    story_key: str
    version: int
    state: dict
    updated_by: str
    updated_at: datetime


@dataclass(frozen=True)
class GateApproval(Record):
    gate: str
    approver: str
    note: str | None
    created_at: datetime
