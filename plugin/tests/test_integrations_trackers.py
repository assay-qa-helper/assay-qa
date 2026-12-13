"""Tracker maps in the integration catalog: the Azure DevOps MCP entries, the "Other" mapping and the version check."""
import ast
import json
from pathlib import Path

import pytest

from assay import _yaml, config, integrations, plugin_config, trackers
from assay.errors import Invalid
from assay.integrations import _is_read_action, _is_read_name

FIXTURES = Path(__file__).parent / "fixtures"
AZURE_FIXTURE = FIXTURES / "mcp" / "azure-devops-mcp-2.11.1.json"


def _fixture() -> dict:
    return json.loads(AZURE_FIXTURE.read_text(encoding="utf-8"))


def _azure(server_id="azure-devops-mcp") -> dict:
    (s,) = [s for s in integrations.servers("trackers", "azure") if s["id"] == server_id]
    return s


def _raw_azure() -> dict:
    raw = _yaml.yaml.safe_load((Path(integrations.__file__).parent / "catalog.yml").read_text(encoding="utf-8"))
    (s,) = [s for s in raw["trackers"]["azure"]["servers"] if s["id"] == "azure-devops-mcp"]
    return s


def _classes(s: dict) -> dict:
    """Each tool's one class: key write, create, read-by-action, scope or read."""
    out = {}
    for t in s["read_tools"]:
        out.setdefault(t, []).append("read")
    for t in s["scope_tools"]:
        out.setdefault(t, []).append("scope")
    for t in set(s["read_actions"]) | set(s["key_args"]) | set(s["create_tools"]):
        cls = "key write" if t in s["key_args"] else "create" if t in s["create_tools"] else "read-by-action"
        out.setdefault(t, []).append(cls)
    return out


def test_azure_entry_matches_the_frozen_fixture():
    fx = _fixture()
    assert fx["version"] == "2.11.1"
    by_name = {t["name"]: t for t in fx["tools"]}
    s = _azure()
    assert s["level"] == "recommended" and s["official"] is True
    assert s["verified_version"] == "2.11.1" and s["verified_min"] == "2.9.0"
    classes = _classes(s)
    # every fixture tool is classified exactly once, and every tool the map names is in the fixture
    assert {t: c for t, c in classes.items() if len(c) != 1} == {}
    assert set(by_name) - set(classes) == set(), "unclassified fixture tools: a new server version needs a decision"
    named = set(classes) | set(s["tools"].values())
    assert named - set(by_name) == set()
    # actions named in the map are the server's actions
    for tool, actions in list(s["read_actions"].items()) + list(s["create_tools"].items()):
        assert set(actions) <= set(by_name[tool]["actions"]), tool
    # the read_actions tools read for the listed actions; their other actions are writes
    assert s["read_actions"] == {"wit_backlog": ["list", "list_work_items"], "pipelines_artifact": ["list"]}
    # key paths are exactly the work item id arguments the source declares
    for tool, paths in s["key_args"].items():
        assert set(paths) == set(by_name[tool]["id_args"]), tool
    assert s["key_args"]["wit_backlog"] == ["ids[]", "previousId", "nextId", "parentId"]
    assert s["key_args"]["repo_pull_request_write"] == ["workItems~"]
    assert s["create_tools"] == {"wit_work_item_write": ["create"]}  # add_child writes the parent: a key write
    # a write tool carrying ids is a key write or a scope tool (test cases are never Assay stories)
    for name, t in by_name.items():
        if t["id_args"] and name not in s["read_tools"]:
            assert name in s["key_args"] or name in s["scope_tools"], name
    assert "repo_pull_request_write" not in s["scope_tools"]
    assert {"testplan_test_case_write", "testplan_test_suite_write"} <= set(s["scope_tools"])
    assert "pipelines_artifact" not in s["read_tools"] and "wit_work_item" in s["read_tools"]
    assert s["tools"] == {"fetch_issue": "wit_work_item", "search": "wit_query",
                          "add_comment": "wit_work_item_comment_write", "add_tag": "wit_work_item_write",
                          "create_issue": "wit_work_item_write", "list_projects": "core_list_projects"}
    assert set(s["capabilities"]) == set(integrations.CONTRACTS["trackers"])
    # no tool declares annotations at 2.11.1: the map is the only read signal
    assert all(not t["annotations"] for t in fx["tools"])


