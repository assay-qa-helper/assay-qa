import json

import pytest

from assay import config, integrations, plugin_config
from assay.errors import Invalid

XRAY_TOOLS = ["create_test", "edit_test", "add_test_steps", "set_lifecycle_label", "create_test_set",
              "add_tests_to_test_set", "create_test_plan", "add_tests_to_test_plan", "create_test_execution",
              "update_test_run", "import_execution_results", "get_test", "search_tests", "delete_test"]


def _configured(monkeypatch, servers):
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: servers)


def test_detect_reports_capabilities(monkeypatch):
    _configured(monkeypatch, [("plugin_xray-cloud_xray", "plugin"), ("playwright", "npx")])
    found = integrations.detect("test_management")
    assert [f["server_id"] for f in found] == ["xray-cloud-plugin"]
    f = found[0]
    assert f["tool"] == "xray-cloud" and f["server"] == "plugin_xray-cloud_xray"
    assert {"create_test", "create_set", "create_plan", "create_execution", "upload_results_file"} <= set(f["capabilities"])
    assert f["report"].startswith("tests ✓ sets ✓ plans ✓ executions ✓ evidence")
    assert integrations.detect("test_management") == found
    _configured(monkeypatch, [])
    assert integrations.detect("test_management") == []


def test_other_server_without_upload_has_no_evidence_capability():
    names = ["create_test_case", "update_test_case", "add_test_steps", "get_test_case", "list_projects"]
    out = integrations.map_other("test_management", "acme-tcm", names)
    assert out["mapping"]["create_test"] == "create_test_case"
    assert "upload_results_file" not in out["capabilities"] and "attach_evidence" not in out["capabilities"]
    assert out["report"].endswith("evidence ✗")
    # an upload tool whose arguments take file content, not a path, is no file upload either
    schemas = {"import_results": {"properties": {"content": {"type": "string"}}}}
    out = integrations.map_other("test_management", "acme-tcm", ["import_results"], schemas)
    assert "upload_results_file" not in out["capabilities"]
    # no schema known: mapped, but flagged unverified
    out = integrations.map_other("test_management", "acme-tcm", ["import_results"])
    assert out["mapping"]["upload_results_file"] == "import_results"
    assert out["capabilities"]["upload_results_file"] == {"unverified": True}
    # a path argument verifies it
    schemas = {"import_results": {"properties": {"file_path": {"type": "string"}}}}
    out = integrations.map_other("test_management", "acme-tcm", ["import_results"], schemas)
    assert out["capabilities"]["upload_results_file"] == {}


@pytest.mark.parametrize("prop,expected", [
    ("file_content", {"unverified": True}), ("file", {"unverified": True}), ("base64", {"unverified": True}),
    ("path", {}), ("file_path", {}), ("filepath", {}), ("File_Path", {}),
])
def test_only_an_exact_path_property_verifies_an_upload(prop, expected):
    schemas = {"import_results": {"properties": {prop: {"type": "string"}}}}
    out = integrations.map_other("test_management", "acme-tcm", ["import_results"], schemas)
    if prop == "base64":  # no file-ish key at all: the tool takes content, so it is not used
        assert "upload_results_file" not in out["capabilities"]
        return
    assert out["capabilities"]["upload_results_file"] == expected
    assert out["report"].endswith("evidence ✓" if expected == {} else "evidence ?")


def test_save_custom_evidence_operations_are_unverified_by_default():
    mapping = {"upload_results_file": "import_results", "attach_evidence": "attach_file", "create_test": "create_case"}
    saved = integrations.save_custom("test_management", "testrail", "acme-tcm", mapping)
    assert saved["unverified"] == ["attach_evidence", "upload_results_file"]
    saved = integrations.save_custom("test_management", "testrail", "acme-tcm", mapping, verified=["upload_results_file"])
    assert saved["unverified"] == ["attach_evidence"]
    saved = integrations.save_custom("test_management", "testrail", "acme-tcm", mapping, unverified=["create_test"],
                                     verified=["upload_results_file", "attach_evidence", "create_test"])
    assert saved["unverified"] == ["create_test"]  # --unverified still honoured for any operation


