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
    archived_at: datetime | None = None
    archive_note: str | None = None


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
    structured: dict = field(default_factory=dict)
    area_key: str | None = None
    note: str | None = None  # where the status change was made, e.g. "via: ui"
    basis: str | None = None  # documented | answered | observed | inferred
    pending: bool = False  # a proposal waiting next to the current rule
    decided_by: str | None = None  # user name
    decided_at: datetime | None = None
    decision_note: str | None = None
    session_key: str | None = None
    agent: str | None = None  # agent name of the run that wrote it
    supersedes_version: int | None = None
    planned_for: str | None = None  # story key the revision is planned for
    planned_when: str | None = None  # free text: a flag or a fix version
    planned_flag: str | None = None
    planned_removal: bool = False
    retired_at: datetime | None = None  # the item was retired; it takes no new revision
    retired_into: UUID | None = None  # the item it was merged into, when retired into one
    open_marks: list = field(default_factory=list)  # [{id, label, other, reason}] pair marks still open on the item

    @property
    def decision(self) -> str | None:
        """accepted | rejected once a decision is recorded on the revision, else None."""
        if self.decided_at is None:
            return None
        return "rejected" if self.status == "disputed" else "accepted"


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
    note: str | None = None  # where the answer was given, e.g. "via: ui"
    session_key: str | None = None  # the session the question belongs to; its session page lists it


@dataclass(frozen=True)
class Step(Record):
    action: str
    expected: str
    basis: str = "rule"           # rule: backed by knowledge, docs or an answer; observed: current behaviour only
    citation: str | None = None   # "<source id>::<exact quote>" for a rule-based expected result
    app: str | None = None        # the app the step acts on; None: the project's default app

    def to_dict(self) -> dict:
        d = super().to_dict()
        if d.get("app") is None:
            d.pop("app", None)  # steps without an app are stored exactly as before apps existed
        return d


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
    area_ref: str | None = None  # legacy: the single area old versions carried; never written now
    marks: dict | None = None  # {'obsolete': bool, 'needs_change': {note, at, by} | None}
    areas: list[str] = field(default_factory=list)  # area keys of the test's current membership
    origin_session: str | None = None  # key of the session the test came from (version 1's)
    provenance: str | None = None  # how that is known: recorded, exact, story, inferred, unknown, set_by_user
    agent_run_id: UUID | None = None  # the agent run that wrote this version
    open_marks: list = field(default_factory=list)  # [{id, label, other, reason}] pair marks still open on the test

    def to_dict(self) -> dict:
        d = super().to_dict()
        d["steps"] = [s.to_dict() for s in self.steps]  # asdict() bypasses Step.to_dict (which drops an unset app)
        return d


@dataclass(frozen=True)
class Evidence(Record):
    id: UUID
    run_id: UUID | None
    label: str
    sha256: str
    size_bytes: int
    media_type: str
    path: str
    step: int | None = None
    kind: str | None = None
    attached_after_run: bool = False
    project_id: UUID | None = None
    agent_run_id: UUID | None = None


@dataclass(frozen=True)
class RunStep(Record):
    step: int
    status: str
    action: str
    expected: str
    actual: str
    reason: str
    credential_alias: str | None
    rule: dict
    data_note: str | None = None
    app: str | None = None  # the app the step acted on; None: the default app

    def to_dict(self) -> dict:
        d = super().to_dict()
        if d.get("app") is None:
            d.pop("app", None)
        return d


@dataclass(frozen=True)
class Credential(Record):
    project_key: str
    alias: str
    type: str
    description: str
    purpose: str
    fields: list
    created_by: str
    created_at: datetime
    set_here: dict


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
    kind: str = "official"
    execution_key: str | None = None
    steps: list[RunStep] = field(default_factory=list)
    failure_summary: str | None = None
    voided_at: datetime | None = None
    void_reason: str | None = None
    replaced_by: UUID | None = None
    video: str | None = None
    video_reason: str | None = None
    apps: dict | None = None  # {app: {driver, machine_kind}} the run used; None for runs from before apps

    def to_dict(self) -> dict:
        d = super().to_dict()
        d["steps"] = [s.to_dict() for s in self.steps]  # asdict() bypasses RunStep.to_dict
        if d.get("apps") is None:
            d.pop("apps", None)
        return d


@dataclass(frozen=True)
class Session(Record):
    id: UUID
    project_key: str
    story_key: str
    version: int
    state: dict
    updated_by: str
    updated_at: datetime
    key: str
    subject_kind: str
    subject_ref: str
    title: str | None
    lifecycle: str
    created_by: str
    created_at: datetime
    display_status: str
    waiting: dict
    running_agents: list


@dataclass(frozen=True)
class GateApproval(Record):
    gate: str
    approver: str
    note: str | None
    created_at: datetime


@dataclass(frozen=True)
class Area(Record):
    id: UUID
    key: str
    project_key: str
    version: int
    name: str
    description: str
    parent_key: str | None
    status: str
    action_policy: str
    exclusions: list[str]
    author: str
    created_at: datetime
    merged_into: str | None = None
    test_count: int | None = None
    note: str | None = None


@dataclass(frozen=True)
class AreaSuggestion(Record):
    id: UUID
    project_key: str
    test_key: str
    area: str | None
    new_name: str | None
    reason: str
    status: str
    created_by: str
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_note: str | None = None


@dataclass(frozen=True)
class Exploration(Record):
    id: UUID
    project_key: str
    environment: str
    roles: list[str]
    area_keys: list[str]
    budget_minutes: int
    budget_entries: int
    status: str
    safety: dict
    counts: dict
    started_by: str
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime
    finished_at: datetime | None
    goal: str | None = None
    session: str | None = None  # key of the exploration's session


