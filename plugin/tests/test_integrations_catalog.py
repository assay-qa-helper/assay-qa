from pathlib import Path

import pytest

from assay import integrations, trackers
from assay.errors import Invalid


def test_catalog_schema():
    cat = integrations.catalog()
    assert set(cat) == {"test_management", "trackers"}
    for category in cat:
        for tool, servers in ((t, integrations.servers(category, t)) for t in integrations.tools(category)):
            assert servers, tool
            for s in servers:
                assert s["level"] in ("recommended", "known")
                assert isinstance(s["official"], bool)
                assert s["recognise"] and s["install"]
                assert set(s["tools"]) <= set(integrations.CONTRACTS[category])
                assert set(s["write_tools"]) <= set(s["tools"].values())
                assert "upload_bytes" in s["limits"]


def test_capabilities_only_from_contract():
    for category in integrations.CONTRACTS:
        for tool in integrations.tools(category):
            for s in integrations.servers(category, tool):
                assert set(s["capabilities"]) <= set(integrations.CONTRACTS[category])
                assert set(s["tools"]) <= set(s["capabilities"])


def test_xray_recommended_server_has_real_tool_names():
    (s,) = [s for s in integrations.servers("test_management", "xray-cloud") if s["level"] == "recommended"]
    assert s["id"] == "xray-cloud-plugin"
    assert s["tools"]["upload_results_file"] == "import_execution_results"
    assert s["tools"]["create_test"] == "create_test"
    assert s["limits"]["upload_bytes"] == 25 * 1024 * 1024
    assert "create_test" in s["write_tools"]


def test_match_detects_xray_cloud_plugin():
    got = integrations.match("test_management", [("plugin:xray-cloud:xray", "npx something"), ("other", "x")])
    assert [(m["tool"], m["server_id"], m["level"]) for m in got] == [("xray-cloud", "xray-cloud-plugin", "recommended")]
    assert "create_test" in got[0]["capabilities"]


def test_tracker_hints_come_from_catalog_and_keep_old_ones():
    assert {"atlassian", "jira"} <= set(trackers.get("jira").mcp_hints)
    assert "youtrack" in trackers.get("youtrack").mcp_hints
    cat_hints = {r for s in integrations.servers("trackers", "jira") for r in s["recognise"]}
    assert cat_hints <= set(trackers.get("jira").mcp_hints)


def test_xray_plugin_tools_are_all_classified():
    frozen = (Path(__file__).parent / "fixtures" / "xray_cloud_plugin_tools.txt").read_text().split()
    (s,) = [s for s in integrations.servers("test_management", "xray-cloud") if s["id"] == "xray-cloud-plugin"]
    read, write, other = set(s["read_tools"]), set(s["write_tools"]), set(s["other_write_tools"])
    assert not (read & write) and not (read & other)
    assert read | write | other == set(frozen)
    assert "set_preferences" in other and "set_preferences" not in read


def test_testrail_server_tools_are_all_classified():
    """Frozen from @uarlouski/testrail-mcp-server v3.4.0: every tool is a read, a write or another write."""
    frozen = (Path(__file__).parent / "fixtures" / "testrail_mcp_server_tools.txt").read_text().split()
    (s,) = [s for s in integrations.servers("test_management", "testrail") if s["level"] == "recommended"]
    assert s["id"] == "uarlouski-testrail-mcp-server"
    read, write, other = set(s["read_tools"]), set(s["write_tools"]), set(s["other_write_tools"])
    assert not (read & write) and not (read & other) and not (write & other)
    assert read | write | other == set(frozen)
    assert set(s["tools"].values()) <= set(frozen)
    # evidence goes by file path; the story link and steps are case fields
    assert s["tools"]["attach_evidence"] == "add_attachment" and not s["capabilities"]["attach_evidence"]
    assert s["tools"]["link_requirement"] == "update_case"
    assert s["tools"]["list_projects"] == "query_project" and "query_project" in read
    assert "upload_results_file" not in s["tools"] and "create_plan" not in s["tools"]
    # downloads and output files are not pure reads
    assert {"get_cases", "query_attachment"} <= other


def test_list_projects_may_map_to_a_read_tool_but_writes_may_not(monkeypatch):
    base = {"id": "x", "level": "known", "recognise": ["x"], "install": "x"}
    ok = integrations._server("test_management", "testrail",
                              {**base, "tools": {"list_projects": "get_projects"}, "read_tools": ["get_projects"]})
    assert ok["read_tools"] == ["get_projects"]
    with pytest.raises(Invalid):
        integrations._server("test_management", "testrail",
                             {**base, "tools": {"create_test": "get_projects"}, "read_tools": ["get_projects"]})


def test_read_tools_are_an_allow_list(monkeypatch):
    """The rule the publish gate runs (gate_servers + is_read_tool): a read only when the allow-list says so."""
    monkeypatch.setattr(integrations, "custom", lambda cat: {})
    matched, failed = integrations.gate_servers("plugin_xray-cloud_xray")
    assert [i for i, _r in matched] == ["xray-cloud-plugin"] and not failed
    assert integrations.is_read_tool("mcp__plugin_xray-cloud_xray__get_test", matched)
    assert not integrations.is_read_tool("mcp__plugin_xray-cloud_xray__create_test", matched)
    assert not integrations.is_read_tool("mcp__plugin_xray-cloud_xray__brand_new_tool", matched)
    assert not integrations.is_read_tool("get_test", [])  # no recognised server: nothing is a read
    assert integrations.gate_servers("lucius-mcp")[0][0][0] == "lucius-mcp"
    assert integrations.gate_servers("youtrack")[0] == [] and integrations.gate_servers("atlassian")[0] == []
    # a known (unchecked) server has no reads: all its tools are gated
    for spec in integrations.tools("test_management").values():
        for s in spec["servers"]:
            if s["level"] == "known":
                assert s["read_tools"] == []
    # reads are never pooled: two matched servers must both list the tool
    assert integrations.is_read_tool("get_test", [("a", ["get_test"]), ("b", ["get_test"])])
    assert not integrations.is_read_tool("create_test", [("a", ["get_test"]), ("b", ["create_test"])])


def test_read_tools_validated():
    base = {"id": "a", "level": "known", "recognise": ["a"], "install": "i"}
    with pytest.raises(Invalid):
        integrations._server("test_management", "x", {**base, "tools": {"create_test": "t"}, "write_tools": ["t"],
                                                      "read_tools": ["t"]})
    with pytest.raises(Invalid):
        integrations._server("test_management", "x", {**base, "read_tools": "get_test"})
    with pytest.raises(Invalid):
        integrations._server("test_management", "x", {**base, "unverified": ["create_test"]})


def test_catalog_returns_a_copy():
    integrations.catalog()["test_management"].clear()
    assert integrations.catalog()["test_management"]
    integrations.servers("test_management", "xray-cloud")[0]["read_tools"].append("x")
    assert "x" not in integrations.servers("test_management", "xray-cloud")[0]["read_tools"]


def test_unknown_category_raises():
    with pytest.raises(Invalid):
        integrations.tools("nope")
    with pytest.raises(Invalid):
        integrations.match("nope", [])
    with pytest.raises(Invalid):
        integrations.servers("trackers", "nope")
