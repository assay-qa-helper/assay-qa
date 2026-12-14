"""Azure DevOps setup: plugin options, the setup check, `assay story process`, the trackers MCP flow and the skills."""
import json
from pathlib import Path

import httpx
import pytest

from assay import config, integrations, plugin_config, trackers
from assay.errors import Invalid

PLUGIN = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
AZURE_TOOLS = FIXTURES / "mcp" / "azure-devops-mcp-2.11.1.json"
SERVER_HINT = ("Azure DevOps Server: Microsoft's MCP servers support only Azure DevOps Services; "
               "use tracker access api")


def _skill(name: str) -> str:
    return (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _set(run_cli, settings: dict) -> None:
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    v = 1
    for path, value in settings.items():
        v = run_cli("project", "set", "ACME", path, value, "--base-version", v)["project"]["settings_version"]


def _azure_project(run_cli, base_url: str, access: str) -> None:
    _set(run_cli, {"tracker.type": "azure", "tracker.base_url": base_url, "tracker.project": "Acme",
                   "tracker.access": access})


# --- plugin options ----------------------------------------------------------------------------------------------

def test_plugin_json_matches_registry():
    fields = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["userConfig"]
    assert tuple(fields["tracker"]["options"]) == trackers.names()
    project = fields["tracker_project"]
    assert project["type"] == "string" and project["required"] is False
    assert project["title"] and "Azure DevOps" in project["description"]
    assert "Azure Boards" in fields["tracker_url"]["description"]
    assert "Azure Boards" in fields["tracker_token"]["description"]
    assert "Microsoft" in fields["tracker_access"]["description"]


def test_tracker_project_option_applies(svc):
    opts = plugin_config.read_options({"CLAUDE_PLUGIN_OPTION_TRACKER": "azure",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_ACCESS": "mcp",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "https://dev.azure.com/acme",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_PROJECT": "Proj",
                                       "CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME"})
    plugin_config.apply(opts, lambda: svc)
    assert svc.get_project("ACME").settings["tracker"]["project"] == "Proj"


def test_version_is_bumped_to_0_10_0():
    import assay

    assert assay.__version__ == "0.14.0"
    assert 'version = "0.14.0"' in (PLUGIN / "pyproject.toml").read_text()


# --- the setup check -----------------------------------------------------------------------------------------------

def test_setup_check_reports_missing_azure_token(run_cli):
    from assay import secrets

    _azure_project(run_cli, "https://dev.azure.com/acme", "api")
    out = run_cli("setup", "check")
    assert out["tracker"] == "missing_token"
    assert any("assay secret set azure" in h for h in out["hints"])
    secrets.provider().set("azure", "t0ken")
    assert run_cli("setup", "check")["tracker"] == "ok"


def test_setup_check_azure_server_says_api_only(run_cli):
    _azure_project(run_cli, "https://tfs.corp/tfs/DefaultCollection", "mcp")
    out = run_cli("setup", "check")
    assert out["tracker"] == "mcp"
    assert SERVER_HINT in out["hints"]


def test_setup_check_azure_services_reports_the_server(run_cli, monkeypatch):
    _azure_project(run_cli, "https://dev.azure.com/acme", "mcp")
    out = run_cli("setup", "check")
    assert out["tracker_server"] == "Azure Boards via no server chosen: not detected in Claude Code"
    assert SERVER_HINT not in out["hints"]
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("azure-devops", "npx -y @azure-devops/mcp acme")])
    out = run_cli("setup", "check")
    assert out["tracker_server"] == "Azure Boards via azure-devops-mcp: read ✓ comment ✓ tag ✓ create ✓"


def test_setup_check_jira_mcp_has_no_tracker_server_line(run_cli):
    _set(run_cli, {"tracker.type": "jira", "tracker.access": "mcp"})
    out = run_cli("setup", "check")
    assert out["tracker"] == "mcp" and "tracker_server" not in out


def test_detect_trackers_lists_the_server_with_its_status_line(run_cli, monkeypatch):
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("azure-devops", "npx -y @azure-devops/mcp acme")])
    out = run_cli("integrations", "detect", "--category", "trackers")
    [hit] = [s for s in out["servers"] if s["tool"] == "azure"]
    assert hit["server"] == "azure-devops" and hit["server_id"] == "azure-devops-mcp"
    assert hit["status"] == "Azure Boards via azure-devops-mcp: read ✓ comment ✓ tag ✓ create ✓"