def test_azure_entry_validates_against_its_tool_list():
    names = [t["name"] for t in _fixture()["tools"]]
    raw = _raw_azure()
    integrations._server("trackers", "azure", {**raw, "tool_list_fixture": names})
    bad = {**raw, "key_args": {**raw["key_args"], "wit_get_work_item": ["id"]}, "tool_list_fixture": names}
    with pytest.raises(Invalid, match="wit_get_work_item"):
        integrations._server("trackers", "azure", bad)
    with pytest.raises(Invalid):
        integrations._server("trackers", "azure", {**raw, "create_tools": {"wit_create": []}, "tool_list_fixture": names})


def test_azure_remote_is_known_with_an_empty_map():
    s = _azure("azure-devops-remote")
    assert s["level"] == "known" and s["recognise"] == ["mcp.dev.azure.com"]
    assert "claude mcp add --transport http ado https://mcp.dev.azure.com/<org> --client-id <id> " \
           "--callback-port 3118" in s["install"]
    assert "Remote Azure DevOps MCP Server" in s["install"]
    assert s["tools"] == {} and s["read_tools"] == [] and s["read_actions"] == {} and s["key_args"] == {}
    assert s["create_tools"] == {} and s["scope_tools"] == []


def test_azure_install_text():
    s = _azure()
    assert s["recognise"] == ["azure-devops", "azure_devops", "azuredevops", "@azure-devops/mcp"]
    for part in ("claude mcp add --transport stdio azure-devops -- npx -y @azure-devops/mcp <org>",
                 "-d core work work-items repositories", "interactive", "azcli", "PERSONAL_ACCESS_TOKEN"):
        assert part in s["install"], part


TRACKER_BASE = {"id": "t", "level": "known", "recognise": ["t"], "install": "i"}


def test_tracker_entry_validation_rejects_overlap():
    with pytest.raises(Invalid, match="overlap"):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "read_tools": ["w"], "key_args": {"w": ["id"]}})
    with pytest.raises(Invalid, match="overlap"):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "read_tools": ["w"], "create_tools": {"w": []}})
    with pytest.raises(Invalid, match="overlap"):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "read_tools": ["w"], "scope_tools": ["w"]})
    with pytest.raises(Invalid, match="overlap"):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "read_tools": ["w"], "read_actions": {"w": ["get"]}})
    # a read_actions tool may carry keys and creates only for its other actions
    ok = integrations._server("trackers", "azure", {**TRACKER_BASE, "read_actions": {"w": ["list"]},
                                                      "key_args": {"w": ["ids[]"]}, "create_tools": {"w": ["create"]}})
    assert ok["read_actions"] == {"w": ["list"]} and ok["key_args"] == {"w": ["ids[]"]}
    with pytest.raises(Invalid):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "read_actions": {"w": ["list"]},
                                                   "create_tools": {"w": ["list"]}})
    with pytest.raises(Invalid):  # every action creates, including the read ones
        integrations._server("trackers", "azure", {**TRACKER_BASE, "read_actions": {"w": ["list"]},
                                                   "create_tools": {"w": []}})
    with pytest.raises(Invalid):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "key_args": {"w": ["bad path!"]}})
    with pytest.raises(Invalid):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "verified_version": 2})
    # mapped read operations may name read tools
    ok = integrations._server("trackers", "azure", {**TRACKER_BASE, "tools": {"fetch_issue": "get_issue"},
                                                      "read_tools": ["get_issue"]})
    assert ok["read_tools"] == ["get_issue"]
    with pytest.raises(Invalid):
        integrations._server("trackers", "azure", {**TRACKER_BASE, "tools": {"add_comment": "get_issue"},
                                                   "read_tools": ["get_issue"]})


