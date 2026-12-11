"""Results files for Xray JSON, TestRail and Allure (Task 4): statuses per verdict, evidence per policy and size limit."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

import pytest

from assay.models import Step
from assay.tm import results

ENVS = {"environments": {"staging": "https://staging.app.local"}}
VERDICTS = ["pass", "fail", "blocked", "data_issue", "not_run"]


def _file(tmp_path, name, data: bytes) -> Path:
    f = tmp_path / "src" / name
    f.parent.mkdir(exist_ok=True)
    f.write_bytes(data)
    return f


@pytest.fixture
def world(svc, tmp_path):
    svc.create_project("ACME", "Acme Notes", ENVS)
    keys = []
    for i, v in enumerate(VERDICTS):
        t = svc.draft_test("ACME", f"Test {v}", "", [Step("Share", "Shared")], story_ref="ACME-1")
        svc.approve_test(t.key, 1)
        keys.append(t.key)
    e = svc.start_execution("ACME", keys, "staging", title="Smoke")["execution"]
    svc.approve_gate(e.key, "execution")
    runs = {}
    for key, v in zip(keys, VERDICTS):
        if v == "not_run":
            continue
        r = svc.start_run(key, 1, "staging", method="manual", execution=e.key)
        runs[v] = r
        svc.add_evidence(r.id, _file(tmp_path, f"{v}-1.png", b"\x89PNG-one-" + v.encode()), "first", 1, "screenshot")
        svc.add_evidence(r.id, _file(tmp_path, f"{v}-2.png", b"\x89PNG-two-" + v.encode() * 3), "final", 1, "screenshot")
        if v == "pass":
            svc.record_step(r.id, 1, "passed", "ok")
            svc.finish_run(r.id, "ok", "pass")
            continue
        svc.add_evidence(r.id, _file(tmp_path, f"{v}.webm", b"V" * 3000), "video", None, "video")
        svc.add_evidence(r.id, _file(tmp_path, f"{v}-console.txt", b"error: boom"), "console", None, "console")
        if v == "data_issue":
            svc.record_step(r.id, 1, "data_issue", "no such notebook", "notebook Q3 does not exist")
            svc.finish_run(r.id, "data missing", "data_issue")
        elif v == "fail":
            svc.record_step(r.id, 1, "assertion_failed", "toast missing", "expected toast")
            svc.finish_run(r.id, "broken", "fail", ["Toast missing, see issue #123"])
        else:
            svc.record_step(r.id, 1, "blocked", "login down", "cannot log in")
            svc.finish_run(r.id, "stuck", "blocked", ["Login is down"])
    return {"exec": e.key, "keys": dict(zip(VERDICTS, keys)), "runs": runs}


def _publish(svc, world, tool, version=1, execution=True):
    for n, key in enumerate(world["keys"].values(), 100):
        svc.tm_link("ACME", tool, "test", key, f"QA-{n}" if tool == "xray-cloud" else f"C{n}", version)
    if execution:
        svc.tm_link("ACME", tool, "execution", world["exec"], "QA-900")


def _key_for(world, v):
    n = 100 + VERDICTS.index(v)
    return f"QA-{n}"


def test_policy_default():
    assert results.EVIDENCE_DEFAULT == {"passed": "final", "failed": "full", "video": "failed"}


def test_collect_final_verdict_and_evidence_materialised(svc, world, qa_home):
    _publish(svc, world, "xray-cloud")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    assert [i.verdict for i in items] == VERDICTS
    assert items[0].tool_key == "QA-100" and items[0].published_version == 1 and items[0].version == 1
    root = qa_home / "tmp" / "tm" / world["exec"]
    for i in items:
        for ev in i.evidence:
            assert ev.path.is_file() and root in ev.path.parents
    assert items[4].evidence == []


def test_test_failed_gets_full_evidence_passed_final_only(svc, world):
    _publish(svc, world, "xray-cloud")
    items = {i.verdict: i for i in results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)}
    assert [e.kind for e in items["pass"].evidence] == ["screenshot"]  # the final one only, no video
    assert items["pass"].evidence[0].name.endswith(".png") and items["pass"].evidence[0].path.read_bytes().startswith(b"\x89PNG-two-")
    kinds = sorted(e.kind for e in items["fail"].evidence)
    assert kinds == ["console", "screenshot", "screenshot", "video"]
    # the video policy "none" drops the video even for a failure
    again = {i.verdict: i for i in results.collect(svc, world["exec"], {**results.EVIDENCE_DEFAULT, "video": "none"})}
    assert "video" not in [e.kind for e in again["fail"].evidence]


def test_evidence_paths_exist_and_bytes_match_sha(svc, world):
    _publish(svc, world, "xray-cloud")
    for i in results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT):
        for ev in i.evidence:
            assert hashlib.sha256(ev.path.read_bytes()).hexdigest() == ev.sha256


def test_xray_structure_and_statuses(svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    out = tmp_path / "xray.json"
    res = results.write_xray_json(items, out, 25 * 1024 * 1024)
    assert res == {"path": str(out), "left_out": [], "items": 5, "not_sent": []}
    doc = json.loads(out.read_text())
    assert doc["testExecutionKey"] == "QA-900"
    assert world["exec"] in doc["info"]["summary"]
    status = {t["testKey"]: t["status"] for t in doc["tests"]}
    assert [status[_key_for(world, v)] for v in VERDICTS] == ["PASSED", "FAILED", "ABORTED", "ABORTED", "TODO"]
    tests = {t["testKey"]: t for t in doc["tests"]}
    assert tests["QA-103"]["comment"].splitlines()[0] == "Assay verdict: data_issue"
    assert "data issue: notebook Q3 does not exist" in tests["QA-103"]["comment"]
    assert tests["QA-102"]["comment"].splitlines()[0] == "Assay verdict: blocked"
    assert "Assay test " + world["keys"]["pass"] + " v1 · execution " + world["exec"] in tests["QA-100"]["comment"]
    ev = tests["QA-101"]["evidence"]
    assert {e["contentType"] for e in ev} >= {"image/png", "video/webm"}
    assert all(set(e) == {"data", "filename", "contentType"} for e in ev)
    video = next(e for e in ev if e["contentType"] == "video/webm")
    assert base64.b64decode(video["data"]) == b"V" * 3000
    assert len(tests["QA-100"]["evidence"]) == 1


def test_xray_without_execution_link_or_test_link(svc, world, tmp_path):
    _publish(svc, world, "xray-cloud", execution=False)
    svc.tm_link("ACME", "xray-cloud", "test", world["keys"]["fail"], "QA-101")  # keep
    with svc.db.connect() as conn:
        blocked = "select id from tm_links where item_id = (select id from tests where key = %s)"
        conn.execute(f"delete from tm_link_versions where link_id in ({blocked})", (world["keys"]["blocked"],))
        conn.execute(f"delete from tm_links where id in ({blocked})", (world["keys"]["blocked"],))
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    out = tmp_path / "x.json"
    res = results.write_xray_json(items, out, 25 * 1024 * 1024)
    doc = json.loads(out.read_text())
    assert "testExecutionKey" not in doc
    assert res["items"] == 4 and len(doc["tests"]) == 4
    assert res["not_sent"] == [{"test_key": world["keys"]["blocked"], "reason": "test not published"}]


def test_xray_status_override(svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    out = tmp_path / "x.json"
    results.write_xray_json(items, out, 25 * 1024 * 1024, statuses={"blocked": "BLOCKED"})
    status = {t["testKey"]: t["status"] for t in json.loads(out.read_text())["tests"]}
    assert status["QA-102"] == "BLOCKED" and status["QA-103"] == "ABORTED"


def test_testrail_structure_and_statuses(svc, world, tmp_path):
    _publish(svc, world, "testrail")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="testrail")
    out = tmp_path / "tr.json"
    res = results.write_testrail(items, out, 25 * 1024 * 1024)
    assert res["items"] == 4 and res["left_out"] == []
    assert res["not_sent"] == [{"test_key": world["keys"]["not_run"], "reason": "not run"}]
    doc = json.loads(out.read_text())
    got = {r["case_id"]: r for r in doc["results"]}
    assert [got[100 + n]["status"] for n in range(4)] == ["passed", "failed", "blocked", "blocked"]
    assert got[103]["comment"].splitlines()[0] == "Assay verdict: data_issue"
    paths = [Path(a["path"]) for a in doc["attachments"]]
    assert paths and all(p.is_file() for p in paths)
    assert {a["case_id"] for a in doc["attachments"]} <= set(got)


def test_allure_structure_and_statuses(svc, world, tmp_path):
    _publish(svc, world, "allure-testops")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="allure-testops")
    out = tmp_path / "allure-results"
    res = results.write_allure(items, out, 25 * 1024 * 1024)
    assert res["items"] == 5 and res["path"] == str(out) and res["left_out"] == []
    docs = [json.loads(p.read_text()) for p in sorted(out.glob("*-result.json"))]
    assert len(docs) == 5
    got = {d["name"]: d for d in docs}
    assert {got[f"Test {v}"]["status"] for v in VERDICTS} == {"passed", "failed", "skipped"}
    assert got["Test pass"]["status"] == "passed" and got["Test fail"]["status"] == "failed"
    assert all(got[f"Test {v}"]["status"] == "skipped" for v in ("blocked", "data_issue", "not_run"))
    assert got["Test blocked"]["statusDetails"]["message"].splitlines()[0] == "Assay verdict: blocked"
    assert got["Test fail"]["steps"] and got["Test fail"]["steps"][0]["name"] == "Share"
    atts = got["Test fail"]["attachments"] + [a for s in got["Test fail"]["steps"] for a in s.get("attachments", [])]
    assert atts and all((out / a["source"]).is_file() for a in atts)
    assert any(l["name"] == "ALLURE_ID" for l in got["Test fail"]["labels"])


def test_allure_includes_unpublished_test(svc, world, tmp_path):
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="allure-testops")
    out = tmp_path / "ar"
    res = results.write_allure(items, out, 25 * 1024 * 1024)
    assert res["items"] == 5 and res["not_sent"] == []
    doc = json.loads(next(out.glob("*-result.json")).read_text())
    assert not any(l["name"] == "ALLURE_ID" for l in doc["labels"])


def test_allure_replaces_stale_results_in_its_directory(svc, world, tmp_path):
    """Results and attachments left by an earlier write (another execution) are removed, never uploaded again."""
    out = tmp_path / "ar"
    out.mkdir()
    (out / "0000-stale-result.json").write_text("{}")
    (out / "0000-stale-1234-attachment.png").write_bytes(b"old")
    (out / "0000-container.json").write_text("{}")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="allure-testops")
    results.write_allure(items, out, 25 * 1024 * 1024)
    names = {p.name for p in out.iterdir()}
    assert not names & {"0000-stale-result.json", "0000-stale-1234-attachment.png", "0000-container.json"}
    assert len([n for n in names if n.endswith("-result.json")]) == 5


def test_allure_refuses_a_directory_holding_other_files(svc, world, tmp_path):
    from assay.errors import Invalid

    out = tmp_path / "mine"
    out.mkdir()
    (out / "notes.txt").write_text("keep me")
    (out / "0000-stale-result.json").write_text("{}")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="allure-testops")
    with pytest.raises(Invalid, match="empty"):
        results.write_allure(items, out, 25 * 1024 * 1024)
    assert {p.name for p in out.iterdir()} == {"notes.txt", "0000-stale-result.json"}  # nothing touched


def test_allure_empties_its_own_directory_under_assay_tmp(svc, world, qa_home):
    from assay import paths

    out = paths.tmp_dir() / "tm" / "allure-out"
    (out / "sub").mkdir(parents=True)
    (out / "sub" / "old.png").write_bytes(b"old")
    (out / "leftover.txt").write_text("x")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="allure-testops")
    results.write_allure(items, out, 25 * 1024 * 1024)
    names = {p.name for p in out.iterdir()}
    assert "sub" not in names and "leftover.txt" not in names
    assert len([n for n in names if n.endswith("-result.json")]) == 5


def test_over_limit_evidence_named_in_comment(svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    out = tmp_path / "x.json"
    full = len(json.dumps(json.loads(_write(items, tmp_path / "full.json")), indent=2))
    limit = full - 3000  # the video is the largest: dropping it is enough
    res = results.write_xray_json(items, out, limit)
    assert out.stat().st_size <= limit
    assert res["left_out"] and all(l["kind"] == "video" for l in res["left_out"])
    doc = json.loads(out.read_text())
    failed = next(t for t in doc["tests"] if t["testKey"] == "QA-101")
    assert "left out (size): video 3 KB" in failed["comment"]
    assert "video/webm" not in {e["contentType"] for e in failed["evidence"]}
    assert any(e["contentType"] == "image/png" for e in failed["evidence"])  # smaller evidence stays


def _write(items, path):
    results.write_xray_json(items, path, 25 * 1024 * 1024)
    return path.read_text()


def test_over_limit_testrail_and_allure_attachment_bytes(svc, world, tmp_path):
    _publish(svc, world, "testrail")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="testrail")
    res = results.write_testrail(items, tmp_path / "tr.json", 9000)
    assert res["left_out"] and all(l["kind"] == "video" for l in res["left_out"])
    doc = json.loads((tmp_path / "tr.json").read_text())
    assert sum(Path(a["path"]).stat().st_size for a in doc["attachments"]) <= 9000
    assert any("left out (size): video 3 KB" in r["comment"] for r in doc["results"])
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT, tool="allure-testops")
    res = results.write_allure(items, tmp_path / "ar", 9000)
    assert res["left_out"]
    assert sum(p.stat().st_size for p in (tmp_path / "ar").iterdir() if "attachment" in p.name) <= 9000


def test_version_mismatch_comment(svc, world, tmp_path):
    _publish(svc, world, "xray-cloud", version=1)
    svc.tm_link("ACME", "xray-cloud", "test", world["keys"]["pass"], "QA-100", 3)  # the tool holds a newer version
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    out = tmp_path / "x.json"
    results.write_xray_json(items, out, 25 * 1024 * 1024)
    doc = json.loads(out.read_text())
    assert "Assay ran version 1 of this test; the tool holds version 3" in doc["tests"][0]["comment"]
    # same version: no mismatch line
    assert sum("the tool holds" in t["comment"] for t in doc["tests"]) == 1


def test_no_hash_digit_in_comments(svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    items = results.collect(svc, world["exec"], results.EVIDENCE_DEFAULT)
    out = tmp_path / "x.json"
    results.write_xray_json(items, out, 25 * 1024 * 1024)
    doc = json.loads(out.read_text())
    fail = next(t for t in doc["tests"] if t["testKey"] == "QA-101")
    assert "see issue 123" in fail["comment"]  # the run's observation said "#123"
    for t in doc["tests"]:
        assert not re.search(r"#\d", t["comment"])
    assert results._clean("see issue #123 and #4") == "see issue 123 and 4"


def test_cli_results(run_cli, svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    out = tmp_path / "cli.json"
    res = run_cli("tm", "results", "--execution", world["exec"], "--format", "xray-json", "--out", out)
    assert res["path"] == str(out) and res["items"] == 5
    assert len(json.loads(out.read_text())["tests"]) == 5
    res = run_cli("tm", "results", "--execution", world["exec"], "--format", "testrail", "--out", tmp_path / "t.json")
    assert res["items"] == 0 and len(res["not_sent"]) == 5  # nothing linked for testrail
    run_cli("tm", "results", "--execution", world["exec"], "--format", "allure", "--out", tmp_path / "al",
            "--limit-mb", 1)
    assert len(list((tmp_path / "al").glob("*-result.json"))) == 5


def _kinds(svc, world, **policy):
    items = results.collect(svc, world["exec"], {**results.EVIDENCE_DEFAULT, **policy})
    return {i.verdict: sorted(e.kind for e in i.evidence) for i in items}


def test_setting_vocabulary_steps_screenshots_never(svc, world):
    _publish(svc, world, "xray-cloud")
    assert _kinds(svc, world, passed="steps")["pass"] == ["screenshot", "screenshot"]  # every step screenshot
    assert _kinds(svc, world, passed="none")["pass"] == []
    shots = _kinds(svc, world, failed="screenshots")["fail"]
    assert shots == ["screenshot", "screenshot", "video"]  # no console or snapshot; video still per its own policy
    assert _kinds(svc, world, failed="screenshots", video="never")["fail"] == ["screenshot", "screenshot"]
    assert "video" not in _kinds(svc, world, video="never")["fail"]
    assert _kinds(svc, world, failed="none")["fail"] == []  # nothing is published for the item


def _project_tm(run_cli, **tm):
    v = run_cli("project", "show", "ACME")["project"]["settings_version"]
    for path, value in tm.items():
        v = run_cli("project", "set", "ACME", "test_management." + path.replace("__", "."), value,
                    "--base-version", v)["project"]["settings_version"]


def test_cli_results_uses_project_setting(run_cli, svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    _project_tm(run_cli, tool="xray-cloud", server="xray-cloud-plugin", project="QA", evidence__passed="none",
                statuses__blocked="BLOCKED")
    out = tmp_path / "set.json"
    run_cli("tm", "results", "--execution", world["exec"], "--format", "xray-json", "--out", out)
    tests = {t["testKey"]: t for t in json.loads(out.read_text())["tests"]}
    assert tests["QA-100"]["evidence"] == []  # passed: none
    assert tests["QA-102"]["status"] == "BLOCKED"


def test_cli_results_format_must_match_project_tool(run_cli, svc, world, tmp_path):
    _publish(svc, world, "xray-cloud")
    _project_tm(run_cli, tool="testrail")
    res = run_cli("tm", "results", "--execution", world["exec"], "--format", "xray-json", "--out", tmp_path / "x.json",
                  ok=False)
    assert "testrail" in json.dumps(res)
