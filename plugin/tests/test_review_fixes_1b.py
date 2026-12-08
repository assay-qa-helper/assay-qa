"""Fixes from the stage 1b whole-branch review: each test reproduces one finding."""
import json
from pathlib import Path

import httpx
import pytest

from assay import agent_bindings, hooks, route
from assay.errors import Invalid, QAError
from assay.models import Citation, Step

POLICY = hooks.load_policy()
EXPLORER = {"agent_id": "e1", "agent_type": "assay:explorer"}
TECH = {"agent_id": "t1", "agent_type": "assay:tech-analyst"}
BASE = "https://app.local"


def decide(payload):
    return hooks.pre_tool_use(payload, POLICY, lambda: None)


def bash(cmd, who):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **who}


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": BASE, "sandbox": {"url": "https://sb.app.local",
                                                                                            "exploration": "disposable"}},
                                               "roles": {"member": {}}})


# Important 1 — a subagent cannot confirm an area through `area revise`, and edits withdraw confirmation
def test_area_revise_cannot_set_status_and_edit_keeps_confirmation(svc, proj, run_cli):
    # Only the user revises an area now (agents are denied `area revise`), so an edit keeps its confirmation.
    a = svc.propose_area("ACME", "Sharing")
    svc.confirm_area(a.key, 1)
    b = svc.revise_area(a.key, 2, description="changed by the user")
    assert b.status == "confirmed"
    out = run_cli("area", "revise", a.key, "--base-version", 3, "--status", "confirmed", ok=False)
    assert out["ok"] is False


# Important 2 — an item citing a source that an open question is about is blocked from bulk confirm
def test_bulk_confirm_blocks_items_citing_a_questioned_observation(svc, proj):
    area = svc.propose_area("ACME", "Sharing")
    doc = svc.add_source("ACME", "document", "Docs", "Editors can share a notebook.", "docs/sharing.md")
    rule = svc.propose_knowledge("ACME", "domain_rule", "Editors share", "b", [Citation(doc.id, "Editors can share")],
                                 area=area.key)
    svc.revise_knowledge(rule.item_id, 1, status="confirmed")
    obs = svc.add_source("ACME", "observation", "Share", "Editors see no Share button.", BASE)
    new = svc.propose_knowledge("ACME", "role", "Editor", "b", [Citation(obs.id, "Editors see no Share button")],
                                area=area.key)
    svc.open_question("ACME", "Docs say editors can share; the app hides it", source_ids=[obs.id],
                      knowledge_item_ids=[rule.item_id])
    out = svc.confirm_area_review(area.key, 1)
    assert str(new.item_id) not in out["confirmed"]
    assert {s["id"] for s in out["skipped"]} == {str(new.item_id)}


# Important 3 — bulk confirm only confirms what the user was shown
def test_bulk_confirm_skips_items_added_after_the_review(svc, proj):
    area = svc.propose_area("ACME", "Sharing")
    src = svc.add_source("ACME", "observation", "o", "Shared with 1 person. Share dialog.", BASE)
    shown = svc.propose_knowledge("ACME", "page", "Share dialog", "b", [Citation(src.id, "Share dialog")], area=area.key)
    review = svc.review_area(area.key)
    late = svc.propose_knowledge("ACME", "page", "Share list", "b", [Citation(src.id, "Shared with 1 person")],
                                 area=area.key)
    out = svc.confirm_area_review(area.key, 1, reviewed_at=review["reviewed_at"])
    assert out["confirmed"] == [str(shown.item_id)]
    assert {"id": str(late.item_id), "reason": "added or changed after the review"} in out["skipped"]


