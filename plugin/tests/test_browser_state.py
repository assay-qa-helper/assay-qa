import stat

import pytest

from assay import agent_bindings, browser_state, hooks
from assay.errors import Invalid

POLICY = hooks.load_policy()
SUB = {"agent_id": "a1", "agent_type": "assay:explorer"}


def decide(payload):
    return hooks.pre_tool_use(payload, POLICY, lambda: None)


def test_state_file_path_and_permissions(qa_home):
    p = browser_state.state_file("ACME", "staging", "admin")
    assert p == qa_home / "state" / "browser" / "ACME" / "staging" / "admin.json"
    assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert browser_state.status("ACME", "staging", "admin")["exists"] is False
    p.write_text("{}")
    assert browser_state.status("ACME", "staging", "admin")["exists"] is True
    assert browser_state.forget("ACME", "staging", "admin") is True and not p.exists()


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".."])
def test_state_file_rejects_path_tricks(qa_home, bad):
    with pytest.raises(Invalid):
        browser_state.state_file("ACME", bad, "admin")


def test_subagent_cannot_approve_exploration_or_raise_policy():
    for cmd in ("assay explore approve 1234", "assay area policy ACME-A1 --policy all --base-version 1",
                "assay review confirm ACME-A1 --base-version 1", "assay area confirm ACME-A1 --base-version 1",
                "assay frontier exclude abc --reason x", "assay role forget admin --env staging"):
        assert not decide({"tool_name": "Bash", "tool_input": {"command": cmd}, **SUB}).allow, cmd
        assert decide({"tool_name": "Bash", "tool_input": {"command": cmd}}).allow, cmd


def test_subagent_cannot_read_saved_sessions(qa_home):
    agent_bindings.write("a1", {"agent_run_id": "r-a1", "agent": "explorer", "item": "ACME-12", "mode": None,
                               "project": "ACME"})  # bound, as after `assay dispatch bind`
    agent_bindings.write("a3", {"agent_run_id": "r-a3", "agent": "explorer", "item": "ACME-12", "mode": None,
                               "project": "ACME"})  # bound, as after `assay dispatch bind`
    f = qa_home / "state" / "browser" / "ACME" / "staging" / "admin.json"
    assert not decide({"tool_name": "Read", "tool_input": {"file_path": str(f)}, **SUB}).allow
    for cmd in (f"cat {f}", f"cp {f} /tmp/x", f"base64 {f}", "head ~/.assay/state/browser/ACME/staging/admin.json"):
        assert not decide({"tool_name": "Bash", "tool_input": {"command": cmd}, **SUB}).allow, cmd
    assert decide({"tool_name": "Bash", "tool_input": {"command": f"playwright-cli -s=x state-load {f}"},
                   "agent_id": "a3", "agent_type": "assay:explorer"}).allow


def test_role_cli(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "roles.admin.description", "administrator", "--base-version", 1)
    run_cli("project", "set", "ACME", "environments.staging", "https://app.local", "--base-version", 2)
    roles = run_cli("role", "list", "--project", "ACME")["roles"]
    assert roles[0]["name"] == "admin" and roles[0]["sessions"]["staging"]["exists"] is False
    path = run_cli("role", "state-path", "admin", "--env", "staging", "--project", "ACME")["path"]
    assert path.endswith("state/browser/ACME/staging/admin.json")


def test_subagent_cannot_print_cookies_or_storage():
    for cmd in ("playwright-cli -s=x cookie-list", "playwright-cli cookie-get session",
                "playwright-cli localstorage-list", "playwright-cli -s=x sessionstorage-get token",
                "playwright-cli state-save /tmp/steal.json"):
        assert not decide({"tool_name": "Bash", "tool_input": {"command": cmd}, **SUB}).allow, cmd
    assert not decide({"tool_name": "mcp__plugin_playwright_playwright__browser_run_code_unsafe",
                       "tool_input": {}, **SUB}).allow
