"""The publish operation and the gate: test-management writes only after the user's yes, fail closed."""
import json
import re
import time
from pathlib import Path

import pytest

from assay import hooks, integrations, plugin_config
from assay.tm import operation

POLICY = hooks.load_policy()
SUB = {"agent_id": "a1", "agent_type": "general-purpose"}
XRAY_WRITE = "mcp__plugin_xray-cloud_xray__create_test"
XRAY_READ = "mcp__plugin_xray-cloud_xray__get_test"
FROZEN = Path(__file__).parent / "fixtures" / "xray_cloud_plugin_tools.txt"


def call(tool, **extra):
    return {"tool_name": tool, "tool_input": {"summary": "x"}, **extra}


def decide(payload):
    def factory():
        raise AssertionError("the publish gate needs no database")
    return hooks.pre_tool_use(payload, POLICY, factory)


def bash(cmd, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **extra}


def test_tm_write_denied_without_operation():
    d = decide(call(XRAY_WRITE))
    assert not d.allow and "assay tm approve" in d.message and XRAY_WRITE in d.message
    operation.open("publish ACME-T1")
    operation.close()
    assert not decide(call(XRAY_WRITE)).allow


def test_tm_write_allowed_in_open_operation():
    operation.open("publish ACME-T1")
    assert decide(call(XRAY_WRITE)).allow
    assert decide(call("mcp__plugin_xray-cloud_xray__delete_test")).allow  # in scope once the user said yes


def test_operation_expires(monkeypatch):
    op = operation.open("publish", minutes=30)
    assert operation.current()["scope"] == "publish"
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 31 * 60)
    assert operation.current() is None
    assert not decide(call(XRAY_WRITE)).allow
    assert op["expires_at"] - op["opened_at"] == 30 * 60


def test_corrupt_state_counts_as_closed():
    f = operation.state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    for text in ("{not json", "[]", "{}", json.dumps({"scope": "x", "expires_at": "soon"}),
                 json.dumps({"scope": "x", "expires_at": True})):
        f.write_text(text)
        assert operation.current() is None, text
        assert not decide(call(XRAY_WRITE)).allow, text


def test_tm_done_closes(run_cli):
    out = run_cli("tm", "approve", "--scope", "publish ACME-T1")
    assert out["scope"] == "publish ACME-T1" and out["open"] is True
    assert decide(call(XRAY_WRITE)).allow
    status = run_cli("tm", "status")
    assert status["open"] is True and status["scope"] == "publish ACME-T1" and status["minutes_left"] > 0
    assert run_cli("tm", "done")["was_open"] is True
    assert run_cli("tm", "status")["open"] is False
    assert operation.current() is None
    assert not decide(call(XRAY_WRITE)).allow


def test_tm_approve_needs_a_scope(run_cli):
    run_cli("tm", "approve", ok=False)
    run_cli("tm", "approve", "--scope", "x", "--minutes", "0", ok=False)
    assert operation.current() is None


def test_read_tools_always_allowed():
    assert decide(call(XRAY_READ)).allow
    for name in ("search_tests", "get_test_runs", "list_folders"):
        assert decide(call(f"mcp__plugin_xray-cloud_xray__{name}")).allow
    assert decide(call("mcp__xray-cloud__get_test", **SUB)).allow  # reads for subagents too


def test_every_frozen_xray_tool_is_a_read_or_gated():
    names = [n.strip() for n in FROZEN.read_text().split() if n.strip()]
    reads = set(next(s for s in integrations.servers("test_management", "xray-cloud")
                     if s["id"] == "xray-cloud-plugin")["read_tools"])
    assert reads <= set(names)
    for n in names:
        allowed = decide(call(f"mcp__plugin_xray-cloud_xray__{n}")).allow
        assert allowed == (n in reads), n


def test_every_frozen_testrail_tool_is_a_read_or_gated():
    """The server name the setup step tells users to register: reads pass, everything else needs the operation."""
    names = (FROZEN.parent / "testrail_mcp_server_tools.txt").read_text().split()
    reads = set(next(s for s in integrations.servers("test_management", "testrail")
                     if s["id"] == "uarlouski-testrail-mcp-server")["read_tools"])
    assert {"query_project", "get_statuses"} <= reads
    for n in names:
        allowed = decide(call(f"mcp__testrail-mcp-server__{n}")).allow
        assert allowed == (n in reads), n
    assert not decide(call("mcp__testrail-mcp-server__add_case")).allow
    assert not decide(call("mcp__testrail-mcp-server__add_attachment")).allow


def test_unmapped_and_other_write_tools_are_gated():
    # not in any map, and a tool nobody has heard of: a tool is a read only when the allow-list says so
    for n in ("brand_new_tool", "set_preferences", "export_cucumber_features", "get_something_unlisted"):
        assert not decide(call(f"mcp__plugin_xray-cloud_xray__{n}")).allow, n