def test_jira_and_youtrack_entries_keep_empty_maps():
    for tool in ("jira", "youtrack"):
        for s in integrations.servers("trackers", tool):
            assert s["tools"] == {} and s["read_tools"] == [] and s["capabilities"] == {}
            assert s["read_actions"] == {} and s["key_args"] == {} and s["create_tools"] == {}
            assert s["scope_tools"] == [] and s["verified_version"] is None


def test_prefixed_read_names():
    assert _is_read_name("core_list_projects") and _is_read_name("get_issue")
    assert not _is_read_name("wit_work_item") and not _is_read_name("core_create_project")
    assert not _is_read_name("a_b_get_issue")  # exactly one prefix token
    assert not _is_read_name("core_get_or_create_project") and not _is_read_name("create_get_issue")
    assert _is_read_name("mcp__ado__core_list_projects")
    assert _is_read_action("list") and _is_read_action("list_work_items") and _is_read_action("get_content")
    assert not _is_read_action("reorder") and not _is_read_action("download") and not _is_read_action("get_and_update")


def test_map_other_reads_action_enums():
    schemas = {"x_backlog": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "reorder"]},
        "ids": {"type": "array", "items": {"type": "integer"}}}}}
    out = integrations.map_other("trackers", "acme", ["x_backlog"], schemas)
    assert out["read_actions"] == {"x_backlog": ["list"]}
    assert out["key_args"] == {"x_backlog": ["ids[]"]}
    assert "x_backlog" not in out["read_tools"]
    # an all-read enum on a plainly read name is a read tool; on any other name every action is listed
    schemas = {"get_things": {"properties": {"action": {"enum": ["get", "list"]}}},
               "work": {"properties": {"action": {"enum": ["list_iterations", "get_team_settings"]}}}}
    out = integrations.map_other("trackers", "acme", ["get_things", "work"], schemas)
    assert out["read_tools"] == ["get_things"]
    assert out["read_actions"] == {"work": ["list_iterations", "get_team_settings"]}


def test_map_other_finds_key_args_in_arrays():
    schemas = {"x_link_write": {"properties": {
        "action": {"enum": ["link", "unlink"]},
        "updates": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "number"}, "linkToId": {"type": "number"}, "type": {"type": "string"}}}},
        "workItemId": {"type": "number"}, "title": {"type": "string"}}}}
    out = integrations.map_other("trackers", "acme", ["x_link_write"], schemas)
    assert out["key_args"] == {"x_link_write": ["updates[].id", "updates[].linkToId", "workItemId"]}
    assert out["read_actions"] == {} and out["create_tools"] == {}


def test_map_other_uses_readonly_hint():
    """R13: readOnlyHint never makes a read on its own; it is noted and the tool is classified like any other."""
    tool = {"inputSchema": {"properties": {"id": {"type": "number"}}}, "annotations": {"readOnlyHint": True}}
    out = integrations.map_other("trackers", "acme", ["wit_thing", "wit_other", "get_issue"],
                                 {"wit_thing": tool, "wit_other": {"properties": {"id": {"type": "number"}}},
                                  "get_issue": {**tool}})
    assert out["read_tools"] == ["get_issue"]  # a read by its name, not by the hint
    assert out["key_args"] == {"wit_other": ["id"], "wit_thing": ["id"]}
    assert "wit_thing: the server marks it read-only; kept gated" in out["notes"]
    assert not any(n.startswith("get_issue") for n in out["notes"])


