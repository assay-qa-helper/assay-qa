import json
from pathlib import Path
import subprocess
import sys
import textwrap

import psycopg.errors
import pytest

from conftest import pass_steps
from assay.errors import QAError
from assay.storage import migrate
from assay.storage.db import Database


def test_migrate_is_idempotent(db):
    latest = len(list((Path(migrate.__file__).parent / "migrations").glob("*.sql")))
    assert migrate.apply(db) == latest
    assert migrate.apply(db) == latest


def test_core_tables_exist(db):
    with db.connect() as conn:
        names = {r["tablename"] for r in conn.execute("select tablename from pg_tables where schemaname='public'")}
    assert {"users", "projects", "sources", "knowledge_items", "knowledge_revisions", "citations",
            "questions", "question_links", "tests", "test_versions", "test_version_knowledge",
            "approvals", "runs", "evidence", "sessions", "gate_approvals"} <= names


def test_concurrent_open_shares_one_server(tmp_path):
    home = tmp_path / "home"
    script = textwrap.dedent(f"""
        import os
        os.environ["ASSAY_HOME"] = {str(home)!r}
        from assay.storage.db import Database
        db = Database.open({{}})
        with db.connect() as c:
            assert c.execute("select 1 as one").fetchone()["one"] == 1
        print("ok")
    """)
    procs = [subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    results = [p.communicate(timeout=120) for p in procs]
    try:
        for p, (out, err) in zip(procs, results):
            assert p.returncode == 0, err
            assert out.strip() == "ok"
        assert (home / "data" / "pg" / "PG_VERSION").exists()
    finally:
        subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
            import pgserver
            pgserver.get_server({str(home / 'data' / 'pg')!r}, cleanup_mode='stop').cleanup()
        """)], timeout=60)


def test_database_url_bypasses_pgserver(monkeypatch, pg_uri):
    import pgserver

    def boom(*a, **k):
        raise AssertionError("pgserver must not be used when database_url is set")

    monkeypatch.setattr(pgserver, "get_server", boom)
    db = Database.open({"database_url": pg_uri})
    with db.connect() as conn:
        assert conn.execute("select 1 as one").fetchone()["one"] == 1


def test_startup_failure_is_unavailable(monkeypatch):
    import pgserver

    def boom(*a, **k):
        raise RuntimeError("initdb failed")

    monkeypatch.setattr(pgserver, "get_server", boom)
    with pytest.raises(QAError) as exc:
        Database.open({})
    assert exc.value.code == "unavailable"
    assert "setup" in exc.value.message


def test_migration_0003_applies_once(db):
    migrate.apply(db)
    migrate.apply(db)
    with db.connect() as conn:
        rows = conn.execute("select count(*) as n from schema_migrations where version = 3").fetchone()
        names = {r["tablename"] for r in conn.execute("select tablename from pg_tables where schemaname='public'")}
    assert rows["n"] == 1
    assert {"areas", "area_revisions", "explorations", "frontier_entries", "frontier_sources"} <= names


def test_run_verdict_matches_kind(svc, project):
    import psycopg
    t = svc.draft_test("ACME", "t", "", [{"action": "a", "expected": "e"}], story_ref="ACME-1")
    with svc.db.connect() as conn:
        vid = conn.execute("select id from test_versions where test_id = (select id from tests where key=%s)",
                           (t.key,)).fetchone()["id"]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into runs (test_version_id, environment, method, kind, status, verdict, author_id)
                            values (%s,'local','agent_browser','trial','finished','pass',%s)""", (vid, svc.actor.id))


def test_gate_approval_needs_a_target(svc, project):
    import psycopg
    with svc.db.connect() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into gate_approvals (gate, approver_id) values ('explore', %s)", (svc.actor.id,))