@dataclass(frozen=True)
class FrontierEntry(Record):
    id: UUID
    project_key: str
    area_key: str | None
    environment: str
    role: str
    locator: str
    title: str
    status: str
    reason: str | None
    explored_at: datetime | None
    source_ids: list[UUID]


@dataclass(frozen=True)
class TestSet(Record):
    __test__ = False  # not a pytest class

    key: str
    project_key: str
    name: str
    description: str
    area_key: str | None
    test_keys: list[str]
    created_by: str
    created_at: datetime
    archived: bool


@dataclass(frozen=True)
class TestPlan(Record):
    __test__ = False  # not a pytest class

    key: str
    project_key: str
    name: str
    description: str
    entries: list[dict]
    links: list[dict]
    created_by: str
    created_at: datetime
    archived: bool


@dataclass(frozen=True)
class ExecutionItem(Record):
    test_key: str
    version: int
    position: int
    from_plan: str | None
    verdict: str  # pass | fail | blocked | not_run
    run_ids: list[str]
    first_verdict: str | None = None
    final_verdict: str | None = None
    version_changed: dict | None = None
    needs_change: dict | None = None  # the test's needs-change mark ({note, at}) frozen when the item was created


@dataclass(frozen=True)
class Execution(Record):
    key: str
    project_key: str
    title: str
    environment: str
    status: str  # open | finished
    parent_key: str | None
    plan_keys: list[str]
    items: list[ExecutionItem]
    sub_keys: list[str]
    created_by: str
    created_at: datetime
    finished_at: datetime | None
    standalone: bool = False  # the one-item execution of a plain official run


@dataclass(frozen=True)
class Bug(Record):
    key: str
    project_key: str
    summary: str
    description: str
    fields: dict
    status: str                 # draft (waits for the user), filed (in the tracker), dismissed
    tracker_key: str | None
    tracker_url: str | None
    note: str | None
    run_ids: list[str]
    test_keys: list[str]
    created_by: str
    created_at: datetime
    decided_by: str | None
    decided_at: datetime | None


@dataclass(frozen=True)
class Anomaly(Record):
    key: str
    project_key: str
    category: str               # error, slow, security, other
    title: str
    detail: str
    url: str | None
    signature: str              # the cause: category, place pattern and message pattern
    area_key: str | None
    role: str | None
    environment: str | None
    numbers: dict
    repro: str | None
    repeated: bool | None       # true: happened again on repeat; false: seen once; None: not repeated
    seen_count: int
    status: str                 # open (waits for the user), dismissed, bug
    decision_note: str | None
    bug_key: str | None
    seen_before: str | None     # the newest earlier dismissed anomaly with the same cause
    seen_before_note: str | None
    exploration_id: str | None
    evidence: list[str]
    created_by: str
    created_at: datetime
    last_seen_at: datetime
    decided_by: str | None
    decided_at: datetime | None


@dataclass(frozen=True)
class AgentRun(Record):
    id: UUID
    project_key: str
    session_key: str | None
    agent: str
    mode: str | None
    item: str
    status: str
    browser: str | None
    claude_agent_id: str | None
    host: str
    started_by: str
    started_at: datetime
    finished_at: datetime | None
    stale: bool
    claude_session_id: str | None = None


REF_KINDS = ("session", "artifact", "question", "knowledge", "source", "test", "run", "execution", "bug", "area",
             "evidence")
REF_RELS = ("about", "evidence", "contradicts", "verifies", "derived_from", "produced_by", "duplicates", "supersedes",
            "relates_to")


@dataclass(frozen=True)
class RefTarget:
    kind: str
    id: UUID
    version: int | None = None
    step: int | None = None


def parse_ref(text: str, resolve=None) -> tuple[RefTarget, str]:
    """`kind:id[@version][#step][:rel]` -> (target, rel). `id` is a UUID or, for kinds that have keys, a key that
    `resolve(kind, key)` turns into a UUID. rel defaults to `about`."""
    import re
    from assay.errors import Invalid

    kind, sep, rest = (text or "").partition(":")
    if not sep or kind not in REF_KINDS:
        raise Invalid(f"'{text}': expected kind:id[@version][#step][:rel], kind one of {list(REF_KINDS)}")
    rest, _, rel = rest.partition(":")
    m = re.fullmatch(r"([^@#:]+)(?:@(\d+))?(?:#(\d+))?", rest)
    if not m:
        raise Invalid(f"'{text}': expected kind:id[@version][#step][:rel]")
    ident, version, step = m.group(1), m.group(2), m.group(3)
    try:
        rid = UUID(ident)
    except ValueError:
        if resolve is None:
            raise Invalid(f"'{ident}' is not an id") from None
        rid = resolve(kind, ident)
    return RefTarget(kind, rid, int(version) if version else None, int(step) if step else None), rel or "about"


@dataclass(frozen=True)
class ArtifactVersion(Record):
    artifact_key: str
    kind: str
    version: int
    title: str
    body_md: str
    data: dict
    status: str
    author: str
    agent_run_id: UUID | None
    created_at: datetime
    posts: list = field(default_factory=list)  # target, url, posted_by, posted_at


@dataclass(frozen=True)
class Artifact(Record):
    id: UUID
    key: str
    project_key: str
    session_key: str | None
    kind: str
    created_at: datetime
    latest: ArtifactVersion
    approved_version: int | None