def test_unrelated_mcp_and_builtin_tools_not_gated():
    for t in ("mcp__playwright__browser_click", "mcp__plugin_context-mode_context-mode__ctx_search", "Read", "Bash",
              "mcp__youtrack__get_issue", "mcp__plugin_atlassian_atlassian__search"):
        assert decide(call(t)).allow, t


def test_other_catalog_servers_by_name_are_gated():
    for t in ("mcp__testrail__add_case", "mcp__plugin_testrail_testrail__add_case", "mcp__allure-testops__create_test_case",
              "mcp__lucius-mcp__create_test_case", "mcp__xray__create_test"):
        assert not decide(call(t)).allow, t


def test_configured_server_with_a_chosen_name_is_recognised(monkeypatch):
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("my-tcm", "https://mcp.testrail.example/mcp")])
    assert not decide(call("mcp__my-tcm__add_case")).allow


def test_custom_server_write_tools_gated(monkeypatch):
    mapping = {"create_test": "make_case", "update_test": "change_case"}
    integrations.save_custom("test_management", "testrail", "acme-tcm", mapping, read_tools=["get_case"])
    assert not decide(call("mcp__acme-tcm__make_case")).allow
    assert not decide(call("mcp__acme-tcm__delete_everything")).allow  # not on the allow-list
    assert not decide(call("mcp__plugin_acme_acme-tcm__make_case")).allow
    assert decide(call("mcp__acme-tcm__get_case")).allow
    assert decide(call("mcp__acme-other__make_case")).allow  # a different, unrecognised server
    operation.open("publish")
    assert decide(call("mcp__acme-tcm__make_case")).allow


