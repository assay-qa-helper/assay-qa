"""Phase 4 acceptance (knowledge evolution) on the demo app's own documents, end to end through the CLI."""
from __future__ import annotations

from pathlib import Path

import pytest

from assay.models import Step
from assay.ui import queries
from conftest import start_video

DOCS = Path(__file__).resolve().parents[2] / "examples" / "acme-notes" / "docs"
OWNER = "A notebook has exactly one owner. Only the owner can share a notebook."
READER = "A reader can open the notebook but cannot change it."


@pytest.fixture
def cli(run_cli, svc, tmp_path):
    svc.create_project("ACME", "Acme Notes", {})
    run_cli("project", "use", "ACME")

    class Cli:
        def __call__(self, *argv, ok=True):
            return run_cli(*argv, ok=ok)

        def body(self, text):
            f = tmp_path / f"b{len(list(tmp_path.iterdir()))}.md"
            f.write_text(text, encoding="utf-8")
            return f

        def rule(self, title, text, source, quote, confirm=True):
            rev = run_cli("kb", "propose", "--project", "ACME", "--type", "domain_rule", "--title", title,
                          "--body-file", self.body(text), "--cite", f"{source}::{quote}")["revision"]
            if confirm:
                rev = run_cli("kb", "confirm", rev["item_id"], "--base-version", 1)["revision"]
            return rev

    return Cli()


@pytest.fixture
def sharing_doc(cli):
    return cli("kb", "ingest", DOCS / "sharing.md")["source"]["id"]


def _agent_run(svc, story="ACME-12", name="feature-analyst"):
    sess = svc.open_session("ACME", story, "A", "analysis")
    return svc.start_agent_run("ACME", name, story, None, sess.key, None)


def test_agent_revision_leaves_confirmed_rule_current_with_pending_diff(cli, svc, sharing_doc):
    notes = cli("kb", "ingest", DOCS / "notes.md")["source"]["id"]
    assert notes
    rule = cli.rule("Only owners share", "Only the owner can share a notebook.", sharing_doc, OWNER)
    assert rule["status"] == "confirmed"
    run = _agent_run(svc)
    cli("kb", "revise", rule["item_id"], "--base-version", rule["version"], "--agent-run", run.id,
        "--body-file", cli.body("Only the owner can share a notebook, and an editor cannot re-share it."))
    [current] = cli("kb", "list", "--project", "ACME")["knowledge"]
    assert (current["version"], current["body"]) == (rule["version"], "Only the owner can share a notebook.")
    detail = queries.knowledge_detail(svc, rule["item_id"])
    assert detail["item"]["body"] == "Only the owner can share a notebook."
    [proposal] = detail["proposals"]  # the diff source: the proposal's body against the version it is based on
    assert proposal["body"].endswith("an editor cannot re-share it.")
    assert proposal["based_on_version"] == rule["version"] and not proposal["stale"]
    assert proposal["agent"] == "feature-analyst" and proposal["label"].startswith("Proposed")


def test_accept_and_reject_recorded(cli, svc, sharing_doc):
    rule = cli.rule("Only owners share", "one", sharing_doc, OWNER)
    item = rule["item_id"]
    cli("kb", "revise", item, "--base-version", 2, "--body-file", cli.body("two"))
    cli("kb", "revise", item, "--base-version", 2, "--body-file", cli.body("three"))
    cli("kb", "accept", item, "--version", 3, "--note", "matches the sharing doc")
    cli("kb", "reject", item, "--version", 4, "--reason", "contradicts the doc")
    history = {h["version"]: h for h in cli("kb", "history", item)["revisions"]}
    assert history[3]["decided_by"] == "tester" and history[3]["decided_at"]
    assert history[3]["decision_note"] == "matches the sharing doc"
    assert history[4]["status"] == "disputed" and history[4]["decided_by"] == "tester" and history[4]["decided_at"]
    assert history[4]["decision_note"] == "contradicts the doc"
    assert history[5]["status"] == "confirmed" and history[5]["body"] == "two"
    assert [k["body"] for k in cli("kb", "list", "--project", "ACME")["knowledge"]] == ["two"]


def test_kb_check_finds_seeded_duplicate_and_contradiction(cli, svc, sharing_doc):
    a = cli.rule("Only owners share", OWNER, sharing_doc, OWNER)
    b = cli.rule("Only the owner shares", OWNER, sharing_doc, OWNER)
    reader = cli.rule("Readers cannot edit", READER, sharing_doc, READER)
    t = svc.draft_test("ACME", "Reader cannot change a notebook", "", [
        Step("Open the shared notebook as a reader", "Editing is not offered", basis="rule",
             citation=f"{sharing_doc}::{READER}")], knowledge_revision_ids=[reader["id"]], story_ref="ACME-1")
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "staging")
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "assertion_failed", "the reader could edit a page", reason="edit was offered")
    svc.finish_run(run.id, "the reader could edit", "fail", ["edit offered"])
    cli("session", "init", "ACME-1", "--project", "ACME", "--flow", "A", "--mode", "analysis")

    out = cli("kb", "check", "--project", "ACME", "--session", "ACME-1")
    assert [sorted((d["a"], d["b"])) for d in out["duplicates"]] == [sorted((a["item_id"], b["item_id"]))]
    assert [(c["item"], c["kind"], c["test"], c["run"], c["step"]) for c in out["contradictions"]] == [
        (reader["item_id"], "run", t.key, str(run.id), 1)]
    assert out["planned_ready"] == []
    art, ver = svc.get_artifact(out["artifact"])
    assert art.kind == "kb_check"
    assert len(ver.data["duplicates"]) == 1 and len(ver.data["contradictions"]) == 1


def _snapshot(svc, status):
    svc.add_source("ACME", "issue_snapshot", "ACME-12: Share by link", f"# ACME-12\nStatus: {status}\n",
                   "https://tracker.example/ACME-12", {"key": "ACME-12", "status": status})


def test_planned_rule_for_unshipped_story(cli, svc, sharing_doc):
    rule = cli.rule("Only owners share", "Only the owner can share a notebook.", sharing_doc, OWNER)
    item = rule["item_id"]
    _snapshot(svc, "In Progress")
    run = _agent_run(svc)
    new = "An owner or an editor can share a notebook."
    planned = cli("kb", "revise", item, "--base-version", rule["version"], "--agent-run", run.id,
                  "--planned-for", "ACME-12", "--flag", "share_by_editors", "--body-file", cli.body(new))["revision"]
    cli("kb", "accept", item, "--version", planned["version"], "--planned", "--note", "when ACME-12 ships")

    assert [k["body"] for k in cli("kb", "list", "--project", "ACME")["knowledge"]] == [
        "Only the owner can share a notebook."]
    assert [k["body"] for k in cli("kb", "list", "--project", "ACME", "--for-story", "ACME-12")["knowledge"]] == [new]
    assert cli("kb", "check", "--project", "ACME")["planned_ready"] == []  # the story is still open

    _snapshot(svc, "Done")
    [ready] = cli("kb", "check", "--project", "ACME")["planned_ready"]
    assert (ready["item"], ready["planned_for"], ready["flag"], ready["signal"]) == (
        item, "ACME-12", "share_by_editors", "story_done")
    assert [k["body"] for k in cli("kb", "list", "--project", "ACME")["knowledge"]] == [
        "Only the owner can share a notebook."]  # nothing activates by itself

    cli("kb", "activate", item, "--version", planned["version"])
    assert [k["body"] for k in cli("kb", "list", "--project", "ACME")["knowledge"]] == [new]
    assert cli("kb", "check", "--project", "ACME")["planned_ready"] == []
