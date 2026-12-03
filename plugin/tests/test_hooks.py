import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from assay import dispatch, hooks
from assay.errors import Unavailable

POLICY = hooks.load_policy()
SUB = {"agent_id": "a1", "agent_type": "general-purpose"}


def bash(cmd, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **extra}


def decide(payload, svc=None, unavailable=False):
    def factory():
        if unavailable:
            raise Unavailable("local database could not start")
        return svc
    return hooks.pre_tool_use(payload, POLICY, factory)


def test_subagent_cannot_approve():
    for cmd in ['"${CLAUDE_PLUGIN_ROOT}/bin/assay" gate approve ACME-12 analysis',
                "assay test approve ACME-T1 --version 1", "assay kb confirm abc --base-version 1",
                "python -m assay gate approve ACME-12 x"]:
        d = decide(bash(cmd, **SUB))
        assert not d.allow, cmd
    assert decide(bash("assay gate approve ACME-12 analysis")).allow  # main session may


def test_tracker_write_needs_gate(svc, project):
    call = {"tool_name": "mcp__youtrack__add_issue_comment", "tool_input": {"issueId": "ACME-12", "text": "hi"}}
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    d = decide(call, svc)
    assert not d.allow and "assay gate approve ACME-12 tracker_write" in d.message
    svc.approve_gate("ACME-12", "tracker_write")
    assert decide(call, svc).allow
    assert not decide({**call, **SUB}, svc).allow  # subagents never write to the tracker
    assert not decide(bash("assay story comment ACME-12 --body-file q.md", **SUB), svc).allow


def test_browser_allowed_for_runner_marker_only(svc):
    click = {"tool_name": "mcp__plugin_playwright_playwright__browser_click", "tool_input": {}}
    assert not decide({**click, **SUB}).allow
    assert not decide(bash("playwright-cli click e12", **SUB)).allow
    dispatch.write_marker("test-executor", "ACME-12", None)
    assert decide({**click, **SUB}).allow
    assert decide(bash("playwright-cli click e12", **SUB)).allow
    dispatch.clear_marker()
    reviewer = {"agent_id": "a2", "agent_type": "assay:test-reviewer"}
    assert not decide({**click, **reviewer}).allow
    assert decide({**click, "agent_id": "a3", "agent_type": "assay:explorer"}).allow


def test_main_browser_is_unrestricted():
    assert decide({"tool_name": "mcp__playwright__browser_navigate", "tool_input": {"url": "http://x"}}).allow


def test_backend_unavailable_blocks_gated_only():
    d = decide({"tool_name": "mcp__youtrack__update_issue", "tool_input": {"issueId": "ACME-12"}}, unavailable=True)
    assert not d.allow and "setup" in d.message
    assert decide({"tool_name": "Read", "tool_input": {"file_path": "/tmp/x"}}, unavailable=True).allow
    assert decide({"tool_name": "mcp__playwright__browser_click", "tool_input": {}}, unavailable=True).allow


def test_hook_module_imports_on_py39_syntax():
    root = Path(hooks.__file__).parent
    for name in ("hooks.py", "dispatch.py", "paths.py", "errors.py", "_yaml.py", "__main__.py"):
        ast.parse((root / name).read_text(), feature_version=(3, 9))


def test_hook_cli_exit_codes(tmp_path):
    plugin = Path(hooks.__file__).parent.parent
    env = {"ASSAY_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    allow = subprocess.run([sys.executable, "-m", "assay", "hook", "pre-tool-use"], cwd=plugin, env=env,
                           input=json.dumps({"tool_name": "Read", "tool_input": {}}), capture_output=True, text=True)
    assert allow.returncode == 0, allow.stderr
    deny = subprocess.run([sys.executable, "-m", "assay", "hook", "pre-tool-use"], cwd=plugin, env=env,
                          input=json.dumps(bash("assay gate approve ACME-12 x", **SUB)), capture_output=True, text=True)
    assert deny.returncode == 2 and "[assay gate]" in deny.stderr


def test_user_prompt_hint():
    assert "orchestrator" in hooks.user_prompt_submit({"prompt": "ACME-12"})
    assert hooks.user_prompt_submit({"prompt": "refactor the parser"}) == ""


def test_policy_ships_inside_the_package():
    # A non-editable install copies only the package; the policy must be inside it.
    import assay
    pkg = Path(assay.__file__).resolve().parent
    assert hooks.POLICY_FILE.is_relative_to(pkg) and hooks.POLICY_FILE.is_file()