def test_unreadable_catalog_denies_a_test_management_looking_tool(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("catalog broken")
    monkeypatch.setattr(integrations, "tools", boom)
    assert not decide(call(XRAY_WRITE)).allow
    assert not decide(call(XRAY_READ)).allow  # no allow-list to trust
    assert decide(call("mcp__playwright__browser_click")).allow


def test_unreadable_custom_config_still_gates_recognised_servers(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("config broken")
    monkeypatch.setattr(integrations, "custom", boom)
    assert not decide(call(XRAY_WRITE)).allow


def test_unreadable_custom_config_keeps_catalog_matches(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("config broken")
    monkeypatch.setattr(integrations, "custom", boom)
    for t in ("mcp__lucius-mcp__create_test_case", "mcp__pestrail__add_case", "mcp__triparc__create_test"):
        assert operation.classify(t)[0], t
    assert not operation.classify("mcp__acme-other__make_case")[0]  # no clue in the name, nothing recognised
    assert operation.classify("mcp__my-qase-thing__make_case")[0]  # looks like test management: gated


def test_malformed_custom_entry_matching_the_server_is_gated(monkeypatch):
    """A custom entry whose name is the server but whose value is malformed still makes the server a test-management
    one, with nothing known to be a read; other entries keep working."""
    entries = {"mytm": "oops", "listy": ["read_tools"], "nulls": {"read_tools": "get_case"},
               "good": {"read_tools": ["get_case"]}}
    monkeypatch.setattr(integrations, "custom", lambda cat: entries)
    for t in ("mcp__mytm__create_case", "mcp__mytm__get_case", "mcp__plugin_x_mytm__create_case",
              "mcp__listy__make_case", "mcp__nulls__get_case"):
        assert operation.classify(t)[0], t
        assert not decide(call(t)).allow, t
    assert operation.classify("mcp__lucius-mcp__create_test_case")[0]
    assert operation.classify("mcp__good__make_case")[0]
    assert not operation.classify("mcp__good__get_case")[0]


def test_custom_read_list_naming_a_write_is_not_trusted(monkeypatch):
    """Custom read_tools pass the same plain-read name rule as save-custom: a write name in the list stays gated."""
    monkeypatch.setattr(integrations, "custom", lambda cat: {
        "mytm": {"read_tools": ["create_case", "get_or_create_case", "delete_all", "get_case"]}})
    for t in ("create_case", "get_or_create_case", "delete_all"):
        assert not decide(call(f"mcp__mytm__{t}")).allow, t
    assert decide(call("mcp__mytm__get_case")).allow


def test_custom_entry_cannot_open_a_catalog_servers_writes(monkeypatch):
    """A custom entry named like a catalog server (`xray` matches `plugin_xray-cloud_xray`) cannot make that server's
    writes reads: a tool is a read only when every server it matched lists it as one."""
    monkeypatch.setattr(integrations, "custom", lambda cat: {"xray": {"read_tools": ["create_test", "get_test"]}})
    assert not decide(call(XRAY_WRITE)).allow
    assert decide(call(XRAY_READ)).allow  # both list it
    monkeypatch.setattr(integrations, "custom", lambda cat: {"xray": {"read_tools": []}})
    assert not decide(call(XRAY_READ)).allow  # matched servers disagree: not a read (fail closed)
    # even under the server's exact name, a recommended (verified) catalog entry keeps its say
    monkeypatch.setattr(integrations, "custom", lambda cat: {"plugin_xray-cloud_xray": {"read_tools": []}})
    assert not decide(call(XRAY_READ)).allow


def test_mapping_approved_for_a_known_server_replaces_its_empty_catalog_entry(monkeypatch):
    """`pestrail` is in the catalog as `known` with no read list, so every tool is gated. The mapping the user approved
    at setup, saved under that server's exact name, is what the gate uses then: its reads pass, writes stay gated."""
    monkeypatch.setattr(integrations, "custom", lambda cat: {})
    assert not decide(call("mcp__pestrail__get_case")).allow
    monkeypatch.setattr(integrations, "custom", lambda cat: {
        "pestrail": {"tool": "testrail", "tools": {"create_test": "add_case"}, "read_tools": ["get_case", "add_case"]}})
    assert decide(call("mcp__pestrail__get_case")).allow
    assert decide(call("mcp__pestrail__query_project", **{})).allow is False  # not on the approved list
    assert not decide(call("mcp__pestrail__add_case")).allow  # a write name never becomes a read
    operation.open("publish")
    assert decide(call("mcp__pestrail__add_case")).allow


def test_malformed_entry_for_a_known_server_does_not_replace_it(monkeypatch):
    monkeypatch.setattr(integrations, "custom", lambda cat: {"pestrail": "oops"})
    assert not decide(call("mcp__pestrail__get_case")).allow


def test_far_future_or_forged_expiry_is_closed():
    f = operation.state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for op in ({"scope": "x", "expires_at": 1e12}, {"scope": "x", "opened_at": now, "expires_at": now + 10 * 3600},
               {"scope": "x", "opened_at": now + 600, "expires_at": now + 900},
               {"scope": "x", "expires_at": now + 600}):
        f.write_text(json.dumps(op))
        assert operation.current() is None, op
        assert not decide(call(XRAY_WRITE)).allow
    operation.open("fine")
    assert operation.current() is not None


def test_subagent_cannot_forge_the_state_file():
    for cmd in ("echo '{\"scope\":\"x\",\"expires_at\":1e12}' > ~/.assay/state/tm-operation.json",
                "cat x > $ASSAY_HOME/state/tm-operation.json", "rm ~/.assay/state/tm-operation.json"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
    for tool in ("Write", "Edit"):
        p = {"tool_name": tool, "tool_input": {"file_path": str(operation.state_file()), "content": "x"}, **SUB}
        assert not decide(p).allow


def test_subagent_cannot_open_publish_operation():
    for cmd in ('assay tm approve --scope "publish all"', '"${CLAUDE_PLUGIN_ROOT}/bin/assay" tm approve --scope x',
                "python -m assay tm approve --scope x"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
    assert decide(bash('assay tm approve --scope "publish"')).allow  # the main session may
    assert decide(bash("assay tm status", **SUB)).allow


def test_subagent_cannot_link_close_or_save_custom_servers():
    """Like `config set` / `project set`: a subagent cannot record links, close the operation or change which
    servers and read tools the gate trusts."""
    for cmd in ("assay tm link --project ACME --tool xray-cloud --kind test --assay ACME-T1 --tool-key QA-1",
                "assay tm unlink --project ACME --tool xray-cloud --kind test --assay ACME-T1",
                '"${CLAUDE_PLUGIN_ROOT}/bin/assay" tm done', "assay tm done",
                "assay integrations save-custom --category test_management --tool testrail --server s --mapping '{}'",
                "python -m assay integrations save-custom --tool testrail --server s"):
        assert not decide(bash(cmd, **SUB)).allow, cmd
        assert decide(bash(cmd)).allow, cmd  # the main session may
    for cmd in ("assay tm links --project ACME", "assay tm status", "assay integrations map-other --help"):
        assert decide(bash(cmd, **SUB)).allow, cmd


def test_subagent_cannot_write_to_test_management_even_in_an_open_operation():
    operation.open("publish")
    assert not decide(call(XRAY_WRITE, **SUB)).allow
    assert decide(call(XRAY_READ, **SUB)).allow


def test_ci_claude_cannot_open_publish_operation(monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    d = decide(bash('assay tm approve --scope "publish"'))
    assert not d.allow and "profile=main" in d.message


def test_hook_entry_sees_mcp_tool_calls():
    hooks_json = json.loads((Path(hooks.__file__).parent.parent / "hooks" / "hooks.json").read_text())
    matcher = hooks_json["hooks"]["PreToolUse"][0]["matcher"]
    assert matcher in ("", "*") or re.fullmatch(matcher, XRAY_WRITE)
    assert "pre-tool-use" in hooks_json["hooks"]["PreToolUse"][0]["hooks"][0]["command"]


def test_hook_cli_denies_with_exit_2(tmp_path):
    import subprocess
    import sys

    env = {**__import__("os").environ, "ASSAY_HOME": str(tmp_path / "h")}
    p = subprocess.run([sys.executable, "-m", "assay", "hook", "pre-tool-use"], input=json.dumps(call(XRAY_WRITE)),
                       capture_output=True, text=True, env=env, cwd=str(Path(hooks.__file__).parent.parent))
    assert p.returncode == 2 and "assay tm approve" in p.stderr