def test_migration_0004_wraps_existing_official_runs(svc, project):
    from assay.models import Step
    t1 = svc.draft_test("ACME", "One", "", [Step("a", "b")]); svc.approve_test(t1.key, 1)
    t2 = svc.draft_test("ACME", "Two", "", [Step("a", "b")]); svc.approve_test(t2.key, 1)
    r1 = svc.start_run(t1.key, 1, "local")
    pass_steps(svc, r1.id)
    svc.finish_run(r1.id, "ok", "pass", [])
    r2 = svc.start_run(t2.key, 1, "local")
    # Put the database back in its pre-0004 state, then replay the wrapping part of the migration.
    sql = (Path(migrate.__file__).parent / "migrations" / "0004_executions.sql").read_text()
    wrap = sql[sql.index("CREATE TEMP TABLE run_wrap"):]
    with svc.db.connect() as conn:
        conn.execute("update runs set execution_item_id = null")
        conn.execute("delete from execution_items")
        conn.execute("delete from executions")
        conn.execute(wrap.replace("ON COMMIT DROP ", ""))
        rows = conn.execute("""select e.key, e.title, e.status, e.finished_at, r.id as run_id, r.finished_at as run_fin
                               from runs r join execution_items i on i.id = r.execution_item_id
                               join executions e on e.id = i.execution_id order by e.seq""").fetchall()
    assert [(r["key"], r["title"], r["status"]) for r in rows] == [
        ("ACME-E1", "Run of ACME-T1 (before executions)", "finished"),
        ("ACME-E2", "Run of ACME-T2 (before executions)", "finished")]
    assert rows[0]["finished_at"] == rows[0]["run_fin"] and rows[1]["finished_at"] is not None


def _fresh_schema(db, upto):
    with db.connect() as conn:
        conn.execute("drop schema public cascade")
        conn.execute("create schema public")
    migrate.apply(db, upto=upto)


def _seed_pre_0015(db):
    with db.connect() as conn:
        uid = conn.execute("insert into users (name, is_local) values ('u', true) returning id").fetchone()["id"]
        pids = {}
        for key in ("ACME", "BETA"):
            pids[key] = conn.execute("insert into projects (key, name) values (%s, %s) returning id",
                                     (key, key)).fetchone()["id"]
        return uid, pids


def test_0015_backfills_sessions(db):
    _fresh_schema(db, 14)
    uid, pids = _seed_pre_0015(db)
    with db.connect() as conn:
        conn.execute("insert into executions (project_id, key, seq, title, environment, created_by) "
                     "values (%s, 'ACME-E1', 1, 't', 'qa', %s)", (pids["ACME"], uid))
        conn.execute("insert into sessions (project_id, story_key, state, updated_by, created_at) values "
                     "(%s, 'ACME-12', '{\"status\": \"intake\"}', %s, now() - interval '2 hours')", (pids["ACME"], uid))
        conn.execute("insert into sessions (project_id, story_key, state, updated_by) values "
                     "(%s, 'ACME-E1', '{\"status\": \"done\"}', %s)", (pids["ACME"], uid))
    migrate.apply(db)
    with db.connect() as conn:
        rows = {r["subject_ref"]: r for r in conn.execute("select * from sessions")}
        assert rows["ACME-12"]["key"] == "ACME-W1"
        assert rows["ACME-12"]["seq"] == 1
        assert rows["ACME-12"]["subject_kind"] == "story"
        assert rows["ACME-12"]["lifecycle"] == "open"
        assert rows["ACME-12"]["created_by"] == uid
        assert rows["ACME-E1"]["key"] == "ACME-W2"
        assert rows["ACME-E1"]["subject_kind"] == "execution"
        assert rows["ACME-E1"]["lifecycle"] == "closed"
        assert conn.execute("select uid from projects").fetchone()["uid"] is not None
        assert conn.execute("select 1 from pg_constraint where conname = 'sessions_project_seq_key' "
                            "and contype = 'u'").fetchone()


def test_0015_allows_same_story_in_two_projects(db):
    _fresh_schema(db, 14)
    uid, pids = _seed_pre_0015(db)
    migrate.apply(db)
    with db.connect() as conn:
        for key in ("ACME", "BETA"):
            conn.execute("insert into sessions (project_id, story_key, key, seq, subject_kind, subject_ref, "
                         "state, updated_by, created_by) values (%s, 'X-1', %s, 1, 'story', 'X-1', '{}', %s, %s)",
                         (pids[key], key + "-W1", uid, uid))


def test_0015_refs_rel_checked(db):
    import psycopg
    _fresh_schema(db, 14)
    uid, pids = _seed_pre_0015(db)
    migrate.apply(db)
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into refs (project_id, from_kind, from_id, rel, to_kind, to_id, created_by) "
                     "values (%s, 'session', gen_random_uuid(), 'likes', 'bug', gen_random_uuid(), %s)",
                     (pids["ACME"], uid))