# --- assay story process -------------------------------------------------------------------------------------------

def _board(process: str, has_bug: bool):
    from assay.connectors.azure import AzureBoardsConnector

    def handler(request: httpx.Request):
        path = request.url.path
        if path == "/acme/_apis/projects/Acme":
            return httpx.Response(200, json={"id": "11111111-1111-4111-8111-111111111111", "name": "Acme"})
        if path == "/acme/_apis/projects/11111111-1111-4111-8111-111111111111/properties":
            return httpx.Response(200, json={"count": 1, "value": [{"name": "System.Process Template",
                                                                    "value": process}]})
        if path == "/acme/Acme/_apis/wit/workitemtypes/Bug":
            return httpx.Response(200, json={"name": "Bug"}) if has_bug else httpx.Response(404, json={})
        return httpx.Response(500)

    return AzureBoardsConnector("https://dev.azure.com/acme", "tok", "Acme", transport=httpx.MockTransport(handler))


def test_story_process_prints_basic(run_cli, monkeypatch):
    from assay import connectors

    _azure_project(run_cli, "https://dev.azure.com/acme", "api")
    monkeypatch.setattr(connectors, "for_project", lambda project: _board("Basic", False))
    assert run_cli("story", "process") == {"ok": True, "process": "Basic", "has_bug_type": False,
                                           "bugs_type": "Issue"}


def test_story_process_inherited_agile_keeps_bug(run_cli, monkeypatch):
    from assay import connectors

    _azure_project(run_cli, "https://dev.azure.com/acme", "api")
    monkeypatch.setattr(connectors, "for_project", lambda project: _board("Acme Agile", True))
    assert run_cli("story", "process") == {"ok": True, "process": "Acme Agile", "has_bug_type": True,
                                           "bugs_type": "Bug"}


def test_story_process_on_a_tracker_without_processes(run_cli, monkeypatch):
    from assay import connectors

    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    monkeypatch.setattr(connectors, "for_project", lambda project: object())
    out = run_cli("story", "process", ok=False)
    assert "process" in json.dumps(out) and "Azure Boards" in json.dumps(out)


# --- a custom tracker entry never shadows a server that matches the verified map -------------------------------------

def _fixture_tool_names() -> list[str]:
    return [t["name"] for t in json.loads(AZURE_TOOLS.read_text(encoding="utf-8"))["tools"]]


def test_save_custom_refuses_a_server_matching_the_verified_map():
    with pytest.raises(Invalid, match="this server matches the verified map; no custom mapping needed"):
        integrations.save_custom("trackers", "azure", "azure-devops", {"fetch_issue": "wit_work_item"},
                                 offered_tools=_fixture_tool_names())
    assert "trackers" not in ((config.load().get("integrations") or {}).get("custom") or {})


def test_save_custom_accepts_an_older_server_that_differs():
    old = [n for n in _fixture_tool_names() if n != "wit_work_item"] + ["wit_get_work_item"]
    saved = integrations.save_custom("trackers", "azure", "azure-devops", {"fetch_issue": "wit_get_work_item"},
                                     read_tools=["wit_get_work_item"], offered_tools=old)
    assert saved["tools"] == {"fetch_issue": "wit_get_work_item"}


def test_cli_save_custom_tools_file_refuses_a_matching_server(run_cli, tmp_path):
    f = tmp_path / "tools.json"
    f.write_text(AZURE_TOOLS.read_text(encoding="utf-8"))
    out = run_cli("integrations", "save-custom", "--category", "trackers", "--tool", "azure",
                  "--server", "azure-devops", "--mapping", '{"fetch_issue": "wit_work_item"}',
                  "--tools-file", str(f), ok=False)
    assert "this server matches the verified map" in json.dumps(out)


# --- skills and docs -----------------------------------------------------------------------------------------------

def test_bug_triage_skill_names_the_map():
    text = _skill("bug-triage")
    step8 = text[text.index("## 8. Create"):text.index("## 9. Return")]
    assert "assay integrations detect --category trackers" in step8
    assert "`create_issue`" in step8 and "`createJiraIssue`" in step8
    assert "`wit_work_item_write`" in step8 and "action: create" in step8
    assert "evidence kept in Assay" in step8 and "takes a file path" in step8
    assert "assay bug link KEY --tracker-key" in step8


