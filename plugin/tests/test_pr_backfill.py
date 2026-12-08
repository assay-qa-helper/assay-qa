import pytest

from assay.cli.flow import pr_subject
from assay.storage import migrate


def test_pr_subject_forms():
    assert pr_subject("https://github.com/acme/web/pull/7", None) == "acme/web#7"
    assert pr_subject("https://github.com/acme/web/pull/7/files", "x/y") == "acme/web#7"
    assert pr_subject("7", "acme/web") == "acme/web#7"
    assert pr_subject("acme/web#7", None) == "acme/web#7"
    assert pr_subject("feature/x", "acme/web") == "feature/x"
    assert pr_subject("7", None) == "7"


def _seed(db, existing_pr=False):
    with db.connect() as conn:
        conn.execute("drop schema public cascade")
        conn.execute("create schema public")
    migrate.apply(db, upto=16)
    with db.connect() as conn:
        uid = conn.execute("insert into users (name, is_local) values ('u', true) returning id").fetchone()["id"]
        pid = conn.execute("insert into projects (key, name) values ('ACME', 'ACME') returning id").fetchone()["id"]
        conn.execute("insert into sessions (project_id, story_key, subject_kind, subject_ref, seq, key, state, "
                     "updated_by, created_by) values (%s, 'ACME-1', 'story', 'ACME-1', 1, 'ACME-W1', '{}', %s, %s)",
                     (pid, uid, uid))
        if existing_pr:
            conn.execute("insert into sessions (project_id, story_key, subject_kind, subject_ref, seq, key, state, "
                         "updated_by, created_by) values (%s, 'acme/web#7', 'pr', 'acme/web#7', 2, 'ACME-W2', '{}', "
                         "%s, %s)", (pid, uid, uid))
        for origin, title, ago in [("acme/web#7", "first", 5), ("acme/web#7", "second", 3),
                                   ("acme/web#7", "latest", 1), ("acme/web#9", "nine", 2)]:
            conn.execute("insert into sources (project_id, kind, title, content, origin, author_id, created_at) "
                         "values (%s, 'code', %s, 'c', %s, %s, now() - make_interval(days => %s))",
                         (pid, title, "pr-check:" + origin, uid, ago))
    return pid


def test_backfill_creates_closed_pr_sessions(db):
    pid = _seed(db)
    migrate.apply(db)
    with db.connect() as conn:
        rows = conn.execute("select * from sessions where subject_kind = 'pr' order by seq").fetchall()
        assert [(r["key"], r["subject_ref"], r["lifecycle"]) for r in rows] == [
            ("ACME-W2", "acme/web#7", "closed"), ("ACME-W3", "acme/web#9", "closed")]
        assert rows[0]["title"] == "latest" and rows[0]["closed_at"] is not None
        assert rows[0]["state"]["status"] == "done"
        assert rows[0]["created_at"] < rows[0]["updated_at"]
        assert conn.execute("select count(*) as n from sources where session_id is null").fetchone()["n"] == 0
    migrate.apply(db)  # nothing more on a second pass
    with db.connect() as conn:
        assert conn.execute("select count(*) as n from sessions").fetchone()["n"] == 3


def test_backfill_skips_existing_pr_session(db):
    _seed(db, existing_pr=True)
    migrate.apply(db)
    with db.connect() as conn:
        rows = conn.execute("select subject_ref from sessions where subject_kind = 'pr' order by seq").fetchall()
        assert [r["subject_ref"] for r in rows] == ["acme/web#7", "acme/web#9"]


def test_dispatch_pr_reuses_backfilled_session(db, run_cli):
    _seed(db)
    migrate.apply(db)
    run_cli("project", "use", "ACME")
    first = run_cli("dispatch", "start", "tech-analyst", "PR-7", "--mode", "pr",
                    "--param", "change=https://github.com/acme/web/pull/7")
    second = run_cli("dispatch", "start", "tech-analyst", "PR-7", "--mode", "pr",
                     "--param", "change=7", "--param", "repo=acme/web")
    with db.connect() as conn:
        rows = conn.execute("select key, lifecycle from sessions where subject_ref = 'acme/web#7' "
                            "order by seq").fetchall()
    assert [(r["key"], r["lifecycle"]) for r in rows] == [("ACME-W2", "closed"), ("ACME-W4", "open")]
