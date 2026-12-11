"""Test-management links (0036): which tool key an Assay test, set, plan or execution maps to, and the history of the
test versions published."""
from __future__ import annotations

import pytest

from assay.bundle.backup import backup
from assay.bundle.restore import restore
from assay.errors import Invalid
from test_restore import db_b_uri, svc_b  # noqa: F401  (fixtures: a second, empty database)


def test_link_and_list(svc, project):
    link = svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=1)
    assert link["tool"] == "xray" and link["kind"] == "test"
    assert link["assay_key"] == "ACME-T1" and link["tool_key"] == "QA-101"
    assert [v["version"] for v in link["versions"]] == [1]
    svc.tm_link("ACME", "xray", "set", "ACME-S1", "QA-200")
    svc.tm_link("ACME", "testrail", "test", "ACME-T1", "C55")
    assert len(svc.tm_links("ACME")) == 3
    assert [l["tool_key"] for l in svc.tm_links("ACME", tool="xray", kind="test")] == ["QA-101"]
    assert [l["tool_key"] for l in svc.tm_links("ACME", assay_key="ACME-T1")] == ["QA-101", "C55"]
    assert svc.tm_links("ACME", kind="plan") == []
    assert svc.tm_links("ACME", tool="xray", kind="set")[0]["versions"] == []


def test_republish_updates_not_duplicates(svc, project):
    first = svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=1)
    again = svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-999")
    assert again["id"] == first["id"] and again["tool_key"] == "QA-999"
    assert again["updated_at"] >= first["updated_at"] and again["created_at"] == first["created_at"]
    assert [l["tool_key"] for l in svc.tm_links("ACME")] == ["QA-999"]
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) n from tm_links").fetchone()["n"] == 1


def test_version_history_kept(svc, project):
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=1)
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=2)
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101")  # no version: history unchanged
    [link] = svc.tm_links("ACME")
    assert [v["version"] for v in link["versions"]] == [1, 2]
    # the same version published again refreshes its published_at; it is still one row
    before = link["versions"][0]["published_at"]
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=1)
    [link] = svc.tm_links("ACME")
    assert [v["version"] for v in link["versions"]] == [1, 2]
    assert link["versions"][0]["published_at"] >= before


def test_validation(svc, project):
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray", "story", "ACME-T1", "QA-1")
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray", "test", "ACME-T1", " ")
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "", "test", "ACME-T1", "QA-1")
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray", "set", "ACME-S1", "QA-1", version=1)  # only tests have versions
    with pytest.raises(Invalid):
        svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-1", version=0)
    with pytest.raises(Invalid):
        svc.tm_links("ACME", kind="story")


def test_archived_project_refuses_writes(svc, project):
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=1)
    svc.archive_project("ACME", "done")
    with pytest.raises(Invalid, match="is archived"):
        svc.tm_link("ACME", "xray", "test", "ACME-T2", "QA-102")
    with pytest.raises(Invalid, match="is archived"):
        svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=2)
    assert [l["tool_key"] for l in svc.tm_links("ACME")] == ["QA-101"]  # reads still work


def test_backup_restore_round_trips_links(svc, svc_b, project, tmp_path):  # noqa: F811
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=1)
    svc.tm_link("ACME", "xray", "test", "ACME-T1", "QA-101", version=2)
    svc.tm_link("ACME", "testrail", "plan", "ACME-P1", "R7")
    out = tmp_path / "acme.assay"
    manifest = backup(svc, out, ["ACME"], False)
    assert manifest["counts"]["tm_links"] == 2 and manifest["counts"]["tm_link_versions"] == 2
    restore(svc_b, out)

    def shape(s):
        return [(l["tool"], l["kind"], l["assay_key"], l["tool_key"], [v["version"] for v in l["versions"]])
                for l in s.tm_links("ACME")]

    assert shape(svc_b) == shape(svc) and len(shape(svc_b)) == 2


def test_tm_cli(run_cli, svc, project):
    out = run_cli("tm", "link", "--project", "ACME", "--tool", "xray", "--kind", "test", "--assay", "ACME-T1",
                  "--tool-key", "QA-101", "--version", "2")
    assert out["link"]["tool_key"] == "QA-101" and [v["version"] for v in out["link"]["versions"]] == [2]
    out = run_cli("tm", "link", "--project", "ACME", "--tool", "testrail", "--kind", "set", "--assay", "ACME-S1",
                  "--tool-key", "R9")
    assert out["link"]["versions"] == []
    run_cli("tm", "link", "--project", "ACME", "--tool", "xray", "--kind", "set", "--assay", "ACME-S1",
            "--tool-key", "QA-5")
    assert len(run_cli("tm", "links", "--project", "ACME")["links"]) == 3
    got = run_cli("tm", "links", "--project", "ACME", "--tool", "xray")["links"]
    assert sorted(l["tool_key"] for l in got) == ["QA-101", "QA-5"]
    got = run_cli("tm", "links", "--project", "ACME", "--kind", "set")["links"]
    assert sorted(l["tool_key"] for l in got) == ["QA-5", "R9"]
    got = run_cli("tm", "links", "--project", "ACME", "--assay", "ACME-T1")["links"]
    assert [l["tool_key"] for l in got] == ["QA-101"]
    run_cli("tm", "link", "--project", "ACME", "--tool", "xray", "--kind", "set", "--assay", "S", "--tool-key", "K",
            "--version", "1", ok=False)
