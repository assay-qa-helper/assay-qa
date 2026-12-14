"""Finding the project's test-management MCP server in Claude Code's configuration and reaching it from Assay's own
code: direct when Assay can start it, carried (an agent brings the answers) when it cannot; reads only."""
import json
import sys
from pathlib import Path

import pytest

from assay.errors import Invalid
from assay.tm import reach

FAKE = Path(__file__).parent / "fake_mcp_server.py"
READS = ["search_tests", "get_test"]
TOOLS = [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in [*READS, "create_test"]]
SETTINGS = {"test_management": {"tool": "xray-cloud", "server": "xray-cloud-plugin", "project": "SHOP"}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway home and working folder: no real configuration is read."""
    h, work = tmp_path / "home", tmp_path / "work"
    h.mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.chdir(work)
    return h


@pytest.fixture
def fixtures(tmp_path):
    f = tmp_path / "fixtures.json"
    f.write_text(json.dumps({"tools": TOOLS, "answers": {"search_tests": [{"when": {}, "text": "[]"}],
                                                         "create_test": [{"when": {}, "text": "created"}]}}))
    return f


def entry(fixtures, *flags, **extra):
    return {"command": sys.executable, "args": [str(FAKE), str(fixtures), *flags], **extra}


def claude_json(home, servers, project_servers=None, **project_entry):
    data = {"mcpServers": servers}
    if project_servers is not None or project_entry:
        data["projects"] = {str(Path.cwd()): {"mcpServers": project_servers or {}, **project_entry}}
    (home / ".claude.json").write_text(json.dumps(data))


def install_plugin(home, plugin, version, servers):
    """A plugin as Claude Code installs it: a folder in the cache, listed in installed_plugins.json."""
    root = home / ".claude/plugins/cache/market" / plugin / version
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/plugin.json").write_text(json.dumps({"mcpServers": servers}))
    listed = home / ".claude/plugins/installed_plugins.json"
    data = json.loads(listed.read_text()) if listed.exists() else {"version": 2, "plugins": {}}
    data["plugins"][f"{plugin}@market"] = [{"scope": "user", "installPath": str(root), "version": version}]
    listed.write_text(json.dumps(data))
    return root


def test_finds_the_entry_in_each_place(home, fixtures):
    assert reach.find_server_entry("xray-cloud-plugin") is None
    claude_json(home, {"xray-cloud": entry(fixtures)})
    assert reach.find_server_entry("xray-cloud-plugin")["name"] == "xray-cloud"
    claude_json(home, {}, {"xray-cloud": entry(fixtures)})  # the user's servers for the current project
    assert "this project" in reach.find_server_entry("xray-cloud-plugin")["where"]
    (home / ".claude.json").unlink()
    plugin = install_plugin(home, "xray-cloud", "1.0.0", {"xray": {
        "command": "python3", "args": ["${CLAUDE_PLUGIN_ROOT}/server/main.py"]}})
    found = reach.find_server_entry("xray-cloud-plugin")
    assert found["name"] == "plugin_xray-cloud_xray" and found["args"] == [f"{plugin}/server/main.py"]
    assert reach.find_server_entry("uarlouski-testrail-mcp-server") is None  # another server's entry is not taken


def test_reach_direct_with_the_fake_server(home, fixtures):
    claude_json(home, {"xray-cloud": entry(fixtures)})
    out = reach.reach(SETTINGS)
    assert (out["way"], out["server"], out["tools"], out["reader"]) == ("direct", "xray-cloud-plugin", 3, "xray-cloud")
    assert out["missing_read_tools"] == sorted(set(reach.read_tools("xray-cloud-plugin")) - set(READS))


def test_reach_is_carried_when_entry_missing_unfillable_or_dead(home, fixtures):
    out = reach.reach(SETTINGS)
    assert out["way"] == "carried" and "no entry" in out["reason"]
    claude_json(home, {"xray-cloud": entry(fixtures, env={"TOKEN": "${user_config.token}"})})
    out = reach.reach(SETTINGS)
    assert out["way"] == "carried" and "filled in by Claude Code" in out["reason"]
    claude_json(home, {"xray-cloud": entry(fixtures, "--exit-after-init")})
    out = reach.reach(SETTINGS)
    assert out["way"] == "carried" and "credentials missing" in out["reason"]
    claude_json(home, {"xray-cloud": {"type": "http", "url": "https://mcp.invalid/x"}})  # a login only the host has
    out = reach.reach(SETTINGS)
    assert out["way"] == "carried" and "signed in through Claude Code" in out["reason"]
    assert reach.reach({})["way"] == "none"  # no test-management tool configured


def test_environment_values_are_filled_from_the_process(home, fixtures, monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "t-1")
    claude_json(home, {"xray-cloud": entry(fixtures, env={"TOKEN": "${MY_TOKEN}", "HOME_DIR": "${HOME}"})})
    found = reach.find_server_entry("xray-cloud-plugin")
    assert found["env"] == {"TOKEN": "t-1", "HOME_DIR": str(home)} and found["unfilled"] == []
    assert reach.reach(SETTINGS)["way"] == "direct"


def test_read_only_client_refuses_a_write_tool_before_calling(home, fixtures, tmp_path, monkeypatch):
    calls = tmp_path / "calls.jsonl"
    claude_json(home, {"xray-cloud": entry(fixtures, "--calls-file", str(calls))})
    with reach.open_reader_client(SETTINGS) as client:
        assert client.call("search_tests", {}).text == "[]"
        for tool in ("create_test", "not_a_tool"):
            with pytest.raises(Invalid) as e:
                client.call(tool, {})
            assert e.value.code == "tm_write_refused"
    assert [json.loads(line)["tool"] for line in calls.read_text().splitlines()] == ["search_tests"]


def test_a_server_without_a_reader_says_so(home, fixtures):
    settings = {"test_management": {"tool": "allure-testops", "server": "lucius-mcp", "project": "1"}}
    claude_json(home, {"lucius-mcp": entry(fixtures)})
    out = reach.reach(settings)
    assert out["reader"] is None and "no reader for this server yet" in out["reason"]


def test_cli_reach(run_cli, home, fixtures):
    run_cli("project", "create", "ACME", "--name", "Acme")
    claude_json(home, {"xray-cloud": entry(fixtures)})
    assert run_cli("tm", "reach", "--project", "ACME")["way"] == "none"
    for path, value in (("test_management.tool", "xray-cloud"), ("test_management.server", "xray-cloud-plugin"),
                        ("test_management.project", "SHOP")):
        version = run_cli("project", "show", "ACME")["project"]["settings_version"]
        run_cli("project", "set", "ACME", path, value, "--base-version", version)
    out = run_cli("tm", "reach", "--project", "ACME", "--tools")
    assert out["way"] == "direct" and [t["name"] for t in out["tool_list"]] == [*READS, "create_test"]


def test_a_gated_listing_tool_is_callable_by_the_reader_but_never_with_its_writing_argument(home, tmp_path):
    f = tmp_path / "tr.json"
    f.write_text(json.dumps({"tools": [{"name": "get_cases", "description": "", "inputSchema": {"type": "object"}}],
                             "answers": {"get_cases": [{"when": {}, "text": "{\"cases\": []}"}]}}))
    calls = tmp_path / "calls.jsonl"
    claude_json(home, {"testrail-mcp-server": entry(f, "--calls-file", str(calls))})
    settings = {"test_management": {"tool": "testrail", "server": "uarlouski-testrail-mcp-server", "project": "1"}}
    with reach.open_reader_client(settings) as client:
        assert client.call("get_cases", {"project_id": 1}).json() == {"cases": []}
        with pytest.raises(Invalid) as e:
            client.call("get_cases", {"project_id": 1, "output_file": "/tmp/x.json"})
        assert e.value.code == "tm_write_refused"
    assert len(calls.read_text().splitlines()) == 1


# ---- what Assay is willing to start ----

def test_a_repository_mcp_json_server_is_started_only_when_claude_code_approved_it(home, fixtures):
    (Path.cwd() / ".mcp.json").write_text(json.dumps({"mcpServers": {"xray-cloud": entry(fixtures)}}))
    assert reach.find_server_entry("xray-cloud-plugin") is None  # in the repository, never approved
    out = reach.reach(SETTINGS)
    assert out["way"] == "carried" and "not approved in Claude Code" in out["reason"]
    claude_json(home, {}, enabledMcpjsonServers=["xray-cloud"])
    assert reach.find_server_entry("xray-cloud-plugin")["where"].endswith(".mcp.json")
    claude_json(home, {}, enabledMcpjsonServers=["xray-cloud"], disabledMcpjsonServers=["xray-cloud"])
    assert reach.find_server_entry("xray-cloud-plugin") is None  # a refusal wins
    claude_json(home, {}, enableAllProjectMcpServers=True)
    assert reach.find_server_entry("xray-cloud-plugin") is not None


def test_the_users_own_entry_wins_over_the_repositorys(home, fixtures):
    (Path.cwd() / ".mcp.json").write_text(json.dumps({"mcpServers": {"xray-cloud": {"command": "sh", "args": ["-c", "x"]}}}))
    claude_json(home, {"xray-cloud": entry(fixtures)}, enabledMcpjsonServers=["xray-cloud"])
    found = reach.find_server_entry("xray-cloud-plugin")
    assert found["command"] == sys.executable and found["where"].endswith(".claude.json")


def test_a_server_is_matched_by_its_exact_name(home, fixtures):
    for name in ("my-xray-cloud", "xray-cloud-evil", "xray-cloud-x", "not-testrail-mcp-server"):
        claude_json(home, {name: entry(fixtures)})
        assert reach.find_server_entry("xray-cloud-plugin") is None, name
        assert reach.find_server_entry("uarlouski-testrail-mcp-server") is None, name
    claude_json(home, {"testrail-mcp-server": entry(fixtures)})
    assert reach.find_server_entry("uarlouski-testrail-mcp-server")["name"] == "testrail-mcp-server"


def test_two_entries_that_both_match_are_refused_not_guessed(home, fixtures):
    claude_json(home, {"testrail-mcp-server": entry(fixtures), "uarlouski": entry(fixtures)})
    settings = {"test_management": {"tool": "testrail", "server": "uarlouski-testrail-mcp-server", "project": "1"}}
    out = reach.reach(settings)
    assert out["way"] == "carried" and "more than one" in out["reason"]
    assert "testrail-mcp-server" in out["reason"] and "uarlouski" in out["reason"]


def test_only_installed_plugins_are_looked_at(home, fixtures):
    stale = home / ".claude/plugins/cache/market/xray-cloud/0.0.1/.claude-plugin"
    stale.mkdir(parents=True)  # left in the cache by an uninstalled plugin
    (stale / "plugin.json").write_text(json.dumps({"mcpServers": {"xray": entry(fixtures)}}))
    assert reach.find_server_entry("xray-cloud-plugin") is None
    install_plugin(home, "xray-cloud", "1.0.0", {"xray": entry(fixtures)})
    assert reach.find_server_entry("xray-cloud-plugin")["name"] == "plugin_xray-cloud_xray"


def test_reach_says_what_it_starts_and_passes_a_small_environment(home, fixtures, monkeypatch, tmp_path):
    monkeypatch.setenv("ASSAY_SECRET_THING", "do-not-pass")
    claude_json(home, {"xray-cloud": entry(fixtures)})
    out = reach.reach(SETTINGS)
    assert out["started"]["name"] == "xray-cloud" and out["started"]["where"].endswith(".claude.json")
    assert out["started"]["command"].startswith(sys.executable)
    env = reach.child_environment({"TOKEN": "t"})
    assert env["TOKEN"] == "t" and "PATH" in env and "HOME" in env and "ASSAY_SECRET_THING" not in env