def test_cli_save_custom_verified_flag(run_cli):
    base = ["integrations", "save-custom", "--category", "test_management", "--tool", "testrail", "--server", "acme-tcm",
            "--mapping", json.dumps({"upload_results_file": "import_results"})]
    run_cli(*base)
    assert config.load()["integrations"]["custom"]["test_management"]["acme-tcm"]["unverified"] == ["upload_results_file"]
    run_cli(*base, "--verified", json.dumps(["upload_results_file"]))
    assert config.load()["integrations"]["custom"]["test_management"]["acme-tcm"]["unverified"] == []


def test_map_other_proposes_by_name():
    out = integrations.map_other("test_management", "acme-tcm", XRAY_TOOLS + ["mcp__acme__create_test_set"])
    m = out["mapping"]
    assert m["create_test"] == "create_test" and m["update_test"] == "edit_test"
    assert m["add_steps"] == "add_test_steps" and m["create_set"] == "create_test_set"
    assert m["add_to_set"] == "add_tests_to_test_set" and m["create_plan"] == "create_test_plan"
    assert m["add_to_plan"] == "add_tests_to_test_plan" and m["create_execution"] == "create_test_execution"
    assert m["upload_results_file"] == "import_execution_results"
    assert len(set(m.values())) == len(m)  # a tool serves one operation
    assert set(out["capabilities"]) == set(m)


def test_map_other_read_tools_are_conservative():
    names = ["get_test", "list_projects", "search_tests", "find_plan", "read_run", "get_or_create_test",
             "fetch_test", "describe_test", "create_test", "delete_test", "run_query", "get_and_update_test"]
    out = integrations.map_other("test_management", "s", names)
    assert out["read_tools"] == ["fetch_test", "find_plan", "get_test", "list_projects", "read_run", "search_tests"]
    assert "get_or_create_test" not in out["read_tools"]


