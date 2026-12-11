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


def test_unknown_category_raises():
    with pytest.raises(Invalid):
        integrations.tools("nope")
    with pytest.raises(Invalid):
        integrations.match("nope", [])
    with pytest.raises(Invalid):
        integrations.servers("trackers", "nope")
