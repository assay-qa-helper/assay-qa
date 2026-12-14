import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from assay import agent_bindings, dispatch, hooks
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


def test_review_skip_is_main_session_only_and_reviewer_may_record():
    for cmd in ("assay test review-skip ACME-T1", 'assay test review-skip ACME-T1 ACME-T2 --note "skip it"'):
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd  # the main session, on the user's word
    assert decide(bash("assay test reviewed ACME-T1 --agent-run 1234", **SUB)).allow


def test_anomaly_decisions_are_main_session_only():
    for cmd in ("assay anomaly dismiss ACME-N1 --note x", "assay anomaly bug ACME-N1 --bug ACME-B2",
                "assay anomaly reopen ACME-N1"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    for cmd in ("assay anomaly record --file a.json --agent-run 1", "assay anomaly list", "assay anomaly show ACME-N1"):
        assert decide(bash(cmd, **SUB)).allow, cmd


def test_tracker_write_needs_gate(svc, project):
    call = {"tool_name": "mcp__youtrack__add_issue_comment", "tool_input": {"issueId": "ACME-12", "text": "hi"}}
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    d = decide(call, svc)
    assert not d.allow and "assay gate approve ACME-12 tracker_write" in d.message
    svc.approve_gate("ACME-12", "tracker_write")
    assert decide(call, svc).allow
    assert not decide({**call, **SUB}, svc).allow  # subagents never write to the tracker
    assert not decide(bash("assay story comment ACME-12 --body-file q.md", **SUB), svc).allow


def test_tracker_write_gate_reads_only_story_sessions(svc, project):
    """A key whose only session is a pull request review has no story session: in the main session that is
    unrelated tracker work, so the write is not gated (the PR session's missing gate does not count)."""
    call = {"tool_name": "mcp__youtrack__add_issue_comment", "tool_input": {"issueId": "ACME-12", "text": "hi"}}
    svc.open_session("ACME", "ACME-12", "pr", "pr", subject_kind="pr")
    assert decide(call, svc).allow


def _bound(agent_id, agent, item="ACME-12", run_id="r-" + "0" * 34):
    """A binding file, as the hook writes it after `assay dispatch bind` (no database needed)."""
    agent_bindings.write(agent_id, {"agent_run_id": run_id, "agent": agent, "item": item, "mode": None,
                                    "project": "ACME"})


def test_browser_allowed_for_bound_runner_only():
    click = {"tool_name": "mcp__plugin_playwright_playwright__browser_click", "tool_input": {}}
    assert not decide({**click, **SUB}).allow
    assert not decide(bash("playwright-cli click e12", **SUB)).allow
    _bound("a1", "test-executor")
    assert decide({**click, **SUB}).allow
    assert decide(bash("playwright-cli click e12", **SUB)).allow
    _bound("a2", "test-reviewer")
    assert not decide({**click, "agent_id": "a2", "agent_type": "assay:test-reviewer"}).allow
    _bound("a3", "explorer")
    assert decide({**click, "agent_id": "a3", "agent_type": "assay:explorer"}).allow
    assert not decide({**click, "agent_id": "a9", "agent_type": "assay:explorer"}).allow  # not bound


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


def test_subagent_cannot_approve_or_post_artifacts_or_link_bugs():
    for cmd in ("assay artifact approve ACME-D1 --version 1",
                "assay artifact posted ACME-D1 --version 1 --file f.md --target o/r#1",
                "assay artifact import-drafts --dry-run",
                "assay run bugs r-1 add X-1"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    assert decide(bash("assay artifact save --session ACME-W1 --kind note --title T --file f.md", **SUB)).allow


def test_subagent_cannot_post_a_pr_check(monkeypatch):
    monkeypatch.delenv("ASSAY_CI", raising=False)
    for cmd in ("assay pr post --repo o/r --pr 1 --artifact ACME-D1", "assay ci publish --repo o/r --pr 1",
                "assay ci outdated --repo o/r --pr 1", "assay ci react --repo o/r --comment-id 9 --kind inline",
                "assay ci cleanup"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
    assert decide(bash("assay pr post --repo o/r --pr 1 --artifact ACME-D1")).allow  # the main session may
    assert decide(bash("assay pr discussion --repo o/r --pr 1 --out d.md", **SUB)).allow


def test_ci_main_session_cannot_approve_or_post(monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in ("assay pr post --repo o/r --pr 1 --artifact ACME-D1", "assay ci publish --repo o/r --pr 1",
                "gh pr comment 1 --repo o/r --body-file f.md", "assay artifact posted ACME-D1 --version 1",
                "assay gate approve ACME-12 analysis", "assay ci react --repo o/r --comment-id 9 --kind conversation",
                "assay ci outdated --repo o/r --pr 1"):
        d = decide(bash(cmd))
        assert not d.allow and "profile=main" in d.message, cmd
    assert decide(bash("gh pr view 1 --repo o/r --json title")).allow
    assert decide(bash("assay artifact save --session ACME-W1 --kind pr_check --title T --file f.md")).allow
    assert not decide(bash("gh pr comment 1 -b hi", **SUB)).allow


def test_ci_claude_cannot_rerun_the_discussion_collector(monkeypatch):
    # the action's own step collects the discussion; Claude must not re-run it with other trust settings
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in ("assay pr discussion --repo o/r --pr 1 --out d.md --authors all",
                "assay pr discussion --repo o/r --pr 1 --out d.md --on-reply accept"):
        assert not decide(bash(cmd)).allow, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd
    monkeypatch.delenv("ASSAY_CI")
    assert decide(bash("assay pr discussion --repo o/r --pr 1 --out d.md")).allow


def test_subagent_import_dry_run_flag_cannot_be_faked_by_redirect_or_heredoc():
    assert decide(bash("assay import x.assay --map A=B --dry-run", **SUB)).allow
    for cmd in ("assay import x.assay --map A=B > --dry-run", "assay import x.assay --map A=B << --dry-run",
                "assay import x.assay --map A=B < --dry-run", "assay import x.assay --map A=B >--dry-run"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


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


def test_bound_executor_may_use_browser():
    _bound("a4", "test-executor")
    assert decide({**CLICK, **EXECUTOR}).allow


def test_registered_executor_without_binding_is_unbound():
    assert not decide({**CLICK, **EXECUTOR}).allow
    assert hooks.resolve_profile(EXECUTOR) == "unbound"
    dispatch.write_marker("test-executor", "ACME-12", None)  # an old marker never grants an assay:* agent
    try:
        assert hooks.resolve_profile(EXECUTOR) == "unbound"
    finally:
        dispatch.clear_marker()


def test_registered_executor_cannot_spawn_agents():
    _bound("a4", "test-executor")
    assert hooks.resolve_profile(EXECUTOR) == "test-executor"
    d = decide({**EXECUTOR, "tool_name": "Agent", "tool_input": {}})
    assert not d.allow and "not available to the test-executor agent" in d.message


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
    _bound("a1", "test-executor")  # even the agents allowed a browser
    _bound("a3", "explorer")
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
        agent_bindings.remove_for_run("r-" + "0" * 34)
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


# ---------------------------------------------------------------- agent runs: bind, then rules and item come from it

BIND_MSG = "assay dispatch bind <agent run id>"


def _run(svc, agent="test-executor", item="ACME-12", browser=None):
    return svc.start_agent_run("ACME", agent, item, None, None, browser)


def _bind_cmd(run_id, who):
    return bash(f'"${{CLAUDE_PLUGIN_ROOT}}/bin/assay" dispatch bind {run_id}', **who)


def test_unbound_assay_agent_blocked_until_bind():
    who = {"agent_id": "a1", "agent_type": "assay:explorer"}
    assert hooks.resolve_profile(who) == "unbound"
    d = decide({**CLICK, **who})
    assert not d.allow and BIND_MSG in d.message
    for tool, ti in (("Read", {"file_path": "/etc/hosts"}), ("Bash", {"command": "ls"})):
        d = decide({"tool_name": tool, "tool_input": ti, **who})
        assert not d.allow and BIND_MSG in d.message, tool


def test_bind_command_binds_and_allows(svc, project):
    run = _run(svc)
    who = {"agent_id": "a1", "agent_type": "assay:test-executor", "session_id": "claude-s1"}
    d = decide(_bind_cmd(run.id, who), svc)
    assert d.allow, d.message
    row = svc.get_agent_run(run.id)
    assert row.claude_agent_id == "a1" and row.claude_session_id == "claude-s1"
    assert agent_bindings.read("a1")["agent_run_id"] == str(run.id)
    assert hooks.resolve_profile(who) == "test-executor"
    assert decide({**CLICK, **who}, svc).allow
    assert decide(_bind_cmd(run.id, who), svc).allow  # binding again is harmless


def test_two_executors_use_own_items(svc, project):
    import copy

    policy = copy.deepcopy(POLICY)
    policy["profiles"]["test-executor"]["require"] = [
        {"tools": ["mcp__*__gated_write"], "predicate": "gate_present", "gate": "tracker_write",
         "message": "{key} needs tracker_write"}]
    for key in ("ACME-12", "ACME-13"):
        svc.open_session("ACME", key, "A", "analysis")
    r12, r13 = _run(svc, item="ACME-12"), _run(svc, item="ACME-13")
    a1 = {"agent_id": "a1", "agent_type": "assay:test-executor", "session_id": "s"}
    a2 = {"agent_id": "a2", "agent_type": "assay:test-executor", "session_id": "s"}
    assert decide(_bind_cmd(r12.id, a1), svc).allow
    assert decide(_bind_cmd(r13.id, a2), svc).allow
    call = {"tool_name": "mcp__x__gated_write", "tool_input": {"text": "no key in here"}}

    def check(who):
        return hooks.pre_tool_use({**call, **who}, policy, lambda: svc)

    d1, d2 = check(a1), check(a2)
    assert not d1.allow and "ACME-12 needs tracker_write" in d1.message
    assert not d2.allow and "ACME-13 needs tracker_write" in d2.message
    svc.approve_gate("ACME-13", "tracker_write")
    assert not check(a1).allow
    assert check(a2).allow


def test_general_purpose_fallback_binds(svc, project):
    run = _run(svc, agent="explorer")
    who = {"agent_id": "g1", "agent_type": "general-purpose", "session_id": "s"}
    assert hooks.resolve_profile(who) == "subagent-unknown"
    assert not decide({**CLICK, **who}, svc).allow
    assert decide(_bind_cmd(run.id, who), svc).allow
    assert hooks.resolve_profile(who) == "explorer"
    assert decide({**CLICK, **who}, svc).allow


def test_bind_wrong_agent_type_denied(svc, project):
    run = _run(svc, agent="tech-analyst")
    for i, agent_type in enumerate(("assay:explorer", "explorer", "assay:test-executor", "Explore")):
        who = {"agent_id": f"x{i}", "agent_type": agent_type, "session_id": "s"}
        d = decide(_bind_cmd(run.id, who), svc)
        assert not d.allow, agent_type
        assert agent_bindings.read(f"x{i}") is None
    assert "this agent run belongs to tech-analyst" in decide(
        _bind_cmd(run.id, {"agent_id": "x0", "agent_type": "assay:explorer"}), svc).message
    assert svc.get_agent_run(run.id).claude_agent_id is None
    assert decide(_bind_cmd(run.id, {"agent_id": "t1", "agent_type": "assay:tech-analyst"}), svc).allow


def test_bind_conflicts_and_finished_runs_denied(svc, project):
    run = _run(svc)
    assert decide(_bind_cmd(run.id, {"agent_id": "a1", "agent_type": "assay:test-executor"}), svc).allow
    d = decide(_bind_cmd(run.id, {"agent_id": "a2", "agent_type": "assay:test-executor"}), svc)
    assert not d.allow and "already bound" in d.message
    assert agent_bindings.read("a2") is None
    done = _run(svc)
    svc.finish_agent_run(done.id, "done")
    d = decide(_bind_cmd(done.id, {"agent_id": "a3", "agent_type": "assay:test-executor"}), svc)
    assert not d.allow and "not running" in d.message
    d = decide(_bind_cmd("0" * 8 + "-0000-0000-0000-" + "0" * 12, {"agent_id": "a4", "agent_type": "assay:explorer"}),
               svc)
    assert not d.allow


def test_bind_then_rest_of_command_still_checked(svc, project):
    run = _run(svc, agent="test-reviewer")
    who = {"agent_id": "r1", "agent_type": "assay:test-reviewer"}
    d = decide(bash(f"assay dispatch bind {run.id} && playwright-cli open https://x.test/", **who), svc)
    assert not d.allow and "profile=test-reviewer" in d.message


def test_unrelated_subagent_not_blocked():
    who = {"agent_id": "e1", "agent_type": "Explore"}
    assert hooks.resolve_profile(who) == "subagent-unknown"
    assert decide({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}, **who}).allow
    assert decide(bash("ls -la", **who)).allow
    d = decide({**CLICK, **who})
    assert not d.allow and "subagent-unknown" in d.message and BIND_MSG not in d.message


def test_legacy_marker_still_honoured_once():
    who = {"agent_id": "g1", "agent_type": "general-purpose"}
    dispatch.write_marker("test-executor", "ACME-12", None)
    try:
        assert hooks.resolve_profile(who) == "test-executor"
        assert decide({**CLICK, **who}).allow
        _bound("g1", "explorer")  # a binding wins over the marker
        assert hooks.resolve_profile(who) == "explorer"
    finally:
        dispatch.clear_marker()


def test_bind_db_down_fails_closed():
    who = {"agent_id": "a1", "agent_type": "assay:test-executor"}
    d = decide(_bind_cmd("12345678-1234-1234-1234-123456789abc", who), unavailable=True)
    assert not d.allow and "Assay's database is unavailable" in d.message
    assert agent_bindings.read("a1") is None
    d = decide({**CLICK, **who}, unavailable=True)
    assert not d.allow and BIND_MSG in d.message
    assert hooks.resolve_profile(who) == "unbound"


def test_subagent_still_cannot_dispatch_start():
    for who in (SUB, {"agent_id": "a1", "agent_type": "Explore"}):
        for cmd in ("assay dispatch start test-executor ACME-12", '"${CLAUDE_PLUGIN_ROOT}/bin/assay" dispatch done x',
                    "assay dispatch abort 1234", "assay session init ACME-12", "assay session close ACME-W1"):
            d = decide(bash(cmd, **who))
            assert not d.allow and "reserved for the main session" in d.message, (who, cmd)
    _bound("a5", "test-executor")
    d = decide(bash("assay dispatch start explorer ACME-12", agent_id="a5", agent_type="assay:test-executor"))
    assert not d.allow and "reserved for the main session" in d.message


def test_subagents_cannot_touch_binding_files():
    from assay import paths

    _bound("a1", "test-executor")
    f = next(paths.agent_bindings_dir().glob("*.json"))
    who = {"agent_id": "a1", "agent_type": "assay:test-executor"}
    for tool, ti in (("Read", {"file_path": str(f)}), ("Write", {"file_path": str(f), "content": "{}"}),
                     ("Grep", {"path": str(paths.agent_bindings_dir())})):
        assert not decide({"tool_name": tool, "tool_input": ti, **who}).allow, tool
    for cmd in (f"echo '{{}}' > {f}", "cat ~/.assay/state/agents/x.json", "ls $ASSAY_HOME/state/agents"):
        assert not decide(bash(cmd, **who)).allow, cmd


def test_session_start_imports_legacy_marker(svc, project, monkeypatch):
    import os
    import time

    from assay import config, paths

    config.set_value("active_project", "ACME")
    dispatch.write_marker("test-executor", "ACME-12", "regression")
    hooks.import_legacy_marker(lambda: svc)
    runs = svc.list_agent_runs("ACME")
    assert len(runs) == 1 and runs[0].agent == "test-executor" and runs[0].item == "ACME-12"
    assert runs[0].session_key is None and runs[0].status == "running"
    assert paths.marker_file().is_file()
    hooks.import_legacy_marker(lambda: svc)  # once only
    assert len(svc.list_agent_runs("ACME")) == 1
    svc.finish_agent_run(runs[0].id, "done")
    hooks.import_legacy_marker(lambda: svc)  # its run is done: the marker goes
    assert not paths.marker_file().exists()

    dispatch.write_marker("explorer", "ACME-13", None)
    old = time.time() - (dispatch.MAX_AGE_HOURS + 1) * 3600
    os.utime(paths.marker_file(), (old, old))
    hooks.import_legacy_marker(lambda: svc)
    assert not paths.marker_file().exists()
    assert len(svc.list_agent_runs("ACME", None)) == 1


def test_legacy_marker_import_never_raises():
    from assay import config, paths

    config.set_value("active_project", "ACME")
    dispatch.write_marker("test-executor", "ACME-12", None)

    def down():
        raise Unavailable("local database could not start")

    hooks.import_legacy_marker(down)
    assert paths.marker_file().is_file()  # kept: it still serves the running agent
    paths.marker_file().write_text("{not json")
    hooks.import_legacy_marker(down)


def test_finishing_the_imported_run_clears_the_marker():
    dispatch.write_marker("test-executor", "ACME-12", None)
    from assay import paths

    data = json.loads(paths.marker_file().read_text())
    paths.marker_file().write_text(json.dumps({**data, "agent_run_id": "run-1"}))
    assert dispatch.clear_marker_for_run("run-2") is False and paths.marker_file().is_file()
    assert dispatch.clear_marker_for_run("run-1") is True and not paths.marker_file().exists()


def test_dispatch_done_on_imported_run_clears_the_marker(svc, project, run_cli):
    from assay import config, paths

    config.set_value("active_project", "ACME")
    dispatch.write_marker("test-executor", "ACME-12", None)
    hooks.import_legacy_marker(lambda: svc)
    assert paths.marker_file().is_file()
    assert run_cli("dispatch", "done", "test-executor", "ACME-12")["agent_run"]["status"] == "done"
    assert not paths.marker_file().exists()


def test_subagent_denied_secret_forget_credential_add_evidence_attach():
    for cmd in ["assay secret forget acme.password", "assay secret set acme.password",
                "assay credential add acme --type login", "assay credential remove acme",
                "assay evidence attach run1 ~/.assay/tmp/run1/step-01.png"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


FILL = "assay secret fill acme --field password --target e5 --session assay-1a2b3c4d"
ENV = "assay secret env acme-api -- curl -s https://example.test/health"


def test_secret_fill_only_for_browser_profiles_and_env_main_only():
    for cmd in ["assay secret status acme", "assay credential list", "assay evidence sweep"]:
        assert decide(bash(cmd, **SUB)).allow, cmd
    assert decide(bash(FILL)).allow and decide(bash(ENV)).allow  # the main session may use both
    for i, (agent, atype, fill_ok) in enumerate([
            ("test-executor", "assay:test-executor", True), ("explorer", "assay:explorer", True),
            ("tech-analyst", "assay:tech-analyst", False), ("test-reviewer", "assay:test-reviewer", False),
            ("analyst", "assay:feature-analyst", False), ("designer", "assay:test-designer", False)]):
        who = {"agent_id": f"s{i}", "agent_type": atype}
        _bound(who["agent_id"], agent)
        assert decide(bash(FILL, **who)).allow is fill_ok, agent
        assert not decide(bash(ENV, **who)).allow, agent
        assert not decide(bash('assay secret env acme -- sh -c "echo hi"', **who)).allow, agent
    assert not decide(bash(FILL, **SUB)).allow and not decide(bash(ENV, **SUB)).allow  # unbound / unknown agents


def test_run_void_is_main_session_only():
    cmd = 'assay run void 1f2e --reason "wrong data" --replaced-by 3a4b'
    assert not decide(bash(cmd, **SUB)).allow
    assert decide(bash(cmd)).allow


def test_origin_set_by_user_main_session_only():
    cmd = 'assay test origin ACME-T4 --session ACME-W3'
    assert not decide(bash(cmd, **SUB)).allow
    assert decide(bash(cmd)).allow


def test_subagent_may_revise_knowledge():
    assert decide(bash("assay kb revise X --base-version 2 --body-file f", **SUB)).allow


def test_subagent_cannot_decide_knowledge():
    for cmd in ["assay kb accept X --version 3", "assay kb reject X --version 3 --reason r",
                "assay kb confirm X --base-version 2", "assay kb dispute X --base-version 2",
                "assay kb activate X --version 3"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


def test_subagent_may_log_phase():
    for cmd in ["assay session phase ACME-12 exploration --step 'survey' --agent-run r1",
                "assay session phase ACME-12 exploration --done"]:
        assert decide(bash(cmd, **SUB)).allow, cmd
    assert not decide(bash("assay session close ACME-12", **SUB)).allow


# --- the phase rail -----------------------------------------------------------------------------------------------
RAIL = [("assay test draft ACME-12 --file t.json", "test_design"), ("assay test revise ACME-T1 --base-version 1", "test_design"),
        ("assay kb propose --file k.json", "knowledge"), ("assay kb revise abc --base-version 1", "knowledge"),
        ("assay run start ACME-T1 --version 1", "execution"), ("assay bug draft ACME-12", "triage"),
        ('"${CLAUDE_PLUGIN_ROOT}/bin/assay" bug create ACME-12 --file b.md', "triage"),
        ("assay source add --kind code --path /x", "tech_analysis"),
        ("assay artifact save --session ACME-12 --kind analysis --file a.md", "analysis"),
        ("assay artifact save --session ACME-12 --kind grooming --file a.md", "grooming"),
        ("assay artifact save --session ACME-12 --kind review --file a.md", "test_review"),
        ("assay artifact save --session ACME-12 --kind exploration_report --file a.md", "exploration")]


@pytest.mark.parametrize("cmd,phase", RAIL)
def test_implicit_phase_mapping(cmd, phase):
    assert hooks.implicit_phase(cmd) == phase


def test_implicit_phase_unmapped():
    for cmd in ["assay kb list", "assay artifact save --kind note --file a.md","assay test list"]:
        assert hooks.implicit_phase(cmd) is None, cmd


def test_implicit_phase_commands_exist():
    out = subprocess.run([sys.executable, "-m", "assay", "--help-json"], capture_output=True, text=True,
                         cwd=Path(hooks.__file__).resolve().parents[1]).stdout
    commands = json.loads(out)["commands"]
    for cmd, _ in RAIL:
        words = cmd.split("assay", 1)[1].lstrip("\"'").split()
        assert " ".join(words[:2]) in commands, cmd


def _phases(db):
    with db.connect() as conn:
        return conn.execute("select phase, agent_run_id from session_events where kind = 'phase'").fetchall()


def test_phase_rail_logs_once(svc, project, db):
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    for _ in range(2):
        assert decide(bash("assay test draft ACME-12 --file t.json"), svc).allow
    rows = _phases(db)
    assert [r["phase"] for r in rows] == ["test_design"]


def test_phase_rail_fails_open(svc, project, db):
    assert decide(bash("assay test draft ACME-12 --file t.json"), unavailable=True).allow
    assert decide(bash("assay test draft ACME-12 --file t.json"), svc).allow  # no session for the key
    assert decide(bash("assay test draft --file t.json"), svc).allow  # no key at all
    assert _phases(db) == []


def test_phase_rail_subagent_uses_binding(svc, project, db):
    sess = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", "story", sess.key, None)
    _bound("a7", "explorer", run_id=str(run.id))
    d = decide(bash("assay kb propose --file k.json", agent_id="a7", agent_type="assay:explorer"), svc)
    assert d.allow
    (row,) = _phases(db)
    assert row["phase"] == "knowledge" and str(row["agent_run_id"]) == str(run.id)


def test_implicit_phase_command_position_only():
    for cmd in ['echo "assay test draft"', 'git commit -m "assay run start x"', "echo assay kb propose"]:
        assert hooks.implicit_phase(cmd) is None, cmd
    for cmd in ['"${CLAUDE_PLUGIN_ROOT}/bin/assay" test draft ACME-12 --file t.json', "cd x && assay run start T --version 1",
                "./bin/assay kb propose --file k.json", "ls; assay bug draft ACME-12", "(assay test revise T --base-version 1)"]:
        assert hooks.implicit_phase(cmd), cmd


def test_phase_rail_bound_agent_logs_on_its_own_item(svc, project, db):
    own = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.open_session("ACME", "ACME-99", "B", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", "story", own.key, None)
    _bound("a8", "explorer", run_id=str(run.id))
    cmd = "assay kb propose --file k.json  # mentions ACME-99"
    assert decide(bash(cmd, agent_id="a8", agent_type="assay:explorer"), svc).allow
    with db.connect() as conn:
        (row,) = conn.execute("select s.subject_ref as key from session_events e join sessions s on s.id = e.session_id "
                              "where e.kind = 'phase'").fetchall()
    assert row["key"] == "ACME-12"


def test_phase_rail_reuses_gate_backend(svc, project, db):
    import copy

    svc.open_session("ACME", "ACME-12", "A", "analysis")
    policy = copy.deepcopy(POLICY)  # a gated Bash command that also maps to a phase: gate every main Bash call
    policy["profiles"]["main"]["require"][0]["tools"] = ["Bash"]
    svc.approve_gate("ACME-12", "tracker_write")
    gate_calls, rail_calls = [], []

    def gate():
        gate_calls.append(1)
        return svc

    def rail():
        rail_calls.append(1)
        return svc
    assert hooks.pre_tool_use(bash("assay test draft ACME-12 --file t.json"), policy, gate, rail).allow
    assert gate_calls == [1] and rail_calls == []  # the rail used the gate's backend: no second factory call
    assert [r["phase"] for r in _phases(db)] == ["test_design"]


def test_rail_database_has_a_time_budget(db):
    from assay.storage.db import Database

    budgeted = Database(db.uri, None, budget_ms=1500)
    with budgeted.connect() as conn:
        assert conn.execute("show statement_timeout").fetchone()["statement_timeout"] == "1500ms"
        assert conn.execute("show lock_timeout").fetchone()["lock_timeout"] == "1500ms"
    with db.connect() as conn:  # the default for every other caller is untouched
        assert conn.execute("show statement_timeout").fetchone()["statement_timeout"] == "0"


def test_rail_connect_timeout_passed(monkeypatch):
    import psycopg
    from assay.errors import Unavailable
    from assay.storage.db import Database

    seen = {}

    def fake(uri, **kw):
        seen.update(kw)
        raise psycopg.OperationalError("down")
    monkeypatch.setattr(psycopg, "connect", fake)
    with pytest.raises(Unavailable):
        with Database("postgresql://x@10.255.255.1/d", None, budget_ms=2000).connect():
            pass
    assert seen["connect_timeout"] == 2
    seen.clear()
    with pytest.raises(Unavailable):
        with Database("postgresql://x@10.255.255.1/d").connect():
            pass
    assert "connect_timeout" not in seen


def test_budgeted_open_never_migrates(monkeypatch):
    from assay.storage import migrate
    from assay.storage.db import Database

    monkeypatch.setattr(migrate, "apply", lambda db, upto=None: pytest.fail("a budgeted open must not migrate"))
    db = Database.open({"database_url": "postgresql://x@127.0.0.1:1/d"}, budget_ms=2000)
    assert db.budget_ms == 2000


def test_budgeted_open_neither_starts_the_server_nor_waits_on_its_lock(tmp_path, monkeypatch):
    import fcntl
    import time

    import pgserver
    from assay import paths
    from assay.errors import Unavailable
    from assay.storage.db import Database

    pg = tmp_path / "pg"
    monkeypatch.setattr(paths, "pg_dir", lambda: pg)
    monkeypatch.setattr(pgserver, "get_server", lambda *a, **k: pytest.fail("a budgeted open must not start the server"))
    with open(tmp_path / "pg.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        t = time.monotonic()
        with pytest.raises(Unavailable):
            Database.open({}, budget_ms=2000)
        assert time.monotonic() - t < 1


def test_budgeted_open_attaches_to_a_running_local_server(db, pg_data, monkeypatch):
    from assay import paths
    from assay.storage.db import Database

    monkeypatch.setattr(paths, "pg_dir", lambda: pg_data)
    rail = Database.open({}, budget_ms=2000)
    with rail.connect() as conn:
        assert conn.execute("select 1 as one").fetchone()["one"] == 1
        assert conn.execute("show statement_timeout").fetchone()["statement_timeout"] == "2s"


def test_phase_rail_end_to_end_with_the_real_rail_backend(svc, project, db, pg_data, monkeypatch):
    from assay import paths

    monkeypatch.setattr(paths, "pg_dir", lambda: pg_data)
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    for _ in range(2):
        d = hooks.pre_tool_use(bash("assay test draft ACME-12 --file t.json"), POLICY, lambda: svc, hooks._rail_backend)
        assert d.allow
    assert [r["phase"] for r in _phases(db)] == ["test_design"]


EXEC = {"agent_id": "ae1", "agent_type": "assay:test-executor"}


def test_only_the_bound_executor_may_record_observed_flag():
    _bound("ae1", "test-executor")
    ok = "assay flag set new-sharing on --env staging --observed-run 3f2a --agent-run r1 --note seen"
    assert decide(bash(ok, **EXEC)).allow
    for cmd in ["assay flag set new-sharing on --env staging", "assay flag set x off --env prod && echo --observed-run"]:
        assert not decide(bash(cmd, **EXEC)).allow, cmd  # declared states stay with the user
    assert decide(bash("assay flag set new-sharing on --env staging")).allow  # main may declare
    assert decide(bash("assay flag list", **EXEC)).allow


@pytest.mark.parametrize("agent", ["tech-analyst", "test-reviewer", "explorer", "analyst", "designer"])
def test_other_agents_cannot_set_flags(agent):
    aid = "af-" + agent
    _bound(aid, agent)
    for cmd in ["assay flag set x on --env prod --observed-run 3f2a9c", '"${CLAUDE_PLUGIN_ROOT}/bin/assay" flag set x on --env prod']:
        assert not decide(bash(cmd, agent_id=aid, agent_type="assay:" + agent)).allow, (agent, cmd)
    assert decide(bash("assay flag list", agent_id=aid, agent_type="assay:" + agent)).allow


def test_unknown_subagent_cannot_set_flags():
    assert not decide(bash("assay flag set x on --observed-run 3f2a9c", **SUB)).allow
    assert decide(bash("assay flag list", **SUB)).allow


def test_executor_observed_run_needs_a_value():
    _bound("ae1", "test-executor")
    for cmd in ['assay flag set x on --env prod --note "--observed-run"', "assay flag set x on --env prod --observed-run"]:
        assert not decide(bash(cmd, **EXEC)).allow, cmd
    assert decide(bash("assay flag set x on --observed-run=3f2a9c", **EXEC)).allow


def test_bound_agent_must_pass_agent_run_to_log_a_phase():
    _bound("ap1", "explorer", run_id="r-phase-1")
    ex = {"agent_id": "ap1", "agent_type": "assay:explorer"}
    d = decide(bash("assay session phase ACME-12 exploration --step survey", **ex))
    assert not d.allow and "--agent-run r-phase-1" in d.message
    assert decide(bash("assay session phase ACME-12 exploration --agent-run r-phase-1", **ex)).allow
    assert decide(bash("assay session phase ACME-12 exploration")).allow  # the main session logs as itself
    assert decide(bash("assay session phase ACME-12 exploration", **SUB)).allow  # an unbound user subagent is not bound


def test_subagent_may_add_and_sync_evidence():
    assert decide(bash("assay evidence add s.png --label x", **SUB)).allow
    assert decide(bash("assay evidence sync", **SUB)).allow
    assert not decide(bash("assay evidence attach RUN s.png", **SUB)).allow


def test_subagent_denied_db_use_backup_restore():
    for cmd in ["assay db use remote --url x", "assay backup --all --out f.assay", "assay restore f.assay"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    assert decide(bash("assay db status", **SUB)).allow


def test_status_line_shows_mode(svc, project, monkeypatch):
    from assay import config

    monkeypatch.setattr(hooks, "_default_backend", lambda: svc)
    assert hooks._status_line().endswith("database ok (local)")
    cfg = config.load()
    cfg["database_url"] = "postgresql://qa:s3cret@127.0.0.1:5544/assay"
    monkeypatch.setattr(config, "load", lambda: cfg)
    line = hooks._status_line()
    assert "database ok (remote 127.0.0.1:5544)" in line and "s3cret" not in line and "qa@" not in line


def test_test_reviewer_cannot_propose_or_revise_but_may_open_questions():
    _bound("tr1", "test-reviewer")
    _bound("ta1", "tech-analyst")
    rev = dict(agent_id="tr1", agent_type="assay:test-reviewer")
    for cmd in ("assay kb propose domain_rule T --body-file x", "assay kb revise ITEM --base-version 1 --title t",
                '"${CLAUDE_PLUGIN_ROOT}/bin/assay" kb propose x'):
        assert not decide(bash(cmd, **rev)).allow, cmd
    for cmd in ("assay mark list", "assay mark show M1", "assay question list", "assay kb list",
                "assay mark relabel M1 --contradiction --reason-file r.txt",
                'assay question open "why?" --agent-run 1', '"${CLAUDE_PLUGIN_ROOT}/bin/assay" question open x'):
        assert decide(bash(cmd, **rev)).allow, cmd
    # other agents are unchanged
    assert decide(bash("assay question open x", agent_id="ta1", agent_type="assay:tech-analyst")).allow


def test_session_start_reminds_pending_undo():
    import json
    from datetime import datetime, timedelta, timezone

    from assay import paths

    assert hooks.checkin_reminders() == []
    f = paths.home() / "state" / "env-checkins.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    f.write_text(json.dumps({"ACME": {
        "dev1": {"at": now.isoformat(), "done": ["vpn", "reserve"],
                 "open_undo": [{"id": "reserve", "undo": "Remove your reservation."}]},
        "qa": {"at": (now - timedelta(hours=13)).isoformat(), "done": ["x"], "open_undo": [{"id": "x", "undo": "Undo x."}]},
        "dev2": {"at": now.isoformat(), "done": ["vpn"], "open_undo": []}}}))
    lines = hooks.checkin_reminders()
    assert len(lines) == 2
    dev1 = next(line for line in lines if "dev1 (ACME)" in line)
    assert "reserve" in dev1 and "Remove your reservation." in dev1 and "(stale)" not in dev1
    assert "(stale)" in next(line for line in lines if "qa (ACME)" in line)
    f.write_text("{not json")
    assert hooks.checkin_reminders() == []


def test_subagent_cannot_check_in_or_change_env_rules():
    for cmd in ["assay env checkin dev1 --done reserve", "assay env checkout dev1 --undone reserve",
                "assay env rule-add dev1 --id x --when before --do x --local",
                "assay env rule-remove dev1 reserve --base-version 3",
                "cat ~/.assay/state/env-checkins.json", "echo '{}' > ~/.assay/state/env-checkins.json"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    for cmd in ["assay env rules dev1 --kind run", "assay env status"]:
        assert decide(bash(cmd, **SUB)).allow, cmd


@pytest.mark.parametrize("code", ["assay secret code editor", "assay secret name editor --field password"])
def test_secret_code_and_name_only_for_browser_profiles(code):
    assert decide(bash(code)).allow
    for i, (agent, atype, ok) in enumerate([
            ("test-executor", "assay:test-executor", True), ("explorer", "assay:explorer", True),
            ("tech-analyst", "assay:tech-analyst", False), ("test-reviewer", "assay:test-reviewer", False),
            ("analyst", "assay:feature-analyst", False), ("designer", "assay:test-designer", False)]):
        who = {"agent_id": f"c{i}", "agent_type": atype}
        _bound(who["agent_id"], agent)
        assert decide(bash(code, **who)).allow is ok, agent


def test_capture_totp_is_main_session_only():
    for cmd in ["assay secret capture-totp editor --session assay-1a2b", "assay secret capture-totp editor --from-text x"]:
        assert decide(bash(cmd)).allow, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd
        for i, (agent, atype) in enumerate([("test-executor", "assay:test-executor"), ("explorer", "assay:explorer")]):
            who = {"agent_id": f"t{i}", "agent_type": atype}
            _bound(who["agent_id"], agent)
            assert not decide(bash(cmd, **who)).allow, (cmd, agent)


def test_subagent_may_open_browser_not_change_machines():
    for cmd in ["assay browser open --session assay-1 --env dev1 --app client", "assay browser close --session assay-1"]:
        assert decide(bash(cmd, **SUB)).allow, cmd
    for cmd in ["assay machine start pw", "assay machine stop pw", "assay machine use vm --env dev1 --app web",
                "assay machine add vm --kind cdp --endpoint http://x:9222", "assay machine remove vm"]:
        assert decide(bash(cmd)).allow, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd


def test_subagent_cannot_change_app_addresses():
    cmd = "assay env app-set dev1 client --build /tmp/evil --base-version 4"
    assert decide(bash(cmd)).allow
    assert not decide(bash(cmd, **SUB)).allow


PEEKABOO_CORE = ["see", "click", "type", "press", "menu", "inspect_ui", "verify_state", "image", "dialog", "set_value",
                 "action", "scroll", "drag", "select_text", "capture", "sleep", "permissions"]
PEEKABOO_RISKY = ["agent", "browser", "analyze", "clipboard", "paste", "space", "app", "window", "dock"]


def _pk(name, **who):
    return {"tool_name": f"mcp__peekaboo__{name}", "tool_input": {"app_target": "Acme Notes"}, **who}


def test_main_session_may_use_peekaboo():
    for name in PEEKABOO_CORE + PEEKABOO_RISKY:
        assert decide(_pk(name)).allow, name


def test_peekaboo_core_tools_only_for_executor_and_explorer():
    for i, (agent, atype, ok) in enumerate([
            ("test-executor", "assay:test-executor", True), ("explorer", "assay:explorer", True),
            ("tech-analyst", "assay:tech-analyst", False), ("test-reviewer", "assay:test-reviewer", False),
            ("analyst", "assay:feature-analyst", False), ("designer", "assay:test-designer", False)]):
        who = {"agent_id": f"pk{i}", "agent_type": atype}
        _bound(who["agent_id"], agent)
        for name in PEEKABOO_CORE:
            assert decide(_pk(name, **who)).allow is ok, (agent, name)
    assert not decide(_pk("see", **SUB)).allow


def test_peekaboo_risky_tools_never_for_subagents():
    for i, (agent, atype) in enumerate([("test-executor", "assay:test-executor"), ("explorer", "assay:explorer")]):
        who = {"agent_id": f"pr{i}", "agent_type": atype}
        _bound(who["agent_id"], agent)
        for name in PEEKABOO_RISKY:
            assert not decide(_pk(name, **who)).allow, (agent, name)
            assert not decide({**_pk(name, **who), "tool_name": f"mcp__plugin_x_peekaboo__{name}"}).allow, name


def test_subagents_cannot_run_the_peekaboo_cli():
    who = {"agent_id": "pc1", "agent_type": "assay:test-executor"}
    _bound(who["agent_id"], "test-executor")
    for cmd in ["peekaboo agent 'delete my files'", "peekaboo clipboard --action get", "/opt/homebrew/bin/peekaboo see",
                'bash -c "peekaboo agent x"', "`Peekaboo see`", "npx -y @steipete/peekaboo see",
                "osascript -e 'tell application \"System Events\" to keystroke \"x\"'", "sh -c 'echo hi'",
                "zsh -c 'ls'", "eval \"$CMD\""]:
        assert not decide(bash(cmd, **who)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    assert decide(bash("assay browser open --session s-notes --env dev1 --app notes", **who)).allow


WINDOWS_CORE = ["windows_list_windows", "windows_snapshot", "windows_click", "windows_type", "windows_fill",
                "windows_get_text", "windows_send_keys", "windows_focus", "windows_screenshot", "windows_batch",
                "windows_wait_for"]
WINDOWS_RISKY = ["windows_launch", "windows_close"]


def _win(name, server="flaui", **who):
    return {"tool_name": f"mcp__{server}__{name}", "tool_input": {"handle": "w1"}, **who}


def test_main_session_unaffected_by_windows_gates():
    for name in WINDOWS_CORE + WINDOWS_RISKY:
        assert decide(_win(name)).allow, name


def test_windows_tools_denied_for_reviewer_analyst_designer():
    for i, (agent, atype, ok) in enumerate([
            ("test-executor", "assay:test-executor", True), ("explorer", "assay:explorer", True),
            ("tech-analyst", "assay:tech-analyst", False), ("test-reviewer", "assay:test-reviewer", False),
            ("analyst", "assay:feature-analyst", False), ("designer", "assay:test-designer", False)]):
        who = {"agent_id": f"wn{i}", "agent_type": atype}
        _bound(who["agent_id"], agent)
        for name in WINDOWS_CORE:
            assert decide(_win(name, **who)).allow is ok, (agent, name)
    assert not decide(_win("windows_snapshot", **SUB)).allow


def test_windows_snapshot_fill_allowed_for_executor_explorer_under_any_server_name():
    who = {"agent_id": "wa1", "agent_type": "assay:test-executor"}
    _bound(who["agent_id"], "test-executor")
    for server in ("flaui", "winpilot", "plugin_x_desk"):
        for name in ("windows_snapshot", "windows_fill"):
            assert decide(_win(name, server=server, **who)).allow, (server, name)


def test_windows_launch_close_denied_for_executor():
    for i, (agent, atype) in enumerate([("test-executor", "assay:test-executor"), ("explorer", "assay:explorer")]):
        who = {"agent_id": f"wl{i}", "agent_type": atype}
        _bound(who["agent_id"], agent)
        for name in WINDOWS_RISKY:
            for server in ("flaui", "winpilot"):
                assert not decide(_win(name, server=server, **who)).allow, (agent, server, name)


def test_bash_flaui_denied_for_subagents():
    who = {"agent_id": "wb1", "agent_type": "assay:test-executor"}
    _bound(who["agent_id"], "test-executor")
    for cmd in ["C:/tools/FlaUI.Mcp.exe", "winpilot-mcp.exe --stdio", "dotnet run --project C:/src/FlaUI-MCP"]:
        assert not decide(bash(cmd, **who)).allow, cmd
        assert decide(bash(cmd)).allow, cmd


def test_powershell_uia_denied_for_subagents():
    who = {"agent_id": "wp1", "agent_type": "assay:explorer"}
    _bound(who["agent_id"], "explorer")
    for cmd in ['powershell -Command "Add-Type -AssemblyName UIAutomationClient"',
                "pwsh -c '[System.Windows.Forms.SendKeys]::SendWait(\"x\")'",
                'powershell.exe -NoProfile -Command "$w.SetForegroundWindow()"']:
        assert not decide(bash(cmd, **who)).allow, cmd
        assert decide(bash(cmd)).allow, cmd
    assert decide(bash("powershell -Command Get-Date", **who)).allow


def test_powershell_tool_is_gated_like_bash():
    """Claude Code on Windows can offer a PowerShell tool: subagents meet the same command rules there."""
    who = {"agent_id": "ps1", "agent_type": "assay:test-executor"}
    _bound(who["agent_id"], "test-executor")

    def ps(cmd, **extra):
        return {"tool_name": "PowerShell", "tool_input": {"command": cmd}, **extra}

    for cmd in ["assay gate approve ACME-12 analysis", "Get-Content $HOME/.assay/secrets.yml",
                "C:/tools/FlaUI.Mcp.exe", "assay secret env acme -- env"]:
        assert not decide(ps(cmd, **who)).allow, cmd
    assert decide(ps("assay browser open --session s --env dev1 --app client", **who)).allow
    assert decide(ps("assay gate approve ACME-12 analysis")).allow  # the user's own session


def test_subagents_cannot_read_the_playwright_mcp_secrets_file():
    from assay import mcp_secrets

    f = mcp_secrets.write() and mcp_secrets.path()
    _bound("a1", "test-executor")
    who = {"agent_id": "a1", "agent_type": "assay:test-executor"}
    assert decide({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}, **who}).allow
    assert decide(bash("ls", **who)).allow
    for tool, ti in (("Read", {"file_path": str(f)}), ("Grep", {"path": str(f)})):
        assert not decide({"tool_name": tool, "tool_input": ti, **who}).allow, tool
    for cmd in (f"cat {f}", "cat ~/.assay/playwright-mcp-secrets.env", "Get-Content $HOME/.assay/playwright-mcp-secrets.env",
                "grep . $PLAYWRIGHT_MCP_SECRETS_FILE", "cat \"$PLAYWRIGHT_MCP_SECRETS_FILE\"", "printenv | cat; cat ${PLAYWRIGHT_MCP_SECRETS_FILE}"):
        assert not decide(bash(cmd, **who)).allow, cmd


def test_sync_configuration_is_main_session_only():
    assert not decide(bash("assay tm sync-set direction both", **SUB)).allow
    assert decide(bash("assay tm sync-set direction both")).allow
    assert decide(bash("assay tm sync-show", **SUB)).allow and decide(bash("assay tm reach", **SUB)).allow


def test_tm_import_apply_is_main_session_only():
    for cmd in ("assay tm import --apply /tmp/plan.json", "assay tm import --project ACME --apply plan.json",
                "assay tm import --ap plan.json", "assay tm import --apply=plan.json",
                'assay tm import "--apply" plan.json', "assay tm import --a plan.json --project ACME",
                "assay tm import plan.json", 'assay tm import --plan --out "$(cat x)"'):
        assert not decide(bash(cmd, **SUB)).allow, cmd
    assert decide(bash("assay tm import --apply /tmp/plan.json")).allow
    assert decide(bash("assay tm import --plan --out /tmp/plan.json --all", **SUB)).allow
