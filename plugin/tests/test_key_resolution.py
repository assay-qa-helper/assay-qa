import ast
import re
from pathlib import Path

import pytest

from assay.errors import Invalid, NotFound
from assay.models import Step
from assay.ui import api, queries
from test_registry import _row

STEPS = [Step("Open a notebook", "It opens")]
ASSAY = Path(__file__).resolve().parent.parent / "assay"


def _pid(conn, key):
    return conn.execute("select id from projects where key = %s", (key,)).fetchone()["id"]


def _alias(conn, pid, old, new, kind="test"):
    _row(conn, "key_aliases", project_id=pid, kind=kind, old_key=old, new_key=new)


def test_exact_key_wins_over_alias(svc, project, db):
    t1 = svc.draft_test("ACME", "One", "", STEPS)
    t2 = svc.draft_test("ACME", "Two", "", STEPS)
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), t1.key, t2.key)
        row = svc._resolve_key(conn, "test", t1.key)
    assert row["key"] == t1.key and svc.alias_hits == []


def test_alias_resolves_and_reports(svc, project, db, run_cli):
    svc.create_project("SHOP", "Shop", {})
    t = svc.draft_test("ACME", "One", "", STEPS)
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), "SHOP-T3", t.key)
    assert svc.approve_test("SHOP-T3", 1).key == t.key
    assert svc.alias_hits == [("SHOP-T3", t.key)]
    out = run_cli("test", "approve", "SHOP-T3", "--version", 1)
    assert out["notices"] == [f"SHOP-T3 is now {t.key}"]
    assert "notices" not in run_cli("test", "show", t.key)


def test_ambiguous_exact_key_refused(svc, project, db):
    svc.create_project("OTHER", "Other", {})
    with db.connect() as conn:
        for p in ("ACME", "OTHER"):
            _row(conn, "tests", project_id=_pid(conn, p), key="X-1", origin="story")
        with pytest.raises(Invalid, match="ambiguous"):
            svc._resolve_key(conn, "test", "X-1")
        assert svc._resolve_key(conn, "test", "X-1", _pid(conn, "OTHER"))["key"] == "X-1"


def test_ambiguous_alias_refused_and_project_scopes_it(svc, project, db):
    svc.create_project("OTHER", "Other", {})
    a = svc.draft_test("ACME", "One", "", STEPS)
    b = svc.draft_test("OTHER", "One", "", STEPS)
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), "OLD-1", a.key)
        _alias(conn, _pid(conn, "OTHER"), "OLD-1", b.key)
        with pytest.raises(Invalid, match="ambiguous"):
            svc._resolve_key(conn, "test", "OLD-1")
        assert svc._resolve_key(conn, "test", "OLD-1", _pid(conn, "OTHER"))["key"] == b.key


def test_unknown_key_not_found(svc, project, db):
    with db.connect() as conn:
        with pytest.raises(NotFound):
            svc._resolve_key(conn, "test", "NOPE-1")


_KEY_EQ = re.compile(
    r"\b(\w+\.)?key\s*(?:=\s*(?:%s|%\(\w+\)s|any\s*\(\s*(?:%s|%\(\w+\)s))|in\s*\()", re.IGNORECASE)


def test_no_unscoped_key_sql():
    """Every SQL literal comparing a row key to a parameter names a project, or is a projects/key_aliases lookup."""
    hits = []
    for path in sorted(ASSAY.rglob("*.py")):
        if path.name == "base.py" and path.parent.name == "service":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            s = node.value
            comparisons = [m.group(1) or "" for m in _KEY_EQ.finditer(s)]
            # projects lookups (alias `p`, or a bare key on the projects table) are not row-key lookups
            comparisons = [c for c in comparisons if c != "p." and not (
                c == "" and re.search(r"\bfrom\s+projects\b|\bkey_aliases\b", s))]
            if not comparisons:
                continue
            # scoped: the literal compares a project_id, or the project's key / project_key
            if re.search(r"\bproject_id\s*=|\bproject_key\s*=|\bp\.key\s*=", s, re.IGNORECASE):
                continue
            hits.append(f"{path.relative_to(ASSAY.parent)}:{node.lineno}: {' '.join(s.split())[:90]}")
    assert hits == [], "unscoped key lookups:\n" + "\n".join(hits)


def test_ui_test_page_by_alias_redirects(svc, project, db):
    t = svc.draft_test("ACME", "One", "", STEPS)
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), "OLD-T1", t.key)
        assert queries.resolve_key(conn, "test", "OLD-T1")["key"] == t.key
    assert api._test_detail(svc, "OLD-T1") == {"redirect": t.key, "project": "ACME"}
    assert api._test_detail(svc, t.key)["test"]["key"] == t.key


def test_plain_output_sends_alias_notice_to_stderr(svc, project, db, run_cli, monkeypatch, capsys):
    from assay import cli
    from assay.cli import _common

    t = svc.draft_test("ACME", "One", "", STEPS)
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), "OLD-T1", t.key)
    run_cli("test", "show", t.key)  # loads the command groups and sets up the config
    cmd = cli._REGISTRY[("test", "show")]
    monkeypatch.setattr(cmd, "handler", lambda args: _plain_show(_common.backend()))
    assert cli.main(["test", "show", "OLD-T1"]) == 0
    out = capsys.readouterr()
    assert out.out == "shown\n" and "OLD-T1 is now " + t.key in out.err


def _plain_show(backend):
    backend.get_test("OLD-T1")
    return {"_plain": "shown"}