def test_map_other_creates_are_issue_creation_only():
    action = {"properties": {"action": {"enum": ["create", "update", "add_child"]}}}
    schemas = {"wit_work_item_write": action, "repo_file_write": action, "pipelines_write": action,
               "create_bug": action}
    names = ["create_issue", "jira_create_issue", "create_work_item", "gh_create_bug", "new_issue",
             "create_comment", "create_issue_link", "create_or_update_issue", "a_b_create_issue", "repo_create_branch",
             "wit_work_item_write", "repo_file_write", "pipelines_write", "create_bug"]
    out = integrations.map_other("trackers", "acme", names, schemas)
    assert out["create_tools"] == {
        "create_issue": [], "jira_create_issue": [], "create_work_item": [], "gh_create_bug": [], "new_issue": [],
        "wit_work_item_write": ["create"],  # add_child writes the parent: a key write
        "create_bug": ["create"],  # an issue create with an action enum: only its create actions
    }
    # action-enum tools never get [] while other actions exist
    assert all(v for k, v in out["create_tools"].items() if k in schemas)
    # nor does the contract mapping take a comment, link or create-or-update tool as create_issue
    out = integrations.map_other("trackers", "acme", ["create_comment", "create_issue_link", "create_or_update_issue"])
    assert "create_issue" not in out["mapping"] and out["create_tools"] == {}


def test_map_other_proposes_creates_and_the_tracker_mapping():
    schemas = {"wit_work_item_write": {"properties": {"action": {"enum": ["create", "update", "add_child"]},
                                                      "id": {"type": "number"}, "parentId": {"type": "number"}}}}
    names = ["create_issue", "jira_create_issue", "wit_work_item_write", "core_list_projects", "get_issue",
             "add_comment", "search_issues"]
    out = integrations.map_other("trackers", "acme", names, schemas)
    assert out["create_tools"] == {"create_issue": [], "jira_create_issue": [],
                                   "wit_work_item_write": ["create"]}
    assert out["key_args"]["wit_work_item_write"] == ["id", "parentId"]
    assert out["mapping"]["list_projects"] == "core_list_projects"
    assert out["mapping"]["fetch_issue"] == "get_issue" and out["mapping"]["create_issue"] == "create_issue"
    assert out["mapping"]["add_comment"] == "add_comment" and out["mapping"]["search"] == "search_issues"
    assert out["scope_tools"] == []
    assert out["report"] == "read ✓ comment ✓ tag ✗ create ✓"
    for key in ("category", "server", "mapping", "capabilities", "read_tools", "unmapped_tools", "notes", "report"):
        assert key in out


def test_map_other_test_management_shape_unchanged():
    out = integrations.map_other("test_management", "s", ["get_test", "create_test"])
    assert set(out) == {"category", "server", "mapping", "capabilities", "read_tools", "unmapped_tools", "notes",
                        "report"}


def test_save_custom_trackers_stores_the_map():
    saved = integrations.save_custom(
        "trackers", "azure", "my-ado", {"fetch_issue": "wit_work_item", "list_projects": "core_list_projects"},
        ["core_list_projects"], read_actions={"wit_work_item": ["get"], "wit_backlog": ["list"]},
        key_args={"wit_backlog": ["ids[]"]}, create_tools={"wit_work_item_write": ["create"]},
        scope_tools=["repo_create_branch"])
    stored = config.load()["integrations"]["custom"]["trackers"]["my-ado"]
    assert stored == saved
    assert saved["read_actions"] == {"wit_backlog": ["list"], "wit_work_item": ["get"]}
    assert saved["key_args"] == {"wit_backlog": ["ids[]"]}
    assert saved["create_tools"] == {"wit_work_item_write": ["create"]}
    assert saved["scope_tools"] == ["repo_create_branch"] and saved["read_tools"] == ["core_list_projects"]
    with pytest.raises(Invalid, match="reorder"):
        integrations.save_custom("trackers", "azure", "my-ado", {}, read_actions={"wit_backlog": ["list", "reorder"]})
    with pytest.raises(Invalid):
        integrations.save_custom("trackers", "azure", "my-ado", {}, read_tools=["get_x"], key_args={"get_x": ["id"]})
    with pytest.raises(Invalid):
        integrations.save_custom("test_management", "testrail", "t", {}, key_args={"x": ["id"]})