def test_0018_backfills_evidence_step_and_kind(db):
    _fresh_schema(db, 17)
    uid, pids = _seed_pre_0015(db)
    rows = [("step 3: share dialog", "image/png"), ("Step 12 failure", "text/plain"),
            ("network: 4 requests, 0 failed", "application/json"), ("run video", "video/webm"), ("step 0 overview", "text/plain")]
    with db.connect() as conn:
        tid = conn.execute("insert into tests (project_id, key, seq) values (%s, 'ACME-T1', 1) returning id",
                           (pids["ACME"],)).fetchone()["id"]
        vid = conn.execute("insert into test_versions (test_id, version, title, steps, status, author_id) "
                           "values (%s, 1, 't', '[]', 'draft', %s) returning id", (tid, uid)).fetchone()["id"]
        rid = conn.execute("insert into runs (test_version_id, environment, method, author_id) "
                           "values (%s, 'qa', 'manual', %s) returning id", (vid, uid)).fetchone()["id"]
        for label, media in rows:
            conn.execute("insert into evidence (run_id, label, sha256, path, size_bytes, media_type) "
                         "values (%s, %s, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'p', 1, %s)", (rid, label, media))
    migrate.apply(db)
    with db.connect() as conn:
        got = {r["label"]: r for r in conn.execute("select * from evidence")}
    assert (got["step 3: share dialog"]["step"], got["step 3: share dialog"]["kind"]) == (3, "screenshot")
    assert (got["Step 12 failure"]["step"], got["Step 12 failure"]["kind"]) == (12, None)
    assert (got["network: 4 requests, 0 failed"]["step"], got["network: 4 requests, 0 failed"]["kind"]) == (None, "network")
    assert (got["run video"]["step"], got["run video"]["kind"]) == (None, "video")
    assert got["step 0 overview"]["step"] is None
    assert all(r["attached_after_run"] is False for r in got.values())


def test_0018_run_steps_status_checked(db):
    import psycopg
    _fresh_schema(db, 17)
    uid, pids = _seed_pre_0015(db)
    with db.connect() as conn:
        tid = conn.execute("insert into tests (project_id, key, seq) values (%s, 'ACME-T1', 1) returning id",
                           (pids["ACME"],)).fetchone()["id"]
        vid = conn.execute("insert into test_versions (test_id, version, title, steps, status, author_id) "
                           "values (%s, 1, 't', '[]', 'draft', %s) returning id", (tid, uid)).fetchone()["id"]
        rid = conn.execute("insert into runs (test_version_id, environment, method, author_id) "
                           "values (%s, 'qa', 'manual', %s) returning id", (vid, uid)).fetchone()["id"]
    migrate.apply(db)
    with db.connect() as conn:
        conn.execute("insert into run_steps (run_id, step, status, action) values (%s, 1, 'passed', 'a')", (rid,))
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into run_steps (run_id, step, status, action) values (%s, 2, 'flaky', 'a')", (rid,))


def test_0020_backfills_page_html_kind_for_old_html_evidence(db):
    _fresh_schema(db, 19)
    uid, pids = _seed_pre_0015(db)
    with db.connect() as conn:
        tid = conn.execute("insert into tests (project_id, key, seq) values (%s, 'ACME-T1', 1) returning id",
                           (pids["ACME"],)).fetchone()["id"]
        vid = conn.execute("insert into test_versions (test_id, version, title, steps, status, author_id) "
                           "values (%s, 1, 't', '[]', 'draft', %s) returning id", (tid, uid)).fetchone()["id"]
        rid = conn.execute("insert into runs (test_version_id, environment, method, author_id) "
                           "values (%s, 'qa', 'manual', %s) returning id", (vid, uid)).fetchone()["id"]
        for label, media, kind in [("old page", "text/html", None), ("old shot", "image/png", "screenshot"),
                                   ("old text", "text/plain", None), ("kept kind", "text/html", "console")]:
            conn.execute("insert into evidence (run_id, label, sha256, path, size_bytes, media_type, kind) "
                         "values (%s, %s, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'p', 1, %s, %s)", (rid, label, media, kind))
    migrate.apply(db)
    with db.connect() as conn:
        got = {r["label"]: r["kind"] for r in conn.execute("select label, kind from evidence")}
    assert got == {"old page": "page_html", "old shot": "screenshot", "old text": None, "kept kind": "console"}