def test_official_youtrack_mcp_write_tools_are_tracker_writes():
    # Write tools of YouTrack's built-in MCP server (2025.3+), as registered with `claude mcp add ... youtrack`.
    for tool in ("add_issue_comment", "update_issue", "create_issue", "link_issues", "manage_issue_tags",
                 "change_issue_assignee", "add_attachment", "log_work", "update_work_item", "publish_draft_issue"):
        d = decide({"tool_name": f"mcp__youtrack__{tool}", "tool_input": {"issueId": "ACME-12"}, **SUB})
        assert not d.allow, tool
    assert decide({"tool_name": "mcp__youtrack__get_issue", "tool_input": {"issueId": "ACME-12"}, **SUB}).allow


def test_only_the_main_session_creates_bugs():
    assert not decide(bash("assay bug create --file bug.json", **SUB)).allow
    assert decide(bash("assay bug create --file bug.json")).allow


@pytest.mark.parametrize("tool", ["mcp__plugin_atlassian_atlassian__createConfluenceContent",
                                  "mcp__atlassian__updateConfluenceContent"])
def test_confluence_writes_denied_to_subagents_not_main(tool):
    call = {"tool_name": tool, "tool_input": {"title": "Notes"}}
    assert not decide({**call, **SUB}).allow
    assert decide(call).allow


def test_subagent_denied_set_plan_execution_writes():
    for cmd in ["assay set add ACME-S1 ACME-T1", "assay plan create --name X",
                "assay execution start ACME-P1 --env local", "assay execution rerun ACME-E1",
                "assay execution finish ACME-E1", "assay plan link ACME-P1 ACME-12"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd


def test_subagent_denied_set_plan_rename_main_allowed():
    for cmd in ["assay set rename ACME-S1 --name X", "assay plan rename ACME-P1 --name X"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


def test_subagent_may_read_sets_plans_executions():
    for cmd in ["assay set show ACME-S1", "assay plan show ACME-P1", "assay execution show ACME-E1",
                "assay set suggest"]:
        assert decide(bash(cmd, **SUB)).allow, cmd


def test_subagent_run_start_needs_execution_or_trial():
    base = "assay run start ACME-T1 --version 1 --env local"
    assert not decide(bash(base, **SUB)).allow
    assert decide(bash(base + " --execution ACME-E1", **SUB)).allow
    assert decide(bash(base + " --trial", **SUB)).allow


def test_run_start_lookahead_does_not_span_lines():
    cmd = "assay run start ACME-T1 --version 1 --env local\necho --trial"
    assert not decide(bash(cmd, **SUB)).allow


def test_main_session_may_write_sets():
    for cmd in ["assay set add ACME-S1 ACME-T1", "assay execution start ACME-P1 --env local",
                "assay run start ACME-T1 --version 1 --env local"]:
        assert decide(bash(cmd)).allow, cmd


CLICK = {"tool_name": "mcp__plugin_playwright_playwright__browser_click", "tool_input": {}}
EXECUTOR = {"agent_id": "a4", "agent_type": "assay:test-executor"}


def test_registered_executor_with_marker_may_use_browser():
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        assert decide({**CLICK, **EXECUTOR}).allow
    finally:
        dispatch.clear_marker()


def test_registered_executor_without_marker_gets_no_browser():
    assert not decide({**CLICK, **EXECUTOR}).allow
    assert hooks.resolve_profile(EXECUTOR) == "subagent-unknown"


def test_registered_executor_cannot_spawn_agents():
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        assert not decide({**EXECUTOR, "tool_name": "Agent", "tool_input": {}}).allow
    finally:
        dispatch.clear_marker()


def test_fallback_general_purpose_keeps_marker_profile():
    dispatch.write_marker("explorer", "ACME-12", None)
    try:
        assert decide({**CLICK, **SUB}).allow
        assert not decide({**SUB, "tool_name": "Agent", "tool_input": {}}).allow
    finally:
        dispatch.clear_marker()


def test_subagent_denied_test_marks():
    for cmd in ["assay test obsolete ACME-T1", "assay test needs-change ACME-T1 --note x", "assay test restore ACME-T1"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


def test_subagent_denied_ui_command_and_local_curl():
    for cmd in ["assay ui", '"${CLAUDE_PLUGIN_ROOT}/bin/assay" ui --project ACME', "assay ui --stop",
                "curl -s http://127.0.0.1:51234/api/projects", "wget localhost:51234/", "nc 127.0.0.1 51234"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
    assert decide(bash("assay ui")).allow  # the person's own session may open the UI
    for cmd in ["python -m assay.ui.server", "python3 -m assay.ui.server --port 5000", "../.venv/bin/python -m assay.ui.server"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
    assert decide(bash("curl -s https://staging.app.local/health", **SUB)).allow
    assert decide(bash("assay test show ACME-T1", **SUB)).allow


def test_browser_navigation_to_ui_denied_for_all():
    from assay import paths

    f = paths.ui_state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"port": 51234, "pid": 1, "control": "x"}))
    nav = "mcp__plugin_playwright_playwright__browser_navigate"
    dispatch.write_marker("test-executor", "ACME-12", None)  # even the one agent allowed a browser
    try:
        for who in ({}, SUB, {"agent_id": "a3", "agent_type": "assay:explorer"}):
            for url in ("http://127.0.0.1:51234/", "http://localhost:51234/login#k", "localhost:51234",
                        "HTTP://LOCALHOST:51234/#/p/ACME/tests"):
                d = decide({"tool_name": nav, "tool_input": {"url": url}, **who})
                assert not d.allow and "the Assay UI is for the person, not for agents" in d.message, (who, url)
            for cmd in ("playwright-cli open http://127.0.0.1:51234/", "playwright-cli goto localhost:51234/login"):
                d = decide(bash(cmd, **who))
                assert not d.allow and "the Assay UI is for the person, not for agents" in d.message, (who, cmd)
            assert decide({"tool_name": nav, "tool_input": {"url": "http://127.0.0.1:3000/"}, **who}).allow
            assert decide({"tool_name": nav, "tool_input": {"url": "http://localhost:512345/"}, **who}).allow
            assert decide({"tool_name": nav, "tool_input": {"url": "https://staging.app.local:51234/"}, **who}).allow
        assert decide(bash("playwright-cli open http://127.0.0.1:3000/")).allow
    finally:
        dispatch.clear_marker()
    f.unlink()
    assert decide({"tool_name": nav, "tool_input": {"url": "http://127.0.0.1:51234/"}}).allow  # no UI running


def test_subagent_local_app_browsing_allowed_but_not_the_ui():
    from assay import paths

    f = paths.ui_state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"port": 51234, "pid": 1, "control": "x"}))
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        assert decide(bash("playwright-cli open http://localhost:3000/", **SUB)).allow
        d = decide(bash("playwright-cli open http://localhost:51234/", **SUB))
        assert not d.allow and "the Assay UI is for the person, not for agents" in d.message
        d = decide(bash("playwright-cli open http://127.0.0.1:51234/login", **SUB))
        assert not d.allow and "the Assay UI is for the person, not for agents" in d.message
        assert not decide(bash("curl http://127.0.0.1:5000/", **SUB)).allow
    finally:
        dispatch.clear_marker()