def test_custom_mapping_saved_locally_only(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    before = run_cli("project", "show", "ACME")
    out = integrations.map_other("test_management", "acme-tcm", ["create_test_case", "get_test_case"])
    integrations.save_custom("test_management", "testrail", "acme-tcm", out["mapping"], out["read_tools"])
    custom = config.load()["integrations"]["custom"]["test_management"]["acme-tcm"]
    assert custom["tool"] == "testrail" and custom["tools"] == {"create_test": "create_test_case"}
    assert custom["read_tools"] == ["get_test_case"]
    assert run_cli("project", "show", "ACME") == before  # nothing went to the shared project settings
    assert "integrations" not in json.dumps(before)
    with pytest.raises(Invalid):
        integrations.save_custom("test_management", "testrail", "s", {"not_an_operation": "x"})
    with pytest.raises(Invalid):
        integrations.save_custom("test_management", "testrail", "s", {"create_test": "create_test_case"}, ["create_test_case"])
    # the tool is a catalog key or a tool outside the catalog; a near-miss of a catalog key and a tracker are refused
    for tool, says in (("xray", "xray-cloud"), ("jira", "tracker"), ("Acme", "lowercase")):
        with pytest.raises(Invalid, match=says):
            integrations.save_custom("test_management", tool, "s", {"create_test": "create_test_case"})
    assert "s" not in config.load()["integrations"]["custom"]["test_management"]
    assert integrations.detect("test_management") == []  # saved but not configured in Claude Code: not detected


def test_custom_server_is_detected_when_configured(monkeypatch):
    integrations.save_custom("test_management", "testrail", "acme-tcm", {"create_test": "create_test_case"})
    _configured(monkeypatch, [("acme-tcm", "https://tcm.acme.test/mcp")])
    found = integrations.detect("test_management")
    assert len(found) == 1 and found[0]["level"] == "custom" and found[0]["server"] == "acme-tcm"
    assert found[0]["capabilities"] == {"create_test": {}}
    assert found[0]["report"] == "tests ✓ sets ✗ plans ✗ executions ✗ evidence ✗"


def test_setup_check_line(run_cli, monkeypatch):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    assert "test_management" not in run_cli("setup", "check")
    run_cli("project", "set", "ACME", "test_management.tool", "xray-cloud", "--base-version", 1)
    run_cli("project", "set", "ACME", "test_management.server", "xray-cloud-plugin", "--base-version", 2)
    assert "not detected" in run_cli("setup", "check")["test_management"]
    _configured(monkeypatch, [("plugin_xray-cloud_xray", "plugin")])
    line = run_cli("setup", "check")["test_management"]
    assert line.startswith("xray-cloud via plugin_xray-cloud_xray (tests ✓ sets ✓ plans ✓ executions ✓ evidence")
    assert line.endswith(")")


def test_cli_commands(run_cli, monkeypatch, tmp_path):
    _configured(monkeypatch, [("plugin_xray-cloud_xray", "plugin")])
    out = run_cli("integrations", "detect", "--category", "test_management")
    assert out["servers"][0]["server_id"] == "xray-cloud-plugin"
    f = tmp_path / "tools.json"
    f.write_text(json.dumps([{"name": "create_test_case", "inputSchema": {}}, "get_test_case",
                             {"name": "import_results", "inputSchema": {"properties": {"file_path": {}}}}]))
    out = run_cli("integrations", "map-other", "--category", "test_management", "--server", "acme-tcm",
                  "--tools-file", str(f))
    assert out["mapping"] == {"create_test": "create_test_case", "upload_results_file": "import_results"}
    assert out["capabilities"]["upload_results_file"] == {}
    run_cli("integrations", "save-custom", "--category", "test_management", "--tool", "testrail", "--server", "acme-tcm",
            "--mapping", json.dumps(out["mapping"]), "--read-tools", json.dumps(out["read_tools"]))
    assert config.load()["integrations"]["custom"]["test_management"]["acme-tcm"]["read_tools"] == ["get_test_case"]


def test_map_other_proposes_a_usable_mapping_for_a_testrail_style_server():
    """Tool names of @uarlouski/testrail-mcp-server v3.4.0 (frozen fixture): runs are `mutate_run`, results go by case
    id, projects are `query_*`. The proposal covers tests, executions, results, evidence and the project check."""
    from pathlib import Path

    names = (Path(__file__).parent / "fixtures" / "testrail_mcp_server_tools.txt").read_text().split()
    schemas = {"add_attachment": {"properties": {"entity_type": {}, "entity_id": {}, "file_path": {}}}}
    out = integrations.map_other("test_management", "testrail-mcp-server", names, schemas)
    m = out["mapping"]
    assert m["create_test"] == "add_case" and m["update_test"] == "update_case"
    assert m["create_execution"] == "mutate_run"
    assert m["report_results"] == "add_results_for_cases"  # keyed by case, not the run's test ids
    assert m["attach_evidence"] == "add_attachment" and not out["capabilities"]["attach_evidence"]
    assert m["list_projects"] == "query_project"
    assert {"query_project", "get_statuses", "get_case"} <= set(out["read_tools"])
    assert not {"mutate_run", "add_case", "update_case", "add_attachment"} & set(out["read_tools"])
    assert out["report"] == "tests ✓ sets ✗ plans ✗ executions ✓ evidence ✓"


def test_detect_prefers_the_approved_mapping_over_a_known_catalog_entry(monkeypatch):
    """lucius-mcp is a `known` catalog server with a thin map. Once the user approved a mapping saved under the
    configured name, detect (and so setup check and the publisher) reports that mapping only, as the gate does."""
    _configured(monkeypatch, [("lucius-mcp", "uvx --from lucius-mcp start")])
    assert [f["level"] for f in integrations.detect("test_management")] == ["known"]
    integrations.save_custom("test_management", "allure-testops", "lucius-mcp",
                             {"create_test": "create_test_case", "create_execution": "create_launch",
                              "report_results": "upload_test_results"}, read_tools=["get_project"])
    found = integrations.detect("test_management")
    assert [(f["server_id"], f["level"]) for f in found] == [("lucius-mcp", "custom")]
    assert found[0]["report"].startswith("tests ✓ sets ✗ plans ✗ executions ✓")
    line = integrations.status_line({"tool": "allure-testops", "server": "lucius-mcp"})
    assert line.startswith("allure-testops via lucius-mcp (tests ✓")


def test_detect_keeps_a_recommended_entry_next_to_a_custom_one(monkeypatch):
    _configured(monkeypatch, [("testrail-mcp-server", "npx -y @uarlouski/testrail-mcp-server")])
    integrations.save_custom("test_management", "testrail", "testrail-mcp-server", {"create_test": "add_case"})
    levels = sorted(f["level"] for f in integrations.detect("test_management"))
    assert levels == ["custom", "recommended"]