def test_0021_turns_session_analysis_into_artifact(db):
    _fresh_schema(db, 20)
    uid, pids = _seed_pre_0015(db)
    with db.connect() as conn:
        def source(title, content, age):
            return conn.execute(
                "insert into sources (project_id, kind, title, content, origin, author_id, created_at) "
                "values (%s, 'document', %s, %s, 'test', %s, now() - %s * interval '1 hour') returning id",
                (pids["ACME"], title, content, uid, age)).fetchone()["id"]
        s_old, s_new = source("Analysis one", "# One", 5), source("Analysis two", "# Two", 2)

        def session(n, analysis):
            state = json.dumps({"status": "intake", "artifacts": {"analysis": str(analysis)}})
            return conn.execute(
                "insert into sessions (project_id, story_key, state, updated_by, created_by, key, seq, subject_kind, subject_ref) "
                "values (%s, %s, %s, %s, %s, %s, %s, 'story', %s) returning id",
                (pids["ACME"], f"ACME-{n}", state, uid, uid, f"ACME-W{n}", n, f"ACME-{n}")).fetchone()["id"]
        # Created in the opposite order to the sources: numbering follows source order.
        w2, w1, w3 = session(2, s_new), session(1, s_old), session(3, "not-a-uuid")
        conn.execute("insert into gate_approvals (session_id, gate, approver_id) values (%s, 'analysis', %s)",
                     (w1, uid))
    migrate.apply(db)
    with db.connect() as conn:
        rows = conn.execute("""select a.id, a.key, a.session_id, a.kind, v.version, v.status, v.title, v.body_md,
                                      v.author_id, v.created_at, s.created_at as src_at
                               from artifacts a join artifact_versions v on v.artifact_id = a.id
                               join sources s on s.title = v.title order by a.seq""").fetchall()
        assert [(r["key"], r["status"], r["body_md"], r["session_id"], r["kind"], r["version"]) for r in rows] == [
            ("ACME-D1", "approved", "# One", w1, "analysis", 1), ("ACME-D2", "draft", "# Two", w2, "analysis", 1)]
        assert all(r["author_id"] == uid and r["created_at"] == r["src_at"] for r in rows)
        refs = conn.execute("select from_id, to_id, rel, created_by from refs where from_kind = 'artifact' "
                            "and to_kind = 'source'").fetchall()
        assert {(r["from_id"], r["to_id"]) for r in refs} == {(rows[0]["id"], s_old), (rows[1]["id"], s_new)}
        assert all(r["rel"] == "derived_from" and r["created_by"] == uid for r in refs)
        assert conn.execute("select count(*) as n from artifacts where session_id = %s", (w3,)).fetchone()["n"] == 0
        assert conn.execute("select count(*) as n from sources").fetchone()["n"] == 2
        assert conn.execute("select state->'artifacts'->>'analysis' as a from sessions where id = %s",
                            (w3,)).fetchone()["a"] == "not-a-uuid"


def test_0021_kind_and_status_checked(db):
    _fresh_schema(db, 21)
    uid, pids = _seed_pre_0015(db)
    with db.connect() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s, 'memo', 'ACME-D1', 1)",
                         (pids["ACME"],))
    with db.connect() as conn:
        aid = conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s, 'note', 'ACME-D1', 1) "
                           "returning id", (pids["ACME"],)).fetchone()["id"]
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into artifact_versions (artifact_id, version, title, body_md, status, author_id) "
                         "values (%s, 1, 't', 'b', 'final', %s)", (aid, uid))


def test_0022_refs_all_carries_step(db):
    from assay.models import Step
    from assay.service import Service

    svc = Service.for_local_user(db, "tester")
    svc.create_project("ACME", "Acme", {"environments": {"staging": "https://s.example.test"}})
    t = svc.draft_test("ACME", "Login", "", [Step("Log in", "Home")])
    run = svc.start_run(t.key, 1, "staging", kind="trial")
    svc.link_run_bugs(str(run.id), ["WEB-1"], step=1, note="n")
    svc.link_run_bugs(str(run.id), ["WEB-2"])
    with db.connect() as conn:
        rows = conn.execute("""select to_step from refs_all where origin = 'bug_runs' and to_id = %s
                               order by to_step nulls last""", (run.id,)).fetchall()
        cols = {r["column_name"] for r in conn.execute(
            "select column_name from information_schema.columns where table_name = 'bug_runs'")}
    assert [r["to_step"] for r in rows] == [1, None]
    assert {"step", "note", "manual", "linked_by", "linked_at"} <= cols
