"""`assay import`: the command, `--from` another database (and archiving the source), the same-database merge, gates."""
from __future__ import annotations

import datetime

from assay import config, dbswitch
from assay.bundle.backup import backup
from tests.test_hooks import SUB, bash, decide
from tests.test_merge_plan import _mk, _pid, make_bundle, svc_b  # noqa: F401

TODAY = datetime.date.today().isoformat()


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
    assert arch["archive_note"] == f"imported into {dbswitch.redact(db.uri)} ACME on {TODAY}"
    assert out["source_archive"] == [] and out["projects"][0]["source_archived"] == arch["archive_note"]
    assert _archive(db, "ACME")["archived_at"] is None
    # a dry run archives nothing
    again = run_cli("import", "--from", "previous", "--map", "ACME=new", "--dry-run", ok=False)
    assert "archived" in again["error"]["message"]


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


def test_from_with_conflicts_points_at_the_file_route(run_cli, db, db_b, svc, svc_b, tmp_path):
    from tests.test_import_apply import _conflicted

    _conflicted(db, svc, svc_b, tmp_path)
    config.set_value("database_previous", db_b.uri)
    out = run_cli("import", "--from", "previous", "--map", "ACME=ACME", ok=False)
    msg = out["error"]["message"]
    assert "conflicts need decisions, which --from cannot carry" in msg
    assert "assay import ACME.assay --map ACME=ACME --decisions decisions.json" in msg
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
    assert arch["archived_at"] is not None and arch["archive_note"] == f"merged into DST on {TODAY}"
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