def test_review_confirm_cli_requires_the_review_time(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("area", "propose", "Sharing", "--project", "ACME")
    r = run_cli("review", "area", "ACME-A1")
    assert run_cli("review", "confirm", "ACME-A1", "--base-version", 1, ok=False)["ok"] is False
    assert run_cli("review", "confirm", "ACME-A1", "--base-version", 1, "--reviewed-at", r["reviewed_at"])["confirmed"] == []


# Important 4 — saved sessions and secrets are unreadable through Grep, Glob, grep, jq, sed...
def test_subagents_cannot_read_sessions_or_secrets_by_other_means(qa_home):
    agent_bindings.write("e1", {"agent_run_id": "r-e1", "agent": "explorer", "item": "ACME-12", "mode": None,
                               "project": "ACME"})  # bound, as after `assay dispatch bind`
    state = qa_home / "state" / "browser" / "ACME" / "staging" / "member.json"
    secrets = qa_home / "secrets.yml"
    for payload in ({"tool_name": "Grep", "tool_input": {"pattern": ".", "path": str(state)}},
                    {"tool_name": "Grep", "tool_input": {"pattern": ".", "path": str(secrets)}},
                    {"tool_name": "Grep", "tool_input": {"pattern": "sid", "path": str(qa_home / "state")}},
                    {"tool_name": "Glob", "tool_input": {"pattern": "**/*.json", "path": str(qa_home / "state" / "browser")}}):
        assert not decide({**payload, **EXPLORER}).allow, payload
    for cmd in (f"grep -r sid {qa_home}/state/browser", f"jq . {state}", f"sed -n 1p {state}",
                f"awk 1 {state}", f"node -e \"require('fs').readFileSync('{state}')\""):
        assert not decide(bash(cmd, EXPLORER)).allow, cmd
    assert decide(bash(f"playwright-cli -s=assay-member state-load {state}", EXPLORER)).allow


# Important 5 — the tech analyst cannot change repositories by other means
def test_tech_analyst_cannot_write_repositories(qa_home):
    agent_bindings.write("t1", {"agent_run_id": "r-t1", "agent": "tech-analyst", "item": "ACME-12", "mode": None,
                               "project": "ACME"})  # bound, as after `assay dispatch bind`
    for payload in ({"tool_name": "Edit", "tool_input": {"file_path": "/Users/x/src/web/app.ts", "old_string": "a",
                                                         "new_string": "b"}},
                    {"tool_name": "Write", "tool_input": {"file_path": "/Users/x/src/web/notes.md", "content": "x"}}):
        assert not decide({**payload, **TECH}).allow
    assert decide({"tool_name": "Write", "tool_input": {"file_path": str(qa_home / "tmp" / "analysis.md"),
                                                        "content": "x"}, **TECH}).allow
    for cmd in ("gh pr checkout 12", "gh pr comment 12 -b hi", "gh pr review 12 --approve", "gh api -X POST repos/a/b/x",
                "git -C repo branch -D main", "git update-ref refs/heads/x HEAD", "git config user.name x"):
        assert not decide(bash(cmd, TECH)).allow, cmd
    for cmd in ("gh pr view 12 --json state", "gh pr list --repo a/b", "gh pr diff 12",
                "git -C repo branch --list", "git -C repo log --oneline -5"):
        assert decide(bash(cmd, TECH)).allow, cmd


# Important 6 — action policy `all` only takes effect on disposable environments
def test_action_policy_all_only_on_disposable(svc, proj):
    area = svc.propose_area("ACME", "Billing")
    svc.set_area_action_policy(area.key, 1, "all")
    staging = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"], [area.key]).id)
    sandbox = svc.approve_exploration(svc.start_exploration("ACME", "sandbox", ["member"], [area.key]).id)
    assert svc.effective_action_policies(staging.id) == {area.key: "submit_safe"}
    assert svc.effective_action_policies(sandbox.id) == {area.key: "all"}
    svc.update_project_settings("ACME", svc.get_project("ACME").settings_version,
                                {**svc.get_project("ACME").settings, "exploration": {"action_policy": "all"}})
    assert svc.exploration_safety("ACME", "sandbox")["action_policy"] == "submit_safe"


# Important 7 — any non-web scheme is off limits
@pytest.mark.parametrize("url", ["ftp://evil.example/x", "file:///etc/passwd", "sms:123", "about:blank",
                                 "intent://scan", "blob:https://app.local/1", "ws://app.local/socket"])
def test_non_web_schemes_are_off_limits(svc, proj, url):
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    [entry] = svc.add_frontier(e.id, url, "x")
    assert entry.status == "off_limits", url
    [named] = svc.add_frontier(e.id, "Settings: Profile tab", "named state")
    assert named.status == "found"


# Important 8 — a story-less test cannot pass an uncited step off as a rule
def test_area_test_rule_steps_need_a_citation(svc, proj):
    area = svc.propose_area("ACME", "Sharing")
    with pytest.raises(Invalid, match="observed"):
        svc.draft_test("ACME", "t", "", [Step("Open", "Shows 1 person")], area_ref=area.key)
    assert svc.draft_test("ACME", "t", "", [Step("Open", "Shows 1 person", "observed")], area_ref=area.key)


# Important 9 — a failed attachment reports the key that was already created
def test_bug_create_reports_key_when_an_attachment_fails(tmp_path):
    from assay.connectors.youtrack import YouTrackConnector

    def handler(request):
        if request.url.path == "/api/admin/projects":
            return httpx.Response(200, json=[{"id": "0-1", "shortName": "ACME"}])
        if request.url.path == "/api/issues":
            return httpx.Response(200, json={"idReadable": "ACME-99"})
        if request.url.path == "/api/commands":
            return httpx.Response(200, json={})
        return httpx.Response(500)
    yt = YouTrackConnector(BASE, "tok", transport=httpx.MockTransport(handler))
    with pytest.raises(Invalid, match="missing.png"):
        yt.create_issue("ACME", "s", "d", attachments=[tmp_path / "missing.png"])
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"x")
    with pytest.raises(QAError, match="ACME-99 was created"):
        yt.create_issue("ACME", "s", "d", attachments=[shot])


# Minor 1 (re-graded) — claims of an interrupted session expire
def test_stale_claims_are_released(svc, proj):
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    svc.add_frontier(e.id, "/a", "a")
    [c] = svc.claim_frontier(e.id)
    with svc.db.connect() as conn:
        conn.execute("update frontier_entries set claimed_at = now() - interval '2 hours' where id = %s", (c.id,))
        conn.execute("update explorations set status = 'finished' where id = %s", (e.id,))
    e2 = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    assert [x.id for x in svc.claim_frontier(e2.id)] == [c.id]


# Minor 9 (re-graded) — a story key or a test verb wins over exploration phrasing
@pytest.mark.parametrize("msg,intent", [
    ("create tests for ACME-3 to cover the login area", "design_tests"),
    ("review tests that cover the sharing feature", "review_tests"),
    ("design tests to automate checkout", "design_from_exploration"),
    ("explore and test the sharing feature", "explore_and_test"),
])
def test_routing_prefers_story_and_test_verbs(msg, intent):
    assert route.route(msg)["intent"] == intent
