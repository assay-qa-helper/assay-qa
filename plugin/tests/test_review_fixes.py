"""Regression tests for the final branch review findings."""
import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from assay import cli, dispatch, hooks, paths
from assay.connectors.youtrack import YouTrackConnector
from assay.errors import Unavailable

POLICY = hooks.load_policy()
SUB = {"agent_id": "a1", "agent_type": "general-purpose"}
PLUGIN = Path(__file__).resolve().parent.parent


def decide(payload, svc=None):
    return hooks.pre_tool_use(payload, POLICY, lambda: svc)


# C1
def test_content_revision_of_confirmed_knowledge_waits_as_proposal(svc, project):
    r = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "Only owners share.", [])
    svc.revise_knowledge(r.item_id, 1, status="confirmed")
    r3 = svc.revise_knowledge(r.item_id, 2, body="agent-rewritten body")
    assert r3.status == "proposed" and r3.pending
    r4 = svc.revise_knowledge(r.item_id, 2, title="Renamed")  # the confirmed rule is still current
    assert r4.status == "proposed" and r4.pending and r4.version == 4


# I1
def test_marker_cannot_claim_main_or_unknown_profile():
    for agent in ("main", "foo"):
        dispatch.write_marker(agent, "ACME-1", None)
        assert hooks.resolve_profile(SUB) == "subagent-unknown"
        assert not decide({"tool_name": "Bash", "tool_input": {"command": "assay gate approve ACME-1 tracker_write"}, **SUB}).allow
        assert not decide({"tool_name": "mcp__playwright__browser_click", "tool_input": {}, **SUB}).allow
    dispatch.clear_marker()


def test_subagent_cannot_write_qa_home_or_read_secrets():
    marker = str(paths.marker_file())
    secrets = str(paths.secrets_file())
    assert not decide({"tool_name": "Write", "tool_input": {"file_path": marker, "content": "{}"}, **SUB}).allow
    assert not decide({"tool_name": "Edit", "tool_input": {"file_path": str(paths.config_file())}, **SUB}).allow
    assert not decide({"tool_name": "Read", "tool_input": {"file_path": secrets}, **SUB}).allow
    assert decide({"tool_name": "Write", "tool_input": {"file_path": "/tmp/notes.md"}, **SUB}).allow
    assert decide({"tool_name": "Write", "tool_input": {"file_path": marker}}).allow  # main session


# I2
@pytest.mark.parametrize("cmd", [
    "assay project set ACME tracker.base_url https://elsewhere --base-version 2",
    "assay config set user.name someone", "assay secret set youtrack",
    "python3 - <<EOF\nprint(1)\nEOF", "python3 -"])
def test_subagent_denied_configuration_and_stdin_python(cmd):
    assert not decide({"tool_name": "Bash", "tool_input": {"command": cmd}, **SUB}).allow


# I3
def test_shim_without_python_blocks_pre_tool_use(tmp_path):
    env = {"ASSAY_HOME": str(tmp_path), "PATH": "/nonexistent"}
    p = subprocess.run(["/bin/sh", str(PLUGIN / "bin" / "assay"), "hook", "pre-tool-use"], env=env,
                       input=json.dumps({"tool_name": "mcp__yt__add_issue_comment", "tool_input": {}}),
                       capture_output=True, text=True)
    assert p.returncode == 2 and "setup" in p.stderr
    p = subprocess.run(["/bin/sh", str(PLUGIN / "bin" / "assay"), "hook", "session-start"], env=env,
                       input="", capture_output=True, text=True)
    assert p.returncode == 0


# I4
@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"Location": "https://sso.example.test/login"}),
    httpx.Response(200, text="<html>Sign in</html>", headers={"Content-Type": "text/html"})])
def test_youtrack_redirect_or_html_is_unavailable(response):
    c = YouTrackConnector("https://yt.example.test", "tok", transport=httpx.MockTransport(lambda r: response))
    with pytest.raises(Unavailable, match="did not return JSON"):
        c.fetch_issue("ACME-12")


def test_cli_unexpected_exception_still_prints_json(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "x", "steps": [{"act": "typo"}]}), encoding="utf-8")
    out = run_cli("test", "draft", "--file", f, ok=False)
    assert out["error"]["code"] in ("invalid", "error")


# I5
def test_main_tracker_write_outside_qa_sessions_is_not_gated(svc, project):
    create = {"tool_name": "mcp__atlassian__createJiraIssue", "tool_input": {"projectKey": "OPS", "summary": "x"}}
    assert decide(create, svc).allow
    other = {"tool_name": "mcp__yt__add_issue_comment", "tool_input": {"issueId": "OPS-7", "text": "hi"}}
    assert decide(other, svc).allow
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    gated = {"tool_name": "mcp__yt__add_issue_comment", "tool_input": {"issueId": "ACME-12", "text": "hi"}}
    assert not decide(gated, svc).allow


def test_main_does_not_borrow_marker_key(svc, project):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    dispatch.write_marker("explorer", "ACME-12", None)
    internal_id = {"tool_name": "mcp__yt__add_issue_comment", "tool_input": {"issueId": "2-456", "text": "hi"}}
    d = decide(internal_id, svc)
    dispatch.clear_marker()
    assert d.allow  # no story key in the input: main does not borrow the subagent marker's key
