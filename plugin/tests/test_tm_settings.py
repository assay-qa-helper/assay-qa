"""The project's test_management setting (Task 6): validation, defaults, `assay project set`, and the setup step text."""
from __future__ import annotations

from pathlib import Path

import pytest

from assay import integrations
from assay.errors import Invalid
from assay.tm import settings

DEFAULTS = {"passed": "final", "failed": "full", "video": "failed"}


def test_defaults_equal_the_writers():
    from assay.tm import results

    assert settings.EVIDENCE_DEFAULT == results.EVIDENCE_DEFAULT == DEFAULTS


def test_valid_setting_fills_evidence_defaults():
    out = settings.validate({"tool": "xray-cloud", "server": "xray-cloud-plugin", "project": "QA",
                             "evidence": {"video": "never"}})
    assert out["evidence"] == {"passed": "final", "failed": "full", "video": "never"}
    assert settings.validate({"tool": "testrail"})["evidence"] == DEFAULTS


@pytest.mark.parametrize("bad", [
    {"tool": "xray"}, {"tool": "Zephyr"}, {"tool": "jira"}, {"tool": "xray-cloud", "server": "nope"}, {"tool": "zephyr", "server": "nope"}, {"server": "xray-cloud-plugin"},
    {"tool": "testrail", "server": "xray-cloud-plugin"}, {"project": ""}, {"folder_root": 3},
    {"evidence": {"passed": "all"}}, {"evidence": {"failed": "steps"}}, {"evidence": {"video": "always"}},
    {"evidence": {"colour": "x"}}, {"statuses": {"pass": ""}}, {"statuses": {"skip": "X"}}, {"statuses": {"fail": 3}},
    {"bogus": 1}, "xray",
])
def test_invalid_settings_refused(bad):
    with pytest.raises(Invalid):
        settings.validate(bad)


def test_complete_requires_tool_server_project():
    with pytest.raises(Invalid):
        settings.validate({"tool": "testrail"}, complete=True)


def test_custom_server_accepted_for_its_tool(qa_home):
    integrations.save_custom("test_management", "xray-cloud", "my-xray", {"list_projects": "get_projects"})
    assert settings.validate({"tool": "xray-cloud", "server": "my-xray"})["server"] == "my-xray"
    with pytest.raises(Invalid):
        settings.validate({"tool": "testrail", "server": "my-xray"})


def test_resolve_none_when_unset():
    assert settings.resolve({}) is None and settings.resolve({"test_management": None}) is None


def _set(run_cli, version, path, value, ok=True):
    out = run_cli("project", "set", "ACME", path, value, "--base-version", version, ok=ok)
    return out["project"]["settings_version"] if ok else version


def test_project_set_validates(run_cli, svc):
    svc.create_project("ACME", "Acme", {})
    v = run_cli("project", "show", "ACME")["project"]["settings_version"]
    v = _set(run_cli, v, "test_management.tool", "testrail")
    _set(run_cli, v, "test_management.server", "xray-cloud-plugin", ok=False)
    _set(run_cli, v, "test_management.evidence.failed", "steps", ok=False)
    _set(run_cli, v, "test_management.tool", "jira", ok=False)
    v = _set(run_cli, v, "test_management.evidence.video", "never")
    shown = run_cli("project", "show", "ACME")["project"]["settings"]["test_management"]
    assert shown == {"tool": "testrail", "evidence": {"video": "never"}}
    v = _set(run_cli, v, "test_management.server", "testrail-official")
    _set(run_cli, v, "test_management.tool", "xray-cloud", ok=False)  # would leave an unknown server
    _set(run_cli, v, "tracker.base_url", "https://x.example")  # other settings are unaffected


def test_project_set_keeps_none_as_text_and_null_clears(run_cli, svc):
    svc.create_project("ACME", "Acme", {})
    v = run_cli("project", "show", "ACME")["project"]["settings_version"]
    v = _set(run_cli, v, "test_management.tool", "xray-cloud")
    v = _set(run_cli, v, "test_management.evidence.passed", "none")
    v = _set(run_cli, v, "test_management.project", "123")
    shown = run_cli("project", "show", "ACME")["project"]["settings"]["test_management"]
    assert shown["evidence"] == {"passed": "none"} and shown["project"] == "123"
    v = _set(run_cli, v, "test_management.project", "null")
    assert "project" not in run_cli("project", "show", "ACME")["project"]["settings"]["test_management"]
    v = _set(run_cli, v, "test_management.statuses", '{"fail": "FAILED_X"}')
    assert settings.resolve(run_cli("project", "show", "ACME")["project"]["settings"])["statuses"] == {"fail": "FAILED_X"}


def _skill() -> str:
    return (Path(__file__).resolve().parent.parent / "skills" / "setup" / "SKILL.md").read_text(encoding="utf-8")


def test_setup_maps_a_known_server_like_other():
    """A detected `known` server (unverified catalog map) is explored and mapped like Other, under its configured
    name; the model checks the name-based proposal against the schemas before the user approves."""
    flat = " ".join(_skill().split())
    for phrase in ("A `recommended` server is used as it is", "A `known` server is recognised but its catalog map is "
                   "not verified", "explore and map it exactly as in step 4", "under its configured name",
                   "check it against the schemas", "Save it only after the user's approval, under the server's "
                   "configured name"):
        assert phrase in flat, phrase


def test_setup_skill_has_test_management_step():
    text = _skill()
    assert "**Test management" in text
    step = text.split("**Test management")[1].split("\n## ")[0]
    for phrase in ("Which test-management tool does your team use?", "Xray (Cloud)", "TestRail", "Allure TestOps", "None",
                   "Other", "assay integrations detect", "recommended", "install", "alternatives",
                   "assay integrations map-other", "approval", "assay integrations save-custom", "--verified",
                   "list_projects", "assay project set KEY test_management.tool", "test_management.server",
                   "test_management.project", "test_management.evidence", "test_management.statuses",
                   "no file upload: results without evidence", "tests ✓ sets ✓ plans ✓ executions ✓ evidence ✓",
                   "path", "file_path", "filepath"):
        assert phrase in step, phrase


def test_setup_other_tool_flow():
    """Other: a tool outside the catalog. The name comes first, then the server mapping saved under that tool, then
    the status names (read from the server when it has a plainly-read status tool, else asked), then the check."""
    flat = " ".join(_skill().split())
    order = ["ask for a short lowercase name for the tool", "assay integrations save-custom --tool <name> --server <server name>",
             "a plainly-read status tool", "otherwise ask the user",
             "`test_management.statuses.pass`, `test_management.statuses.fail` and `test_management.statuses.blocked` "
             "are required"]
    for phrase in order:
        assert phrase in flat, phrase
    assert [flat.index(p) for p in order] == sorted(flat.index(p) for p in order)


def test_setup_reuses_the_projects_other_tool_name():
    flat = " ".join(_skill().split())
    assert ("When the project already has a `test_management.tool` that is not a catalog tool, reuse that name and "
            "its `test_management.server`") in flat