def _ui_running(port=51234):
    from assay import paths

    f = paths.ui_state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"port": port, "pid": 1, "control": "x"}))
    return f


REAL_BROWSER_TOOLS = ["mcp__claude-in-chrome__navigate", "mcp__claude-in-chrome__computer",
                      "mcp__claude-in-chrome__javascript_tool", "mcp__claude-in-chrome__tabs_create_mcp",
                      "mcp__computer-use__screenshot", "mcp__remote-devices__computer_click",
                      "mcp__Claude_Browser__navigate", "mcp__remote-devices__Claude_Browser__navigate"]


@pytest.mark.parametrize("tool", REAL_BROWSER_TOOLS)
def test_real_browser_tools_denied_to_subagents(tool):
    assert not decide({"tool_name": tool, "tool_input": {}, **SUB}).allow
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        assert not decide({"tool_name": tool, "tool_input": {}, **SUB}).allow
    finally:
        dispatch.clear_marker()
    assert decide({"tool_name": tool, "tool_input": {"url": "https://staging.app.local/"}}).allow  # main may


def test_any_tool_naming_the_ui_url_is_denied_for_all():
    _ui_running()
    calls = [("mcp__claude-in-chrome__navigate", {"url": "http://127.0.0.1:51234/"}),
             ("mcp__claude-in-chrome__javascript_tool", {"text": "location.href = 'http://localhost:51234/#/'"}),
             ("mcp__Claude_Browser__navigate", {"args": {"target": ["http://localhost:51234/login"]}}),
             ("Bash", {"command": "open http://127.0.0.1:51234/"}),
             ("Bash", {"command": "curl -s http://localhost:51234/api/projects"})]
    for who in ({}, SUB):
        for tool, ti in calls:
            d = decide({"tool_name": tool, "tool_input": ti, **who})
            assert not d.allow and "the Assay UI is for the person, not for agents" in d.message, (who, tool, ti)
    assert decide({"tool_name": "mcp__claude-in-chrome__navigate", "tool_input": {"url": "http://127.0.0.1:3000/"}}).allow


def test_ui_url_spellings_all_denied():
    _ui_running()
    nav = "mcp__plugin_playwright_playwright__browser_navigate"
    for url in ("http://127.1:51234/", "http://127.0.0.1:051234/", "http://2130706433:51234/",
                "http://localhost.:51234/", "http://0x7f000001:51234/", "http://0:51234/", "http://[::1]:51234/",
                "http://app.localhost:51234/", "http://user@127.0.0.1:51234/"):
        d = decide({"tool_name": nav, "tool_input": {"url": url}})
        assert not d.allow, url
    for url in ("http://10.0.0.5:51234/", "https://staging.app.local:51234/", "http://127.0.0.1:5123/"):
        assert decide({"tool_name": nav, "tool_input": {"url": url}}).allow, url


