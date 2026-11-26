"""Connector contracts. Trackers are read from and written to by the local CLI; the service records results."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from assay.models import Record


@dataclass(frozen=True)
class IssueSummary(Record):
    key: str
    title: str


@dataclass(frozen=True)
class Issue(Record):
    key: str
    title: str
    description: str
    status: str | None
    sprint: str | None
    fix_versions: list[str]
    comments: list[dict]
    links: list[dict]
    attachments: list[dict]
    url: str
    raw: dict = field(default_factory=dict, repr=False)

    def snapshot_markdown(self) -> str:
        lines = [f"# {self.key}: {self.title}", ""]
        meta = [f"Status: {self.status or '-'}", f"Sprint: {self.sprint or '-'}",
                f"Fix versions: {', '.join(self.fix_versions) or '-'}", f"URL: {self.url}"]
        lines += meta + ["", "## Description", "", self.description or "(empty)", ""]
        if self.links:
            lines += ["## Links", ""] + [f"- {l['type']}: {l['key']}" for l in self.links] + [""]
        if self.attachments:
            lines += ["## Attachments", ""] + [f"- {a['name']}" for a in self.attachments] + [""]
        if self.comments:
            lines += ["## Comments", ""]
            for c in self.comments:
                lines += [f"### {c['author']} · {c['created']}", "", c["text"] or "", ""]
        return "\n".join(lines).rstrip() + "\n"


class TrackerConnector(Protocol):
    def fetch_issue(self, key: str) -> Issue: ...
    def search(self, query: str, limit: int = 20) -> list[IssueSummary]: ...
    def add_comment(self, key: str, text: str) -> str: ...
    def add_tag(self, key: str, tag: str) -> None: ...
