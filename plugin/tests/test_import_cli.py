"""`assay import`: the command, `--from` another database (and archiving the source), the same-database merge, gates."""
from __future__ import annotations

import datetime

import pytest

from assay import config, dbswitch
from assay.bundle.backup import backup
from tests.test_hooks import SUB, bash, decide
from tests.test_merge_plan import _mk, _pid, make_bundle, svc_b  # noqa: F401

def _today() -> str:
    """Today as the code under test sees it: read when asserted, never at import (a suite that starts before
    midnight and reaches these tests after it would compare against yesterday)."""
    return datetime.date.today().isoformat()


def _archive(db, key):
    with db.connect() as conn:
        r = conn.execute("select archived_at, archive_note from projects where key = %s", (key,)).fetchone()
    return r


def test_import_file_dry_run_prints_categories(run_cli, db, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    out = run_cli("import", str(file), "--map", "ACME=new", "--dry-run")
    assert out["dry_run"] is True and len(out["bundle_sha"]) == 64
    p = out["projects"][0]
    assert p["src"] == "ACME" and p["status"] == "preview" and p["counts"]["create"] > 0
    with db.connect() as conn:
        assert conn.execute("select count(*) n from projects").fetchone()["n"] == 0


def test_import_into_project_for_one_project_bundle(run_cli, db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    _mk(svc, "TARGET")
    out = run_cli("import", str(file), "--into-project", "TARGET", "--dry-run")
    assert out["projects"][0]["dst"] == "TARGET"


def test_import_from_previous_archives_source(run_cli, db, db_b, svc_b, tmp_path):
    make_bundle(svc_b, tmp_path)  # a populated ACME on server B
    config.set_value("database_previous", db_b.uri)
    out = run_cli("import", "--from", "previous", "--map", "ACME=new")
    assert out["projects"][0]["status"] == "applied" and out["projects"][0]["dst"] == "ACME"
    _pid(db, "ACME")
    arch = _archive(db_b, "ACME")
    assert arch["archived_at"] is not None
    assert arch["archive_note"] == f"imported into {dbswitch.redact(db.uri)} ACME on {_today()}"
    assert out["source_archive"] == [] and out["projects"][0]["source_archived"] == arch["archive_note"]
    assert _archive(db, "ACME")["archived_at"] is None
    # a dry run archives nothing
    again = run_cli("import", "--from", "previous", "--map", "ACME=new", "--dry-run")
    assert [p["status"] for p in again["projects"]] == ["already_imported"] and "source_archive" not in again


def test_import_from_previous_dry_run_archives_nothing(run_cli, db, db_b, svc_b, tmp_path):
    make_bundle(svc_b, tmp_path)
    config.set_value("database_previous", db_b.uri)
    out = run_cli("import", "--from", "previous", "--map", "ACME=new", "--dry-run")
    assert out["projects"][0]["status"] == "preview" and "source_archive" not in out
    assert _archive(db_b, "ACME")["archived_at"] is None


def test_source_archive_failure_keeps_the_import(run_cli, db, db_b, svc_b, tmp_path, monkeypatch):
    from assay.service import Service

    make_bundle(svc_b, tmp_path)
    config.set_value("database_previous", db_b.uri)

    def boom(self, key, note):
        raise RuntimeError("source went away")

    monkeypatch.setattr(Service, "archive_project", boom)
    out = run_cli("import", "--from", "previous", "--map", "ACME=new")
    assert out["projects"][0]["status"] == "applied"
    [sa] = out["source_archive"]
    assert sa["project"] == "ACME" and "source went away" in sa["failed"]
    assert sa["hint"].startswith("assay db use previous && assay project archive ACME --note")
    assert _pid(db, "ACME")


def _two_sources(svc_b):
    _mk(svc_b, "ONE")
    _mk(svc_b, "TWO")


def test_archive_failure_does_not_stop_the_next_project(run_cli, db, db_b, svc_b, monkeypatch):
    from assay.service import Service

    _two_sources(svc_b)
    config.set_value("database_previous", db_b.uri)
    real = Service.archive_project

    def flaky(self, key, note):
        if key == "ONE":
            raise RuntimeError("cannot archive ONE")
        return real(self, key, note)

    monkeypatch.setattr(Service, "archive_project", flaky)
    out = run_cli("import", "--from", "previous", "--map", "ONE=new", "--map", "TWO=new")
    assert [p["status"] for p in out["projects"]] == ["applied", "applied"]
    assert [(f["project"], "cannot archive ONE" in f["failed"]) for f in out["source_archive"]] == [("ONE", True)]
    assert _archive(db_b, "ONE")["archived_at"] is None and _archive(db_b, "TWO")["archived_at"] is not None
    assert _pid(db, "ONE") and _pid(db, "TWO")


def test_source_archived_right_after_its_own_project_commits(run_cli, db, db_b, svc_b, monkeypatch):
    from assay.bundle import importer

    _two_sources(svc_b)
    config.set_value("database_previous", db_b.uri)
    real, calls = importer.merge_apply.apply_plan, []

    def second_fails(*a, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise importer.Invalid("second project refused")
        return real(*a, **kw)

    monkeypatch.setattr(importer.merge_apply, "apply_plan", second_fails)
    out = run_cli("import", "--from", "previous", "--map", "ONE=new", "--map", "TWO=new", ok=False)
    assert "second project refused" in out["error"]["message"]
    assert _pid(db, "ONE") and _archive(db_b, "ONE")["archived_at"] is not None
    with db.connect() as conn:
        assert conn.execute("select 1 from projects where key = 'TWO'").fetchone() is None
    assert _archive(db_b, "TWO")["archived_at"] is None


def _second_fails(monkeypatch):
    from assay.bundle import importer

    real, calls = importer.merge_apply.apply_plan, []

    def second_fails(*a, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise importer.Invalid("second project refused")
        return real(*a, **kw)

    monkeypatch.setattr(importer.merge_apply, "apply_plan", second_fails)
    return lambda: monkeypatch.setattr(importer.merge_apply, "apply_plan", real)


def test_retry_after_a_partial_failure_skips_the_project_already_imported(run_cli, db, db_b, svc_b, monkeypatch):
    _two_sources(svc_b)
    config.set_value("database_previous", db_b.uri)
    undo = _second_fails(monkeypatch)
    run_cli("import", "--from", "previous", "--map", "ONE=new", "--map", "TWO=new", ok=False)
    undo()
    assert _archive(db_b, "ONE")["archived_at"] is not None
    out = run_cli("import", "--from", "previous", "--map", "ONE=new", "--map", "TWO=new")
    by = {p["src"]: p for p in out["projects"]}
    assert by["ONE"]["status"] == "already_imported" and by["ONE"]["dst"] == "ONE"
    assert "imported into" in by["ONE"]["detail"] and by["TWO"]["status"] == "applied"
    assert _archive(db_b, "TWO")["archived_at"] is not None
    # everything already imported: nothing to do, nothing written
    again = run_cli("import", "--from", "previous", "--map", "ONE=new", "--map", "TWO=new")
    assert [p["status"] for p in again["projects"]] == ["already_imported", "already_imported"]
    assert again["source_archive"] == []


def test_retry_still_refuses_a_source_archived_for_another_reason(run_cli, db, db_b, svc_b):
    _two_sources(svc_b)
    svc_b.archive_project("ONE", "retired by hand")
    config.set_value("database_previous", db_b.uri)
    out = run_cli("import", "--from", "previous", "--map", "ONE=new", ok=False)
    assert "archived in the previous database (retired by hand)" in out["error"]["message"]
    svc_b.unarchive_project("ONE")
    svc_b.archive_project("ONE", "imported into somewhere-else ONE on 2026-01-01")
    out = run_cli("import", "--from", "previous", "--map", "ONE=new", ok=False)
    assert "archived in the previous database" in out["error"]["message"]


def test_failure_after_a_partial_from_import_carries_the_source_archive(svc, db, db_b, svc_b, monkeypatch):
    from assay.bundle import importer

    _two_sources(svc_b)
    config.set_value("database_previous", db_b.uri)
    _second_fails(monkeypatch)
    with pytest.raises(importer.Invalid) as e:
        importer.import_from(svc, "previous", {"ONE": "new", "TWO": "new"})
    assert e.value.result["source_archive"] == []
    [one] = e.value.result["projects"]
    assert one["src"] == "ONE" and one["source_archived"].startswith("imported into ")


def test_from_with_conflicts_points_at_the_file_route(run_cli, db, db_b, svc, svc_b, tmp_path):
    from tests.test_import_apply import _conflicted

    _conflicted(db, svc, svc_b, tmp_path)
    config.set_value("database_previous", db_b.uri)
    out = run_cli("import", "--from", "previous", "--map", "ACME=ACME", ok=False)
    msg = out["error"]["message"]
    assert "conflicts need decisions, which --from cannot carry" in msg
    dry, real = (msg.index("assay import ACME.assay --map ACME=ACME --dry-run"),
                 msg.index("assay import ACME.assay --map ACME=ACME --decisions decisions.json"))
    assert msg.index("assay backup --project ACME") < dry < msg.index("decisions.json from") < real
    assert "conflict ids" in msg and "bundle sha" in msg
    assert _archive(db_b, "ACME")["archived_at"] is None
    # a dry run still shows the conflicts
    assert run_cli("import", "--from", "previous", "--map", "ACME=ACME", "--dry-run")["projects"][0]["conflicts"]


def test_from_with_decisions_refused_up_front(run_cli, db, db_b, tmp_path):
    config.set_value("database_previous", db_b.uri)
    d = tmp_path / "d.json"
    d.write_text("{}")
    out = run_cli("import", "--from", "previous", "--map", "ACME=new", "--decisions", str(d), ok=False)
    assert "--from cannot carry" in out["error"]["message"] and "assay backup" in out["error"]["message"]


def test_same_db_merge_archives_old_project(run_cli, db, svc, tmp_path):
    _mk(svc, "OLD")
    _mk(svc, "DST")
    file = tmp_path / "old.assay"
    backup(svc, file, ["OLD"], False)
    out = run_cli("import", str(file), "--map", "OLD=DST")
    assert out["projects"][0]["status"] == "applied"
    arch = _archive(db, "OLD")
    assert arch["archived_at"] is not None and arch["archive_note"] == f"merged into DST on {_today()}"
    assert _archive(db, "DST")["archived_at"] is None
    assert out["projects"][0]["source_archive"] == {"archived": "OLD", "note": arch["archive_note"]}


def test_from_current_db_refused(run_cli, db):
    config.set_value("database_previous", db.uri)  # the previous setting is the current database
    out = run_cli("import", "--from", "previous", "--map", "ACME=new", ok=False)
    assert "current database" in out["error"]["message"]


def test_from_previous_without_previous_refused(run_cli, db):
    out = run_cli("import", "--from", "previous", "--map", "ACME=new", ok=False)
    assert "no previous database" in out["error"]["message"]


def test_into_project_with_multi_project_bundle_refused(run_cli, db, svc, svc_b, tmp_path):
    _mk(svc_b, "ONE")
    _mk(svc_b, "TWO")
    _mk(svc, "TARGET")
    file = tmp_path / "two.assay"
    backup(svc_b, file, ["ONE", "TWO"], False)
    out = run_cli("import", str(file), "--into-project", "TARGET", "--dry-run", ok=False)
    assert "one project" in out["error"]["message"]


def test_argument_rules(run_cli, db, tmp_path):
    f = str(tmp_path / "x.assay")
    for argv in (["import"], ["import", f, "--from", "previous", "--map", "A=new"],
                 ["import", f], ["import", f, "--map", "A=new", "--into-project", "B"],
                 ["import", f, "--map", "nodst"], ["import", "--from", "previous", "--into-project", "B"]):
        assert run_cli(*argv, ok=False)["error"]["code"] == "invalid", argv


def test_gates_allow_dry_run_deny_real_import():
    real = "assay import b.assay --map A=new"
    assert not decide(bash(real, **SUB)).allow
    assert not decide(bash("assay import --from previous --map A=new", **SUB)).allow
    assert decide(bash(real + " --dry-run", **SUB)).allow
    assert decide(bash("assay import b.assay --dry-run --map A=new", **SUB)).allow
    assert not decide(bash(real + "\necho --dry-run", **SUB)).allow
    assert decide(bash(real)).allow  # the main session


def test_gates_dry_run_must_be_a_real_token():
    for cmd in ["assay import b.assay --map A=new # --dry-run",
                "assay import 'x --dry-run.assay' --map A=new",
                'assay import "x --dry-run.assay" --map A=new',
                "assay import b.assay --map A=new -- --dry-run",
                "assay import b.assay --map A=new --dry-run=false",
                "assay import b.assay --map A=new $(echo --dry-run)",
                "assay import b.assay --map A=new `echo --dry-run`",
                "assay import b.assay --dry-run --map A=new # real\nassay import b.assay --map A=new",
                "assay import b.assay --dry-run; assay import b.assay --map A=new"]:
        assert not decide(bash(cmd, **SUB)).allow, cmd
    for cmd in ["assay import x.assay --map A=B --dry-run", "assay import --dry-run --from previous --map A=B",
                "assay import x.assay --map A=B --dry-run && echo done"]:
        assert decide(bash(cmd, **SUB)).allow, cmd


# ---- open_other: the other database is really another one -------------------------------------------------------------


def _refused(which="previous", match="current database"):
    import pytest

    from assay.errors import Invalid

    with pytest.raises(Invalid, match=match):
        dbswitch.open_other(which)


def test_open_other_refuses_the_same_server_spelled_differently(db):
    config.set_value("database_url", "postgresql://u@localhost:5432/x")
    for prev in ("postgresql://u:other-pw@127.0.0.1:5432/x", "postgresql://u@[::1]:5432/x?connect_timeout=3",
                 "postgresql://u@localhost/x"):
        config.set_value("database_previous", prev)
        _refused()
    config.set_value("database_previous", "postgresql://u@localhost:5432/y")  # another dbname is another database
    assert dbswitch.open_other("previous").uri.endswith("/y")


def test_open_other_refuses_the_same_database_by_its_uid(db, svc):
    import re

    from assay.bundle.backup import _db_uid

    _db_uid(svc)
    config.set_value("database_url", db.uri)
    # a spelling the URL comparison cannot see through: a trailing slash on the socket directory
    other = re.sub(r"host=([^&]+)", lambda m: "host=" + m.group(1) + "/", db.uri)
    assert other != db.uri
    config.set_value("database_previous", other)
    _refused(match="same database")


# ---- the same-database archive never touches a live destination --------------------------------------------------------


def test_same_db_archive_skips_a_project_an_earlier_import_wrote_into(run_cli, db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    run_cli("import", str(file), "--map", "ACME=new")  # a copy that keeps the uid
    _mk(svc, "OTHER")
    out = run_cli("import", str(file), "--map", "ACME=OTHER")
    assert out["projects"][0]["status"] == "applied" and "source_archive" not in out["projects"][0]
    assert _archive(db, "ACME")["archived_at"] is None and _archive(db, "OTHER")["archived_at"] is None


def test_same_db_archive_skips_another_bundle_projects_destination(run_cli, db, svc, tmp_path):
    _mk(svc, "AAA")
    _mk(svc, "BBB")
    file = tmp_path / "ab.assay"
    backup(svc, file, ["AAA", "BBB"], False)
    out = run_cli("import", str(file), "--map", "AAA=BBB", "--map", "BBB=AAA")
    assert [p["status"] for p in out["projects"]] == ["applied", "applied"]
    assert _archive(db, "AAA")["archived_at"] is None and _archive(db, "BBB")["archived_at"] is None


# ---- NeedsDecision ----------------------------------------------------------------------------------------------------


def test_missing_decisions_raise_the_typed_refusal(db, svc, svc_b, tmp_path):
    import pytest

    from assay.bundle import importer
    from assay.bundle.merge_apply import NeedsDecision
    from tests.test_import_apply import _conflicted

    file, *_ = _conflicted(db, svc, svc_b, tmp_path)
    with pytest.raises(NeedsDecision):
        importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=False)
    with pytest.raises(importer.Invalid, match="from cannot carry"):
        importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=False, conflict_hint="--from cannot carry it")


# ---- a rerun after a failed source archive ----------------------------------------------------------------------------


def _down(monkeypatch):
    from assay.service import Service

    def down(self, key, note):
        raise RuntimeError("down")

    real = Service.archive_project
    monkeypatch.setattr(Service, "archive_project", down)
    return lambda: monkeypatch.setattr(Service, "archive_project", real)


def test_rerun_archives_the_source_of_an_already_imported_project(run_cli, db, db_b, svc_b, tmp_path, monkeypatch):
    make_bundle(svc_b, tmp_path)
    config.set_value("database_previous", db_b.uri)
    restore_archive = _down(monkeypatch)
    first = run_cli("import", "--from", "previous", "--map", "ACME=new")
    assert first["source_archive"][0]["project"] == "ACME"
    assert _archive(db_b, "ACME")["archived_at"] is None
    restore_archive()
    again = run_cli("import", "--from", "previous", "--map", "ACME=ACME")
    assert again["source_archive"] == []
    assert _archive(db_b, "ACME")["archived_at"] is not None
    with db.connect() as conn:
        assert conn.execute("select count(*) n from projects").fetchone()["n"] == 1
        assert conn.execute("select count(*) n from tests").fetchone()["n"] == _tests(db_b)


def test_rerun_archive_failure_is_reported(run_cli, db, db_b, svc_b, tmp_path, monkeypatch):
    make_bundle(svc_b, tmp_path)
    config.set_value("database_previous", db_b.uri)
    _down(monkeypatch)
    run_cli("import", "--from", "previous", "--map", "ACME=new")
    again = run_cli("import", "--from", "previous", "--map", "ACME=ACME")
    assert [f["project"] for f in again["source_archive"]] == ["ACME"] and "hint" in again["source_archive"][0]


def _tests(database) -> int:
    with database.connect() as conn:
        return conn.execute("select count(*) n from tests").fetchone()["n"]


def _earlier_file_import(run_cli, db, svc, svc_b, tmp_path):
    """ACME (source) imported by file into X, which leaves the source live; the source then gains a test."""
    from tests.test_merge_plan import _insert

    file = make_bundle(svc_b, tmp_path)
    _mk(svc, "XPROJ")
    run_cli("import", str(file), "--map", "ACME=XPROJ")
    before = _tests(db)
    _insert(svc_b, "tests", project_id=_pid(svc_b.db, "ACME"), key="ACME-T900", seq=900, origin="story")
    config.set_value("database_previous", svc_b.db.uri)
    return before


def test_from_after_a_file_import_brings_in_the_newer_work(run_cli, db, svc, svc_b, tmp_path):
    before = _earlier_file_import(run_cli, db, svc, svc_b, tmp_path)
    out = run_cli("import", "--from", "previous", "--map", "ACME=XPROJ")
    assert out["projects"][0]["status"] == "applied" and out["source_archive"] == []
    assert _tests(db) == before + 1
    assert _archive(svc_b.db, "ACME")["archived_at"] is not None


def test_from_new_after_an_earlier_import_refused_naming_the_targets(run_cli, db, svc, svc_b, tmp_path):
    before = _earlier_file_import(run_cli, db, svc, svc_b, tmp_path)
    out = run_cli("import", "--from", "previous", "--map", "ACME=new", ok=False)
    msg = out["error"]["message"]
    assert "ACME was already imported into XPROJ on" in msg and "--map ACME=XPROJ" in msg
    assert _tests(db) == before and _archive(svc_b.db, "ACME")["archived_at"] is None