def test_subagent_everyday_commands_mentioning_state_are_allowed():
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        for cmd in ['assay run evidence 7 ~/.assay/tmp/7/step-4.png --label "step 4: empty state"',
                    "cd .. && ls ~/.assay/tmp/run-1", "cat src/locales/ui.json", "git show main:src/locales/ui.json",
                    "playwright-cli -s=x screenshot --filename ~/.assay/tmp/run-1/step-1.png"]:
            assert decide(bash(cmd, **SUB)).allow, cmd
    finally:
        dispatch.clear_marker()


def test_state_load_only_takes_saved_browser_sessions():
    from assay import paths

    state = paths.home() / "state"
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        for cmd in ["playwright-cli -s=x state-load ~/.assay/state/ui.json",
                    f"playwright-cli -s=x state-load {state}/ui.json",
                    f"playwright-cli -s=x state-load {state}/browser/../ui.json",
                    "playwright-cli -s=x state-load ~/.assay/secrets.yml",
                    "playwright-cli -s=x state-load ~/.assay/state/browser/x.json$(cat ~/.assay/state/ui.json)",
                    "playwright-cli -s=x state-load ~/.assay/state/browser/x.json`cat ~/.assay/state/ui.json`",
                    "playwright-cli -s=x state-load $HOME/.assay/state/browser/x.json",
                    "playwright-cli -s=x state-load ~/.assay/state/browser/${X}.json",
                    f"playwright-cli -s=x state-load {state}/browser/a.json;sort<{state}/browser/ACME/s/m.json",
                    f"playwright-cli -s=x state-load {state}/browser/a.json;jq<{state}/browser/ACME/s/m.json",
                    f"playwright-cli -s=x state-load {state}/browser/a.json&&cat {state}/browser/ACME/s/m.json",
                    f"playwright-cli -s=x state-load {state}/browser/a.json|cat",
                    f"playwright-cli -s=x state-load {state}/browser/a.json>{state}/browser/b.json",
                    f"playwright-cli -s=x state-load {state}/browser/a.json<{state}/browser/b.json",
                    f"playwright-cli -s=x state-load {state}/browser/a.json\ncat {state}/browser/b.json",
                    f"playwright-cli -s=x\ncat {state}/browser/b.json\nplaywright-cli state-load {state}/browser/a.json",
                    f"playwright-cli -s=x state-load '{state}/browser/a.json\"",
                    f"playwright-cli -s=x state-load {state}/browser/a.json\n",
                    f"cat<{state}/browser/b.json;playwright-cli -s=x state-load {state}/browser/a.json",
                    f"playwright-cli -s=x state-load '{state}/browser/a b/../../ui.json'"]:
            assert not decide(bash(cmd, **SUB)).allow, cmd
        for cmd in ["playwright-cli -s=x state-load ~/.assay/state/browser/ACME/staging/member.json",
                    f"playwright-cli -s=assay-member state-load {state}/browser/ACME/staging/member.json",
                    f"playwright-cli -s=assay-member state-load '{state}/browser/ACME/staging/member.json'",
                    f'playwright-cli -s=assay-member state-load "{state}/browser/ACME/staging/member.json"  ']:
            assert decide(bash(cmd, **SUB)).allow, cmd
    finally:
        dispatch.clear_marker()


def test_percent_encoded_ui_address_denied():
    _ui_running()
    nav = "mcp__plugin_playwright_playwright__browser_navigate"
    for url in ("http://127.0.0.1%3A51234/", "http://%31%32%37.0.0.1:51234/", "http://localhost%253A51234/"):
        assert not decide({"tool_name": nav, "tool_input": {"url": url}}).allow, url


def test_subagent_may_suggest_but_not_manage_areas():
    for cmd in ['assay area suggest ACME-T1 ACME-A1 --reason "touches it"', 'assay area propose "Billing"',
                'assay area suggest ACME-T1 --new "Billing" --reason x', "assay area suggestions"]:
        assert decide(bash(cmd, **SUB)).allow, cmd
    for cmd in ["assay area retire ACME-A1 --base-version 1", "assay area merge ACME-A1 --into ACME-A2 --base-version 1",
                "assay area accept 1234", "assay area dismiss 1234", "assay area revise ACME-A1 --base-version 1",
                "assay area confirm ACME-A1 --base-version 1", "assay area policy ACME-A1 --policy all --base-version 1"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


def test_subagent_denied_test_area_writes():
    for cmd in ["assay test area-add ACME-T1 ACME-A1", "assay test area-remove ACME-T1 ACME-A1",
                "assay test area-move ACME-T1 --from ACME-A1 --to ACME-A2"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    assert decide(bash("assay test areas ACME-T1", **SUB)).allow
