"""Readers: a test-management tool's tests in one shape, word for word.

A reader knows one MCP server's read tools and turns their answers into `ToolTest`s. It works against any client with
`call(tool, arguments)` that returns an object with `.json()`: the direct client (assay.tm.reach) or the carried one
(`AnswerFiles`, below), which serves answers an agent fetched and saved. The reader code is the same either way.

Text is never reworded: title, preconditions and each step's action, data and expected result are the tool's own.
Only line endings and trailing spaces are normalised, and only for the fingerprint."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from assay.errors import Invalid


@dataclass(frozen=True)
class Scope:
    """What to read: folders (each with its subfolders), or the whole tool project when `folders` is None."""
    folders: tuple[str, ...] | None = None

    def holds(self, folder: str | None) -> bool:
        if self.folders is None:
            return True
        path = norm_folder(folder)
        return any(path == f or path.startswith(f.rstrip("/") + "/") for f in map(norm_folder, self.folders))


def norm_folder(path: str | None) -> str:
    parts = [p.strip() for p in (path or "").split("/") if p.strip()]
    return "/" + "/".join(parts)


@dataclass(frozen=True)
class ToolRef:
    key: str
    folder: str
    updated_at: str | None = None


@dataclass
class ToolTest:
    key: str
    title: str
    preconditions: str = ""
    steps: list[dict] = field(default_factory=list)  # [{"action", "data", "expected"}]
    status: str | None = None                        # the tool's own status name; None when the tool has none
    folder: str = "/"
    labels: list[str] = field(default_factory=list)
    story_refs: list[str] = field(default_factory=list)
    kind: str = "manual"                             # manual | automated | unknown
    url: str | None = None
    updated_at: str | None = None
    raw: dict = field(default_factory=dict)          # the server's answer for this test, unchanged

    def to_dict(self) -> dict:
        return {"key": self.key, "title": self.title, "preconditions": self.preconditions, "steps": self.steps,
                "status": self.status, "folder": self.folder, "labels": self.labels, "story_refs": self.story_refs,
                "kind": self.kind, "url": self.url, "updated_at": self.updated_at, "raw": self.raw}

    @classmethod
    def from_dict(cls, d: dict) -> "ToolTest":
        return cls(**{k: d.get(k) for k in ("key", "title", "preconditions", "steps", "status", "folder", "labels",
                                            "story_refs", "kind", "url", "updated_at", "raw")})


def _norm_text(text: str | None) -> str:
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


def fingerprint(test: ToolTest) -> str:
    """What the test says: title, preconditions and steps. Status, folder and labels are not part of it, and neither
    are line endings or spaces at the end of a line (tools change those on their own)."""
    body = {"title": _norm_text(test.title), "preconditions": _norm_text(test.preconditions),
            "steps": [[_norm_text(s.get("action")), _norm_text(s.get("data")), _norm_text(s.get("expected"))]
                      for s in test.steps]}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


class Reader:
    """One server's reads. `tool` is the catalog tool it reads (xray-cloud, testrail)."""
    tool = ""

    def read_scope(self, client, project: str, scope: Scope) -> list[ToolTest]:
        raise NotImplementedError

    def list_scope(self, client, project: str, scope: Scope) -> list[ToolRef]:
        raise NotImplementedError


class NeedAnswers(Exception):
    """The carried way: these read calls have no saved answer yet. An agent makes them and saves each answer,
    unchanged, to its file; then the same command is run again."""

    def __init__(self, calls: list[dict]):
        super().__init__(f"{len(calls)} read call(s) to make")
        self.calls = calls


class _Answer:
    def __init__(self, text: str):
        self.text = text

    def json(self):
        try:
            return json.loads(self.text)
        except ValueError:
            raise Invalid("a saved answer is not JSON: save the server's answer unchanged", code="mcp_tool_error") from None


def answer_file(tool: str, arguments: dict) -> str:
    """The file an answer to this call is saved in: the same call always names the same file."""
    digest = hashlib.sha256(json.dumps([tool, arguments], sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return f"{re.sub(r'[^a-z0-9_]+', '_', tool.lower())}-{digest}.json"


class AnswerFiles:
    """A client over a folder of saved answers. A call without a file is collected; `finish()` raises `NeedAnswers`
    with every missing call, so one round of the agent's work covers all of them."""

    def __init__(self, folder: Path, allowed_tools):
        self.folder, self.allowed, self.missing = Path(folder), set(allowed_tools), []

    def call(self, tool: str, arguments: dict | None = None):
        if tool not in self.allowed:
            raise Invalid(f"{tool} is not a read tool of this server", code="tm_write_refused")
        arguments = arguments or {}
        path = self.folder / answer_file(tool, arguments)
        if not path.is_file():
            self.missing.append({"file": path.name, "tool": tool, "arguments": arguments})
            raise _Missing()
        return _Answer(path.read_text(encoding="utf-8"))

    def finish(self) -> None:
        if self.missing:
            raise NeedAnswers(self.missing)


class _Missing(Exception):
    """Raised inside a reader when an answer file is not there yet; readers let it pass through `gather`."""


def gather(client, calls: list[tuple[str, dict]]) -> list:
    """Make several independent read calls. With saved answers, every missing one is noted before giving up, so the
    agent fetches them in one round."""
    out, missed = [], False
    for tool, arguments in calls:
        try:
            out.append(client.call(tool, arguments).json())
        except _Missing:
            missed = True
            out.append(None)
    if missed:
        raise _Missing()
    return out


def read_all(reader: Reader, client, project: str, scope: Scope) -> list[ToolTest]:
    """`reader.read_scope`, for either kind of client: with saved answers, a missing one ends in `NeedAnswers`
    naming every call still to make."""
    try:
        return reader.read_scope(client, project, scope)
    except _Missing:
        client.finish()
        raise


def reader_for(server_id: str) -> Reader | None:
    from assay.tm.readers import allure_testops, testrail, xray_cloud

    return {"uarlouski-testrail-mcp-server": testrail.TestRailReader,
            "xray-cloud-plugin": xray_cloud.XrayCloudReader,
            "lucius-mcp": allure_testops.AllureTestOpsReader}.get(server_id, lambda: None)()
