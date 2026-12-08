"""Phase 1 acceptance: concurrent agents, per-project sessions, CLI compatibility."""
import re

from assay import hooks

POLICY = hooks.load_policy()
CLICK = {"tool_name": "mcp__plugin_playwright_playwright__browser_click", "tool_input": {}}


def _decide(payload, svc):
    return hooks.pre_tool_use(payload, POLICY, lambda: svc)


def _bind(svc, agent_id, agent_type, run_id):
    who = {"agent_id": agent_id, "agent_type": agent_type, "session_id": "s1"}
    cmd = f'"${{CLAUDE_PLUGIN_ROOT}}/bin/assay" dispatch bind {run_id}'
    d = _decide({"tool_name": "Bash", "tool_input": {"command": cmd}, **who}, svc)
    assert d.allow, d.message
    return who


def _setup(run_cli, *projects):
    for p in projects:
        run_cli("project", "create", p, "--name", p)
    run_cli("project", "use", projects[0])


def _statuses(run_cli):
    """Displayed status by subject kind and ref (session keys are allocated in creation order)."""
    return {(s["subject_kind"], s["subject_ref"]): s["display_status"] for s in run_cli("session", "list")["sessions"]}


def test_pr_check_and_exploration_concurrently(run_cli, svc):
    _setup(run_cli, "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    pr = run_cli("dispatch", "start", "tech-analyst", "PR-7", "--mode", "pr", "--param", "change=7")
    ex = run_cli("dispatch", "start", "explorer", "ACME-12")
    a1 = _bind(svc, "a1", "assay:tech-analyst", pr["agent_run_id"])
    a2 = _bind(svc, "a2", "assay:explorer", ex["agent_run_id"])

    assert not _decide({**CLICK, **a1}, svc).allow
    assert _decide({**CLICK, **a2}, svc).allow

    st = _statuses(run_cli)
    assert st[("pr", "7")] == "Running" and st[("story", "ACME-12")] == "Running", st
    pr_sessions = run_cli("session", "list", "--kind", "pr")["sessions"]
    assert [(s["project_key"], s["subject_ref"]) for s in pr_sessions] == [("ACME", "7")]

    run_cli("dispatch", "done", pr["agent_run_id"])
    run_cli("dispatch", "done", ex["agent_run_id"])
    st = _statuses(run_cli)
    assert st[("pr", "7")] == "Ongoing" and st[("story", "ACME-12")] == "Ongoing", st


def test_two_explorers_same_item(run_cli, svc):
    _setup(run_cli, "ACME")
    run_cli("config", "set", "browser_driver", "cli")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    runs = [run_cli("dispatch", "start", "explorer", "ACME-12") for _ in range(2)]
    names = [re.search(r"- browser session: (assay-[0-9a-f]{8})", r["prompt"]).group(1) for r in runs]
    assert names[0] != names[1]
    for i, r in enumerate(runs):
        who = _bind(svc, f"x{i}", "assay:explorer", r["agent_run_id"])
        assert _decide({**CLICK, **who}, svc).allow


def test_same_story_key_two_projects(run_cli):
    _setup(run_cli, "ACME", "BETA")
    for p in ("ACME", "BETA"):
        run_cli("session", "init", "X-1", "--project", p, "--flow", "A", "--mode", "analysis")
    for p in ("ACME", "BETA"):
        listed = [s for s in run_cli("session", "list", "--project", p)["sessions"] if s["subject_ref"] == "X-1"]
        assert [s["project_key"] for s in listed] == [p]
    for p in ("ACME", "BETA"):
        assert run_cli("session", "show", "X-1", "--project", p)["session"]["project_key"] == p
    err = run_cli("session", "show", "X-1", ok=False)["error"]["message"]
    assert "ACME" in err and "BETA" in err


def test_existing_cli_contract_unchanged(run_cli):
    _setup(run_cli, "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    s = run_cli("session", "set", "ACME-12", "--base-version", "1", "agents.analyst=done")["session"]
    assert s["version"] == 2
    run_cli("gate", "approve", "ACME-12", "analysis")
    assert "analysis" in run_cli("gate", "status", "ACME-12")["gates"]
