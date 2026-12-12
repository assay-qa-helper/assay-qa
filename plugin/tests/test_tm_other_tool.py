"""A test-management tool outside the catalog (Qase, Zephyr, TestLink, ...): the user names it at setup and it works in
settings, custom servers and links like a catalog tool. A near-miss of a catalog name is refused, so a typo cannot
start a second, silent set of links."""
from __future__ import annotations

import pytest

from assay import integrations
from assay.errors import Invalid
from assay.models import Step
from assay.tm import settings

STATUSES = {"pass": "Passed", "fail": "Failed", "blocked": "Blocked"}


def test_check_tool_name():
    assert integrations.check_tool_name("qase") == "qase"
    assert integrations.check_tool_name("test-link2") == "test-link2"
    for key in integrations.tools("test_management"):
        assert integrations.check_tool_name(key) == key and integrations.is_catalog_tool(key)
    assert not integrations.is_catalog_tool("qase")
    for bad in ("Qase", "q", "qase tool", "", "2qase", "q" * 41, None):
        with pytest.raises(Invalid):
            integrations.check_tool_name(bad)


@pytest.mark.parametrize("name, suggested", [("xray", "xray-cloud"), ("my-xray", "xray-cloud"),
                                             ("testrail-cloud", "testrail"), ("allure", "allure-testops")])
def test_near_miss_tool_names_are_refused(name, suggested):
    with pytest.raises(Invalid) as err:
        integrations.check_tool_name(name)
    assert suggested in str(err.value)


@pytest.mark.parametrize("tracker", ["jira", "youtrack", "azure"])
def test_a_tracker_is_not_a_test_management_tool(tracker):
    with pytest.raises(Invalid) as err:
        integrations.check_tool_name(tracker)
    assert "tracker" in str(err.value)


def test_save_custom_accepts_other_tool(qa_home):
    entry = integrations.save_custom("test_management", "qase", "qase-mcp", {"create_test": "create_case"})
    assert entry["tool"] == "qase"
    assert integrations.custom("test_management")["qase-mcp"]["tool"] == "qase"
    with pytest.raises(Invalid):
        integrations.save_custom("test_management", "xray", "x-mcp", {"create_test": "create_case"})


def test_settings_accept_other_tool(qa_home):
    integrations.save_custom("test_management", "qase", "qase-mcp", {"create_test": "create_case"})
    integrations.save_custom("test_management", "zephyr", "zephyr-mcp", {"create_test": "create_case"})
    full = {"tool": "qase", "server": "qase-mcp", "project": "DEMO", "statuses": STATUSES}
    assert settings.validate(full, complete=True)["tool"] == "qase"
    without_blocked = {**full, "statuses": {"pass": "Passed", "fail": "Failed"}}
    settings.validate(without_blocked)  # incomplete settings are fine while setup is still filling them in
    with pytest.raises(Invalid) as err:
        settings.validate(without_blocked, complete=True)
    assert "test_management.statuses.blocked" in str(err.value)
    with pytest.raises(Invalid):
        settings.validate({**full, "server": "zephyr-mcp"})  # a server saved for another tool
    # a catalog tool keeps working without statuses
    assert settings.validate({"tool": "testrail", "server": "testrail-official", "project": "P"}, complete=True)


def test_link_tool_must_be_catalog_or_project_tool(svc, project):
    svc.draft_test("ACME", "One", "", [Step("Open", "Opened")], story_ref="ACME-1")
    p = svc.get_project("ACME")
    svc.update_project_settings("ACME", p.settings_version, {**p.settings, "test_management": {"tool": "qase"}})
    assert svc.tm_link("ACME", "qase", "test", "ACME-T1", "Q-1")["tool"] == "qase"
    assert svc.tm_link("ACME", "xray-cloud", "test", "ACME-T1", "QA-1")["tool"] == "xray-cloud"
    with pytest.raises(Invalid) as err:
        svc.tm_link("ACME", "zephyr", "test", "ACME-T1", "Z-1")
    assert "qase" in str(err.value)