def test_save_custom_test_management_entry_unchanged():
    saved = integrations.save_custom("test_management", "testrail", "t", {"create_test": "add_case"}, ["get_case"])
    assert set(saved) == {"tool", "tools", "read_tools", "unverified"}


def test_compare_tools_reports_old_server():
    out = integrations.compare_tools("trackers", "azure-devops-mcp", ["wit_get_work_item", "wit_create_work_item"])
    assert out["matches"] is False
    assert "wit_work_item" in out["missing"] and "core_list_projects" in out["missing"]
    assert "wit_work_item" in out["required_missing"] and "core_list_projects" in out["required_missing"]
    assert out["extra"] == ["wit_create_work_item", "wit_get_work_item"]
    same = integrations.compare_tools("trackers", "azure-devops-mcp", [t["name"] for t in _fixture()["tools"]])
    assert same == {"missing": [], "extra": [], "required_missing": [], "matches": True}
    newer = integrations.compare_tools("trackers", "azure-devops-mcp",
                                       [t["name"] for t in _fixture()["tools"]] + ["mcp__ado__wit_new_tool"])
    # a newer server with extra tools matches: nothing the map names is missing, and the extra tools (reported) stay
    # unclassified, so the gate calls them writes
    assert newer == {"missing": [], "extra": ["wit_new_tool"], "required_missing": [], "matches": True}
    found = integrations.tracker_classify("mcp__azure-devops__wit_new_tool", {"id": 4521}, "azure")
    assert found["kind"] == "write" and found["keys"] == ["4521"]
    with pytest.raises(Invalid):
        integrations.compare_tools("trackers", "nope", [])


LIVE_FILTERED_TOOLS = [
    "core_list_project_teams", "core_list_projects", "core_get_identity_ids", "work", "work_iteration_write",
    "work_capacity_write", "repo_repository", "repo_pull_request", "repo_pull_request_org", "repo_pull_request_thread",
    "repo_branch", "repo_file", "repo_file_write", "repo_search_commits", "repo_pull_request_write",
    "repo_pull_request_thread_write", "repo_create_branch", "wit_work_item", "wit_query", "wit_backlog",
    "wit_work_item_attachment", "wit_work_item_attachment_upload", "wit_work_item_attachment_link",
    "wit_work_item_write", "wit_work_item_comment_write", "wit_work_item_link_write"]


def test_compare_tools_tolerates_the_domain_filter():
    """Server 2.11.1 started with `-d core work work-items repositories` omits pipelines, wiki, search, testplan and
    advsec tools: it still matches, those tools are only reported as missing."""
    out = integrations.compare_tools("trackers", "azure-devops-mcp", LIVE_FILTERED_TOOLS)
    assert out["matches"] is True and out["required_missing"] == []
    assert out["missing"] and not set(out["missing"]) & set(LIVE_FILTERED_TOOLS)


def test_compare_tools_live_list_with_an_unknown_extra_tool_matches():
    out = integrations.compare_tools("trackers", "azure-devops-mcp", LIVE_FILTERED_TOOLS + ["wit_brand_new"])
    assert out["matches"] is True and "wit_brand_new" in out["extra"]


@pytest.mark.skip(reason="superseded by test_integrations_gitlab (GitLab plan)")
@pytest.mark.parametrize("tool", ["jira", "youtrack"])
def test_save_custom_tracker_refuses_a_type_without_a_catalog_map(tool):
    """The gate reads custom maps only for tracker types with a catalog map (azure today): a jira or youtrack entry
    would be saved and silently ignored."""
    with pytest.raises(Invalid, match=r"only for trackers with a catalog map \(azure\)"):
        integrations.save_custom("trackers", tool, "my-server", {"fetch_issue": "get_issue"}, ["get_issue"])
    assert "trackers" not in ((config.load().get("integrations") or {}).get("custom") or {})