def test_ui_handle_does_not_accumulate_alias_hits(svc):
    svc.alias_hits.append(("A", "B"))
    api.handle(lambda: svc, "GET", "/api/projects", "", None)
    assert svc.alias_hits == []


def _archived_shop_with_live_alias(svc, db):
    svc.create_project("SHOP", "Shop", {})
    old = svc.draft_test("SHOP", "Stale", "", STEPS)
    new = svc.draft_test("ACME", "One", "", STEPS)
    svc.archive_project("SHOP", "merged")
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), old.key, new.key)
    return old, new


def test_live_alias_beats_archived_exact(svc, project, db, run_cli):
    from assay.service.base import resolve_key_row
    old, new = _archived_shop_with_live_alias(svc, db)
    with db.connect() as conn:
        row, via_alias = resolve_key_row(conn, "test", old.key)
        assert via_alias and row["key"] == new.key
        assert queries.alias_redirect(conn, "test", old.key) == {"redirect": new.key, "project": "ACME"}
    assert svc.get_test(old.key).key == new.key
    assert svc.alias_hits == [(old.key, new.key)]
    assert run_cli("test", "show", old.key)["notices"] == [f"{old.key} is now {new.key}"]


def test_archived_exact_only_still_resolves(svc, project, db):
    from assay.service.base import resolve_key_row
    svc.create_project("SHOP", "Shop", {})
    old = svc.draft_test("SHOP", "Stale", "", STEPS)
    svc.archive_project("SHOP", "merged")
    with db.connect() as conn:
        row, via_alias = resolve_key_row(conn, "test", old.key)
    assert row["key"] == old.key and not via_alias


def test_two_live_exacts_ambiguous_even_with_archived_third(svc, project, db):
    from assay.service.base import resolve_key_row
    svc.create_project("OTHER", "Other", {})
    svc.create_project("OLDP", "Old", {})
    with db.connect() as conn:
        for p in ("ACME", "OTHER", "OLDP"):
            _row(conn, "tests", project_id=_pid(conn, p), key="X-1", origin="story")
    svc.archive_project("OLDP", "gone")
    with db.connect() as conn:
        with pytest.raises(Invalid, match="ambiguous"):
            resolve_key_row(conn, "test", "X-1")


# ---- Phase 6.1: old keys in the UI, the area filters and artifacts ------------------------------------------------


def _aliased(svc, db, kind, old, new):
    with db.connect() as conn:
        _alias(conn, _pid(conn, "ACME"), old, new, kind=kind)


def _get(svc, path):
    return api.handle(lambda: svc, "GET", path, "", None)


def test_ui_pages_redirect_old_keys_with_their_project(svc, project, db):
    svc.create_project("SHOP", "Shop", {})
    t = svc.draft_test("ACME", "One", "", STEPS)
    area = svc.propose_area("ACME", "Checkout")
    s = svc.create_set("ACME", "Smoke")
    p = svc.create_plan("ACME", "Release")
    b = svc.draft_bug("ACME", "Broken", "d")
    for kind, new, path in (("test", t.key, "tests"), ("area", area.key, "areas"), ("test_set", s.key, "sets"),
                            ("test_plan", p.key, "plans"), ("bug", b.key, "bugs")):
        old = f"SHOP-{kind[:3].upper()}9"
        _aliased(svc, db, kind, old, new)
        assert _get(svc, f"/api/{path}/{old}") == {"redirect": new, "project": "ACME"}, kind
        assert "redirect" not in _get(svc, f"/api/{path}/{new}")


def test_area_filters_follow_aliases(svc, project, db):
    area = svc.propose_area("ACME", "Checkout")
    t = svc.draft_test("ACME", "One", "", STEPS)
    svc.add_test_areas(t.key, [area.key])
    kb = svc.propose_knowledge("ACME", "domain_rule", "Rule", "Body", [], area=area.key)
    _aliased(svc, db, "area", "SHOP-A7", area.key)
    assert [x.key for x in svc.list_tests("ACME", area="SHOP-A7")] == [t.key]
    assert [x.item_id for x in svc.list_knowledge("ACME", area="SHOP-A7")] == [kb.item_id]
    assert svc.list_tests("ACME", area="SHOP-A8") == [] and svc.list_knowledge("ACME", area="SHOP-A8") == []
    assert svc.list_frontier("ACME", area="SHOP-A7") == []  # no entries, but the old key is accepted


def test_frontier_filter_follows_area_alias(svc, project, db):
    svc.update_project_settings("ACME", 1, {"environments": {"staging": "https://app.example.test/"},
                                            "roles": {"member": {}}})
    area = svc.propose_area("ACME", "Checkout")
    e = svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)
    [f] = svc.add_frontier(e.id, "/checkout", "Checkout", area=area.key)
    _aliased(svc, db, "area", "SHOP-A7", area.key)
    assert [x.id for x in svc.list_frontier("ACME", area="SHOP-A7")] == [f.id]


def test_get_artifact_follows_alias(svc, project, db):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    a, _ = svc.save_artifact("ACME", session="ACME-1", kind="analysis", title="T", body_md="# One")
    _aliased(svc, db, "artifact", "SHOP-D4", a.key)
    got, version = svc.get_artifact("SHOP-D4")
    assert got.key == a.key and version.version == 1
    assert svc.alias_hits == [("SHOP-D4", a.key)]
    with pytest.raises(NotFound):
        svc.get_artifact("SHOP-D5")