def test_setup_skill_azure_block():
    text = _skill("setup")
    step4 = text[text.index("4. **Tracker.**"):text.index("5. **Browser driver.**")]
    for needed in ("tracker.type azure", "tracker.project", "Work Items (Read & write)", "Code (Read & write)",
                   "secret set azure", "assay story process", "bugs.type", "Issue", "collection URL",
                   "claude mcp add --transport stdio azure-devops -- npx -y @azure-devops/mcp <org>",
                   "claude mcp add --transport http ado https://mcp.dev.azure.com/<org>",
                   "app registration", "assay integrations compare --category trackers --server azure-devops-mcp",
                   "map-other --category trackers", "save-custom --category trackers", "**Azure DevOps Services**",
                   "code.repos", "host: azure", "project/repo"):
        assert needed in step4, needed
    assert "only when compare reports a mismatch" in step4


def test_setup_skill_sets_the_top_level_bugs_type_for_api_and_mcp():
    text = _skill("setup")
    step4 = text[text.index("4. **Tracker.**"):text.index("5. **Browser driver.**")]
    assert "tracker.bugs.type" not in step4
    assert step4.count("assay project set KEY bugs.type Issue") >= 2  # the API step and the MCP step
    mcp = step4[step4.index("- **Azure DevOps MCP**"):step4.index("Otherwise (access `api`)")]
    assert "`wit_work_item`" in mcp and "`get_type`" in mcp and "`workItemType`" in mcp and "`Bug`" in mcp
    assert "assay project set KEY bugs.type Issue" in mcp


def test_setup_skill_names_azure_in_the_mcp_opener_and_the_token_aliases():
    text = _skill("setup")
    step4 = text[text.index("4. **Tracker.**"):text.index("5. **Browser driver.**")]
    opener = step4[:step4.index("- **Azure DevOps MCP**")]
    assert "Azure DevOps MCP server" in opener.split("Assay uses it")[0]
    assert "(`youtrack`, `jira` or `azure`)" in step4


def _connector_with(settings: dict):
    from types import SimpleNamespace

    from assay import connectors, secrets

    secrets.provider().set("azure", "t0ken")
    tracker = {"type": "azure", "base_url": "https://dev.azure.com/acme", "project": "Acme", "token_alias": "azure"}
    return connectors.for_project(SimpleNamespace(key="ACME", settings={"tracker": tracker, **settings}))


def test_connector_reads_the_top_level_bugs_type():
    assert _connector_with({"bugs": {"type": "Issue"}}).bugs == {"type": "Issue"}
    assert _connector_with({}).bugs == {}


def test_connector_keeps_a_tracker_bugs_type_when_there_is_no_top_level_one():
    from types import SimpleNamespace

    from assay import connectors, secrets

    secrets.provider().set("azure", "t0ken")
    tracker = {"type": "azure", "base_url": "https://dev.azure.com/acme", "project": "Acme", "token_alias": "azure",
               "bugs": {"type": "Issue"}}
    conn = connectors.for_project(SimpleNamespace(key="ACME", settings={"tracker": tracker}))
    assert conn.bugs == {"type": "Issue"}
    conn = connectors.for_project(SimpleNamespace(key="ACME", settings={"tracker": tracker, "bugs": {"type": "Task"}}))
    assert conn.bugs == {"type": "Task"}


def test_skills_do_not_name_jira_and_youtrack_as_the_only_trackers():
    for name in ("orchestrator", "feature-analyst"):
        assert "(YouTrack or Jira)" not in _skill(name) and "; YouTrack or Jira)" not in _skill(name), name
        assert "Azure Boards" in _skill(name), name
    orch = _skill("orchestrator")
    assert "`wit_work_item_comment_write`" in orch and "`addCommentToJiraIssue`" in orch
    assert "`wit_work_item`" in _skill("feature-analyst")
    assert "Azure Boards" in _skill("tech-analyst")
    assert "Azure Boards" in _skill("knowledge")


def test_docs_document_azure_boards():
    """The README names Azure Boards; the setup lives in docs/integrations.md (moved out of the README)."""
    assert "Azure Boards" in (PLUGIN.parent / "README.md").read_text(encoding="utf-8")
    text = (PLUGIN.parent / "docs" / "integrations.md").read_text(encoding="utf-8")
    assert "Azure Boards" in text and "assay secret set azure" in text and "tracker.project" in text