def test_cli_save_custom_help_offers_only_mapped_tracker_types():
    from assay.cli import integrations as cli_integrations

    text = open(cli_integrations.__file__, encoding="utf-8").read()
    start = text.index('"integrations", "save-custom"') if '"integrations", "save-custom"' in text else 0
    block = text[start:text.index("def save_custom", start)]
    block = __import__("re").sub(r'"\s*\n\s*"', "", block)  # join the adjacent string literals
    assert "for trackers azure" in block and "jira, youtrack or azure" not in block


def test_cli_compare(run_cli, tmp_path):
    f = tmp_path / "tools.json"
    f.write_text(json.dumps([{"name": "wit_get_work_item", "inputSchema": {}}, "core_list_projects"]))
    out = run_cli("integrations", "compare", "--category", "trackers", "--server", "azure-devops-mcp",
                  "--tools-file", str(f))
    assert out["matches"] is False and out["extra"] == ["wit_get_work_item"]
    assert "core_list_projects" not in out["missing"]


def test_cli_trackers_map_other_and_save_custom(run_cli, tmp_path):
    f = tmp_path / "tools.json"
    f.write_text(json.dumps({"tools": [
        {"name": "x_backlog", "inputSchema": {"properties": {"action": {"enum": ["list", "reorder"]},
                                                              "ids": {"type": "array"}}}},
        {"name": "x_view", "inputSchema": {"properties": {"id": {"type": "number"}}},
         "annotations": {"readOnlyHint": True}}]}))
    out = run_cli("integrations", "map-other", "--category", "trackers", "--server", "acme", "--tools-file", str(f))
    assert out["read_actions"] == {"x_backlog": ["list"]} and out["read_tools"] == []
    assert "x_view: the server marks it read-only; kept gated" in out["notes"]
    run_cli("integrations", "save-custom", "--category", "trackers", "--tool", "azure", "--server", "acme",
            "--mapping", "{}", "--read-tools", json.dumps(out["read_tools"]),
            "--read-actions", json.dumps(out["read_actions"]),
            "--key-args", json.dumps(out["key_args"]), "--create-tools", "{}", "--scope-tools", '["x_wiki"]')
    stored = config.load()["integrations"]["custom"]["trackers"]["acme"]
    assert stored["read_actions"] == {"x_backlog": ["list"]} and stored["read_tools"] == []
    assert stored["key_args"] == {"x_backlog": ["ids[]"], "x_view": ["id"]}
    assert stored["scope_tools"] == ["x_wiki"]


def test_status_line_for_trackers(monkeypatch):
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("azure-devops", "npx -y @azure-devops/mcp acme")])
    monkeypatch.setattr(integrations, "custom", lambda cat: {})
    assert integrations.status_line({"type": "azure"}, "trackers") == \
        "Azure Boards via azure-devops-mcp: read ✓ comment ✓ tag ✓ create ✓"
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [])
    assert "not detected" in integrations.status_line({"type": "azure"}, "trackers")


def test_azure_hints_come_from_the_catalog():
    hints = integrations.recognise_hints("trackers", "azure")
    assert hints == ("azure-devops", "azure_devops", "azuredevops", "@azure-devops/mcp", "mcp.dev.azure.com")
    own = trackers.get("azure").mcp_hints
    assert set(hints) <= set(own) and "ado" in own
    assert trackers.get("jira").mcp_hints == ("atlassian", "jira")


def test_integrations_module_keeps_py39_syntax():
    """The PreToolUse hook imports the catalog's gate code on Python 3.9."""
    ast.parse(Path(integrations.__file__).read_text(encoding="utf-8"), feature_version=(3, 9))


def test_test_management_entries_unchanged():
    snapshot = json.loads((FIXTURES / "integrations_test_management_main.json").read_text(encoding="utf-8"))
    assert integrations.catalog()["test_management"] == snapshot
