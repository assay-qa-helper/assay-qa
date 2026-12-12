"""The generic results file: for a test-management tool outside the catalog, one entry per test with its tool key,
the tool's status name, a comment and the evidence as file paths (no bytes). The publisher reads it and reports per test
through the server's mapped tools."""
from __future__ import annotations

import json
import re
from pathlib import Path

from assay.tm import results
from test_tm_results import VERDICTS, _project_tm, world  # noqa: F401  (fixture: an execution with all five verdicts)

STATUSES = {"pass": "Passed", "fail": "Failed", "blocked": "Blocked", "not_run": "Untested"}
LIMIT = 25 * 1024 * 1024


def _qase(svc, world, publish=True):
    p = svc.get_project("ACME")
    svc.update_project_settings("ACME", p.settings_version, {**p.settings, "test_management": {"tool": "qase"}})
    if publish:
        for n, v in enumerate(VERDICTS, 100):
            svc.tm_link("ACME", "qase", "test", world["keys"][v], f"Q-{n}", 1)
        svc.tm_link("ACME", "qase", "execution", world["exec"], "R-9")


def _items(svc, world):
    return results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="qase")


def test_generic_structure_and_statuses(svc, world, tmp_path):
    _qase(svc, world)
    out = tmp_path / "g.json"
    res = results.write_generic(_items(svc, world), out, LIMIT, STATUSES, tool="qase")
    assert res["items"] == 5 and res["not_sent"] == [] and res["left_out"] == [] and res["path"] == str(out)
    doc = json.loads(out.read_text())
    assert doc["execution"] == world["exec"] and doc["tool"] == "qase"
    got = {i["verdict"]: i for i in doc["items"]}
    assert {v: got[v]["status"] for v in VERDICTS} == {"pass": "Passed", "fail": "Failed", "blocked": "Blocked",
                                                       "data_issue": "Blocked", "not_run": "Untested"}
    assert got["data_issue"]["comment"].splitlines()[0] == "Assay verdict: data_issue"
    assert "data issue: " in got["data_issue"]["comment"]
    assert got["fail"]["tool_key"] == "Q-101" and got["fail"]["assay_key"] == world["keys"]["fail"]
    assert got["fail"]["version"] == 1


def test_generic_data_issue_has_its_own_status_when_set(svc, world, tmp_path):
    _qase(svc, world)
    res = results.write_generic(_items(svc, world), tmp_path / "g.json", LIMIT, {**STATUSES, "data_issue": "Data"}, tool="qase")
    doc = json.loads(Path(res["path"]).read_text())
    assert next(i for i in doc["items"] if i["verdict"] == "data_issue")["status"] == "Data"


def test_generic_not_run_without_status_not_sent(svc, world, tmp_path):
    _qase(svc, world)
    statuses = {k: v for k, v in STATUSES.items() if k != "not_run"}
    res = results.write_generic(_items(svc, world), tmp_path / "g.json", LIMIT, statuses, tool="qase")
    assert res["items"] == 4
    assert res["not_sent"] == [{"assay_key": world["keys"]["not_run"], "reason": "not run"}]


def test_generic_unpublished_test_not_sent(svc, world, tmp_path):
    _qase(svc, world, publish=False)
    svc.tm_link("ACME", "qase", "test", world["keys"]["pass"], "Q-100", 1)
    res = results.write_generic(_items(svc, world), tmp_path / "g.json", LIMIT, STATUSES, tool="qase")
    doc = json.loads(Path(res["path"]).read_text())
    assert [i["assay_key"] for i in doc["items"]] == [world["keys"]["pass"]]
    assert {n["reason"] for n in res["not_sent"]} == {"test not published"} and len(res["not_sent"]) == 4


def test_generic_evidence_paths_exist_and_over_limit_named(svc, world, tmp_path):
    _qase(svc, world)
    full = results.write_generic(_items(svc, world), tmp_path / "full.json", LIMIT, STATUSES, tool="qase")
    doc = json.loads(Path(full["path"]).read_text())
    paths = [Path(p) for i in doc["items"] for p in i["evidence"]]
    assert paths and all(p.is_absolute() and p.is_file() for p in paths)
    res = results.write_generic(_items(svc, world), tmp_path / "g.json", 9000, STATUSES, tool="qase")
    assert res["left_out"] and all(l["kind"] == "video" for l in res["left_out"])
    doc = json.loads((tmp_path / "g.json").read_text())
    assert sum(Path(p).stat().st_size for i in doc["items"] for p in i["evidence"]) <= 9000
    assert any("left out (size): video 3 KB" in i["comment"] for i in doc["items"])
    assert not any(re.search(r"#\d", i["comment"]) for i in doc["items"])


def test_generic_needs_statuses(run_cli, svc, world, tmp_path):
    _qase(svc, world)
    res = run_cli("tm", "results", "--execution", world["exec"], "--format", "generic", "--out", tmp_path / "g.json",
                  ok=False)
    assert "test_management.statuses" in json.dumps(res)


def test_generic_needs_a_project_tool(run_cli, svc, world, tmp_path):
    res = run_cli("tm", "results", "--execution", world["exec"], "--format", "generic", "--out", tmp_path / "g.json",
                  ok=False)
    assert "test_management.tool" in json.dumps(res)


def test_cli_generic_uses_project_tool(run_cli, svc, world, tmp_path, qa_home):
    from assay import integrations

    _qase(svc, world)
    integrations.save_custom("test_management", "qase", "qase-mcp", {"report_results": "add_result"})
    _project_tm(run_cli, server="qase-mcp", project="DEMO", statuses__pass="Passed", statuses__fail="Failed",
                statuses__blocked="Blocked")
    out = tmp_path / "g.json"
    run_cli("tm", "results", "--execution", world["exec"], "--format", "generic", "--out", out)
    doc = json.loads(out.read_text())
    assert doc["tool"] == "qase" and {i["tool_key"] for i in doc["items"]} == {"Q-100", "Q-101", "Q-102", "Q-103"}
