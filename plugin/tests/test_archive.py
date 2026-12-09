"""Project archive (0032): read-only while archived, enforced by triggers on every project-scope table."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import psycopg
import pytest

from assay import hooks
from assay.bundle.backup import backup
from assay.bundle.restore import restore
from assay.errors import Invalid
from assay.models import Citation, Step
from assay.storage import registry
from test_restore import db_b_uri, svc_b  # noqa: F401  (fixtures: a second, empty database)

SUB = {"agent_id": "a1", "agent_type": "general-purpose"}
NOTE = "replaced by SHOP"
MSG = f"project ACME is archived ({NOTE}); unarchive it with: assay project unarchive ACME"


@pytest.fixture
def acme(svc):
    svc.create_project("ACME", "Acme Notes", {"environments": {"staging": "https://app.local"}})
    src = svc.add_source("ACME", "issue_snapshot", "ACME-1", "Only the owner can pay.", "https://yt/ACME-1")
    rule = svc.propose_knowledge("ACME", "domain_rule", "Owner pays", "b", [Citation(src.id, "Only the owner")])
    t = svc.draft_test("ACME", "Owner pays", "", [Step("Pay", "Paid")], story_ref="ACME-1")
    svc.approve_test(t.key, 1)
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    svc.propose_area("ACME", "Checkout")
    return {"source": src, "rule": rule, "test": t.key}


WRITES = {
    "propose_knowledge": lambda svc, a: svc.propose_knowledge("ACME", "domain_rule", "X", "b",
                                                              [Citation(a["source"].id, "Only the owner")]),
    "draft_test": lambda svc, a: svc.draft_test("ACME", "Another", "", [Step("Do", "Done")], story_ref="ACME-1"),
    "run_start": lambda svc, a: svc.start_run(a["test"], 1, "staging", method="manual"),
    "open_question": lambda svc, a: svc.open_question("ACME", "Who pays?", source_ids=[a["source"].id]),
    "session_init": lambda svc, a: svc.open_session("ACME", "ACME-2", "A", "analysis"),
    "artifact_save": lambda svc, a: svc.save_artifact("ACME", session="ACME-1", kind="note", title="T",
                                                      body_md="# One"),
}


@pytest.mark.parametrize("write", sorted(WRITES))
def test_archived_project_refuses_writes(svc, acme, write):
    svc.archive_project("ACME", NOTE)
    with pytest.raises(Invalid, match="is archived") as exc:
        WRITES[write](svc, acme)
    assert str(exc.value) == MSG


def test_archive_records_who_when_and_note(svc, acme):
    p = svc.archive_project("ACME", NOTE)
    assert p.archived_at is not None and p.archive_note == NOTE
    with svc.db.connect() as conn:
        assert conn.execute("select archived_by from projects where key = 'ACME'").fetchone()["archived_by"] == svc.actor.id
    with pytest.raises(Invalid, match="already archived"):
        svc.archive_project("ACME", NOTE)
    svc.unarchive_project("ACME")
    with pytest.raises(Invalid, match="note"):
        svc.archive_project("ACME", "  ")


def test_archived_project_refuses_settings_update(svc, acme):
    svc.archive_project("ACME", NOTE)
    with pytest.raises(Invalid, match="is archived"):
        svc.update_project_settings("ACME", 1, {"x": 1})


def test_archived_project_reads_and_backup_work(svc, acme, tmp_path):
    svc.archive_project("ACME", NOTE)
    assert svc.get_test(acme["test"], 1).title == "Owner pays"
    svc.kb_check("ACME")
    manifest = backup(svc, tmp_path / "acme.assay", ["ACME"], False)
    assert manifest["counts"]["tests"] == 1


def test_unarchive_restores_writes(svc, acme):
    svc.archive_project("ACME", NOTE)
    p = svc.unarchive_project("ACME")
    assert p.archived_at is None and p.archive_note is None
    svc.draft_test("ACME", "Another", "", [Step("Do", "Done")], story_ref="ACME-1")
    with pytest.raises(Invalid, match="not archived"):
        svc.unarchive_project("ACME")


def test_project_reset_refused_while_archived(svc, acme):
    svc.archive_project("ACME", NOTE)
    with pytest.raises(Invalid, match="is archived"):
        svc.reset_project_exploration("ACME", confirm=True)


def test_other_projects_unaffected(svc, acme):
    svc.create_project("SHOP", "Shop", {})
    svc.archive_project("ACME", NOTE)
    svc.draft_test("SHOP", "Shop test", "", [Step("Do", "Done")], story_ref="SHOP-1")


def _guarded_tables():
    return sorted(n for n, t in registry.TABLES.items() if t.scope == "project" and n != "projects")


def test_archive_trigger_on_every_project_table(db):
    """Guard: every project-scope table (projects itself aside: archive and unarchive update it) has the trigger."""
    with db.connect() as conn:
        have = {r["relname"] for r in conn.execute(
            """select c.relname from pg_trigger g join pg_class c on c.oid = g.tgrelid
               where g.tgname = 'assay_archived_guard' and not g.tgisinternal""")}
    assert set(_guarded_tables()) - have == set()
    assert "projects" not in have


def test_every_table_trigger_finds_the_project(svc, db):
    """Each table's trigger resolves its project (literal join chains): with a row in every table, deleting or
    updating any row of an archived project is refused."""
    from tests.test_registry import _populate

    svc.create_project("ACME", "Acme", {})
    shared = b"a screenshot"
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        _populate(conn, pid, svc.actor.id, hashlib.sha256(shared).hexdigest(), shared)
    svc.archive_project("ACME", NOTE)
    with db.connect() as conn:
        for name in _guarded_tables():
            col = registry.TABLES[name].key[0]
            for sql in (f"update {name} set {col} = {col}", f"delete from {name}"):
                conn.execute("savepoint s")
                with pytest.raises(psycopg.Error) as exc:
                    conn.execute(sql)
                conn.execute("rollback to savepoint s")
                assert exc.value.sqlstate == "AY001", (name, sql, exc.value)
                assert "is archived" in exc.value.diag.message_primary


def test_new_blob_allowed_while_another_project_archived(svc, acme, tmp_path):
    svc.create_project("SHOP", "Shop", {})
    svc.archive_project("ACME", NOTE)
    f = tmp_path / "x.png"
    f.write_bytes(b"bytes for shop")
    svc.add_loose_evidence("SHOP", f, "a shot")


def test_project_list_hides_archived(svc, acme, run_cli):
    svc.create_project("SHOP", "Shop", {})
    svc.archive_project("ACME", NOTE)
    assert [p.key for p in svc.list_projects()] == ["SHOP"]
    assert [p.key for p in svc.list_projects(include_archived=True)] == ["ACME", "SHOP"]
    assert [p["key"] for p in run_cli("project", "list")["projects"]] == ["SHOP"]
    listed = run_cli("project", "list", "--archived")["projects"]
    assert [(p["key"], p["archive_note"]) for p in listed] == [("ACME", NOTE), ("SHOP", None)]


def test_cli_archive_and_unarchive(svc, acme, run_cli, tmp_path):
    out = run_cli("project", "archive", "ACME", "--note", NOTE)
    assert out["project"]["archive_note"] == NOTE and out["project"]["archived_at"]
    draft = tmp_path / "t.json"
    draft.write_text(json.dumps({"title": "X", "story_ref": "ACME-1", "steps": [{"action": "a", "expected": "b"}]}))
    err = run_cli("test", "draft", "--project", "ACME", "--file", draft, ok=False)
    assert err["error"]["message"] == MSG
    out = run_cli("project", "unarchive", "ACME")
    assert out["project"]["archived_at"] is None


def test_gates_deny_archive_for_subagents():
    policy = hooks.load_policy()

    def decide(cmd, **extra):
        return hooks.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": cmd}, **extra}, policy,
                                  lambda: None)

    for cmd in ["assay project archive ACME --note x", "assay project unarchive ACME",
                '"${CLAUDE_PLUGIN_ROOT}/bin/assay" project archive ACME --note x',
                "assay mark dismiss M1", "assay mark close M1", "assay mark add A B",
                "assay kb retire K1 --note x", "assay kb unretire K1"]:
        assert not decide(cmd, **SUB).allow, cmd
    assert decide("assay project list", **SUB).allow


def test_bypass_guards_only_in_allowed_modules():
    """Only these modules may switch the guards off (restore now; merge apply and the importer later)."""
    allowed = {"bundle/restore.py", "storage/db.py"}  # db.py only clears the setting on every new connection
    root = Path(__file__).resolve().parents[1] / "assay"
    found = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
             if "assay.bypass_guards" in p.read_text(encoding="utf-8")}
    assert found <= allowed, found - allowed
    assert "bundle/restore.py" in found


def test_restore_archived_project_roundtrip(svc, acme, tmp_path):
    svc.archive_project("ACME", NOTE)
    out = tmp_path / "acme.assay"
    backup(svc, out, ["ACME"], False)
    result = restore(svc, out, replace_project="ACME", confirm="ACME")
    assert result["replaced"] == "ACME"
    p = svc.get_project("ACME")
    assert p.archived_at is not None and p.archive_note == NOTE
    assert svc.get_test(acme["test"], 1).title == "Owner pays"
    with pytest.raises(Invalid, match="is archived"):
        svc.draft_test("ACME", "Another", "", [Step("Do", "Done")], story_ref="ACME-1")


def test_restore_archived_project_into_empty_db(svc, acme, tmp_path, svc_b):
    svc.archive_project("ACME", NOTE)
    out = tmp_path / "acme.assay"
    backup(svc, out, ["ACME"], False)
    restore(svc_b, out)
    assert svc_b.get_project("ACME").archive_note == NOTE
    assert not svc_b.list_projects()


def test_revision_for_retired_item_refused(svc, acme):
    item = acme["rule"].item_id
    with svc.db.connect() as conn:
        conn.execute("update knowledge_items set retired_at = now(), retire_note = 'merged' where id = %s", (item,))
        cols = [r["column_name"] for r in conn.execute(
            """select column_name from information_schema.columns
               where table_name = 'knowledge_revisions' and column_name not in ('id', 'version')
                 and is_generated = 'NEVER'""")]
        copy = (f"insert into knowledge_revisions (version, {', '.join(cols)}) "
                f"select version + 1, {', '.join(cols)} from knowledge_revisions where item_id = %s")
    # the retire service (and its refusal in the service layer) comes later; the trigger refuses on its own
    with pytest.raises(Invalid, match="is retired") as exc, svc.db.connect() as conn:
        conn.execute(copy, (item,))
    assert str(exc.value) == f"knowledge item {item} is retired (merged); unretire it with: assay kb unretire {item}"


def test_knowledge_current_excludes_retired(svc, acme):
    item = acme["rule"].item_id
    with svc.db.connect() as conn:
        q = "select count(*) n from knowledge_current where item_id = %s"
        assert conn.execute(q, (item,)).fetchone()["n"] == 1
        conn.execute("update knowledge_items set retired_at = now() where id = %s", (item,))
        assert conn.execute(q, (item,)).fetchone()["n"] == 0


def test_session_level_bypass_in_the_environment_does_not_carry_into_a_connection(svc, acme, monkeypatch):
    svc.archive_project("ACME", NOTE)
    monkeypatch.setenv("PGOPTIONS", "-c assay.bypass_guards=on")
    with pytest.raises(Invalid, match="is archived"):
        WRITES["draft_test"](svc, acme)
