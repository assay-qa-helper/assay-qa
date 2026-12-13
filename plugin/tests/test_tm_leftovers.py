"""Leftovers from the Other-tool review: setup check warns about missing statuses, one not_sent shape, the execution's
tool key in the generic file, no evidence notes when evidence is off, and testops/tcm refused as Other names."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from assay import integrations
from assay.errors import Invalid
from assay.tm import results
from test_tm_results import VERDICTS, world  # noqa: F401
from test_tm_results_generic import STATUSES, _qase

LIMIT = 25 * 1024 * 1024


def test_status_line_warns_about_missing_statuses_for_an_other_tool(qa_home, monkeypatch):
    from assay import plugin_config

    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("qase-mcp", "npx qase-mcp")])
    integrations.save_custom("test_management", "qase", "qase-mcp", {"create_test": "create_case"})
    line = integrations.status_line({"tool": "qase", "server": "qase-mcp", "statuses": {"pass": "Passed"}})
    assert "statuses missing: fail, blocked" in line and "/assay:setup test-management" in line
    full = integrations.status_line({"tool": "qase", "server": "qase-mcp", "statuses": STATUSES})
    assert "missing" not in full
    assert "missing" not in integrations.status_line({"tool": "testrail"})  # catalog tools know their statuses


def test_generic_not_sent_uses_test_key_like_the_other_writers(svc, world, tmp_path):
    _qase(svc, world, publish=False)
    res = results.write_generic(results.collect(svc, world["exec"], tool="qase"), tmp_path / "g.json", LIMIT,
                                STATUSES, tool="qase")
    assert res["not_sent"] and all(set(n) == {"test_key", "reason"} for n in res["not_sent"])


def test_generic_names_the_tools_execution(svc, world, tmp_path):
    _qase(svc, world)
    res = results.write_generic(results.collect(svc, world["exec"], tool="qase"), tmp_path / "g.json", LIMIT,
                                STATUSES, tool="qase")
    assert json.loads(Path(res["path"]).read_text())["execution_tool_key"] == "R-9"


def test_no_evidence_flag_sends_statuses_only(run_cli, svc, world, tmp_path, qa_home):
    from test_tm_results import _project_tm

    _qase(svc, world)
    integrations.save_custom("test_management", "qase", "qase-mcp", {"report_results": "add_result"})
    _project_tm(run_cli, server="qase-mcp", project="DEMO", statuses__pass="Passed", statuses__fail="Failed",
                statuses__blocked="Blocked")
    out = tmp_path / "g.json"
    res = run_cli("tm", "results", "--execution", world["exec"], "--format", "generic", "--out", out,
                  "--limit-mb", "0.001", "--no-evidence")
    doc = json.loads(out.read_text())
    assert all(i["evidence"] == [] for i in doc["items"])
    assert res["left_out"] == [] and not any("left out" in i["comment"] for i in doc["items"])


@pytest.mark.parametrize("name", ["testops", "my-testops", "tcm", "allure-tcm"])
def test_allure_testops_near_misses_are_refused(name):
    with pytest.raises(Invalid) as err:
        integrations.check_tool_name(name)
    assert "allure-testops" in str(err.value)


def test_publisher_uses_no_evidence_when_statuses_only():
    root = Path(__file__).resolve().parent.parent / "skills" / "test-publisher"
    for text in ((root / "SKILL.md").read_text(), (root / "references" / "other.md").read_text()):
        assert "--no-evidence" in " ".join(text.split())
