"""Phase 5 schema: migration 0029 makes evidence independent of runs, adds blob tables and the `evidence` ref kind."""
from __future__ import annotations

from pathlib import Path

import psycopg
import tracemalloc
import pytest

from assay.errors import NotFound
from assay.models import RefTarget
from assay.storage import migrate

MIGRATION = Path(migrate.__file__).parent / "migrations" / "0029_evidence_beyond_runs.sql"


def _fresh_schema(db, upto):
    with db.connect() as conn:
        conn.execute("drop schema public cascade")
        conn.execute("create schema public")
    migrate.apply(db, upto=upto)


def _seed_run(conn):
    uid = conn.execute("insert into users (name, is_local) values ('u', true) returning id").fetchone()["id"]
    pid = conn.execute("insert into projects (key, name) values ('ACME', 'Acme') returning id").fetchone()["id"]
    tid = conn.execute("insert into tests (project_id, key, seq) values (%s, 'ACME-T1', 1) returning id",
                       (pid,)).fetchone()["id"]
    vid = conn.execute("insert into test_versions (test_id, version, title, steps, status, author_id) "
                       "values (%s, 1, 't', '[]', 'draft', %s) returning id", (tid, uid)).fetchone()["id"]
    rid = conn.execute("insert into runs (test_version_id, environment, method, author_id) "
                       "values (%s, 'qa', 'manual', %s) returning id", (vid, uid)).fetchone()["id"]
    return pid, rid


def test_0029_backfills_project_without_files(db):
    _fresh_schema(db, 28)
    missing = "/nonexistent/assay/evidence/aa/aaaa"
    with db.connect() as conn:
        pid, rid = _seed_run(conn)
        conn.execute("insert into evidence (run_id, label, sha256, path, size_bytes, media_type) "
                     "values (%s, 'shot', 'aaaa', %s, 1, 'image/png')", (rid, missing))
    migrate.apply(db)
    with db.connect() as conn:
        row = conn.execute("select * from evidence").fetchone()
    assert row["project_id"] == pid
    assert row["agent_run_id"] is None
    assert not Path(missing).exists()


def _insert(conn, pid, **kw):
    cols = {"project_id": pid, "label": "l", "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "path": "p", "size_bytes": 1, "media_type": "text/plain"}
    cols.update(kw)
    conn.execute(f"insert into evidence ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))})",
                 tuple(cols.values()))


def test_evidence_without_run_needs_no_step(db, svc, project):
    with db.connect() as conn:
        pid = conn.execute("select id from projects").fetchone()["id"]
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        _insert(conn, pid, step=2)
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        _insert(conn, pid, attached_after_run=True)
    with db.connect() as conn:
        _insert(conn, pid, step=None)
        assert conn.execute("select count(*) as n from evidence").fetchone()["n"] == 1


def test_migration_0029_reruns(db):
    sql = MIGRATION.read_text()
    with db.connect() as conn:
        conn.execute(sql)
        conn.execute(sql)


S = "c" * 64


def test_blob_chunks_fk_is_deferred(db):
    with db.connect() as conn:
        conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values (%s, 0, %s)", (S, b"ab"))
        conn.execute("insert into evidence_blobs (sha256, size_bytes, chunk_count) values (%s, 2, 1)", (S,))
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = %s", (S,))
        assert conn.execute("select count(*) as n from evidence_blob_chunks").fetchone()["n"] == 0
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # checked at commit, when the connection closes
        with db.connect() as conn:
            conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values (%s, 0, %s)", ("b" * 64, b"x"))


def _evidence_of(db, project_key):
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = %s", (project_key,)).fetchone()["id"]
        return conn.execute("insert into evidence (project_id, label, sha256, path, size_bytes, media_type) "
                            "values (%s, 'l', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'p', 1, 'text/plain') returning id", (pid,)).fetchone()["id"]


def test_ref_to_evidence(svc, db, project):
    svc.create_project("OTHER", "Other", {})
    q = svc.open_question("ACME", "Is it recorded?")
    eid = _evidence_of(db, "ACME")
    r = svc.add_ref("ACME", RefTarget("question", q.id), "evidence", RefTarget("evidence", eid))
    assert (r["rel"], r["to_kind"]) == ("evidence", "evidence")
    other = _evidence_of(db, "OTHER")
    with pytest.raises(NotFound):  # the existing cross-project check
        svc.add_ref("ACME", RefTarget("question", q.id), "evidence", RefTarget("evidence", other))


# ---- blob store (Task 2) ----
from assay import paths  # noqa: E402
from assay.models import Step  # noqa: E402
from assay.storage import blobs  # noqa: E402


@pytest.fixture
def run(svc, project):
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    return svc.start_run(t.key, 1, "local")


def _file(run, name, data: bytes):
    folder = paths.tmp_dir() / str(run.id)
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_bytes(data)
    return f


def _stored(db, sha):
    with db.connect() as conn:
        rows = conn.execute("select data from evidence_blob_chunks where sha256 = %s order by seq", (sha,)).fetchall()
    return b"".join(bytes(r["data"]) for r in rows)


def test_add_evidence_writes_blob(svc, db, run):
    ev = svc.add_evidence(str(run.id), _file(run, "shot.png", b"png-bytes"), "shot")
    with db.connect() as conn:
        assert blobs.has(conn, ev.sha256)
    assert _stored(db, ev.sha256) == b"png-bytes"
    page = _file(run, "p.html", b"<html><body><script>alert(1)</script>hi</body></html>")
    ev2 = svc.add_evidence(str(run.id), page, "page")
    assert _stored(db, ev2.sha256) == Path(ev2.path).read_bytes() != page.read_bytes()


def test_same_bytes_stored_once(svc, db, run):
    a = svc.add_evidence(str(run.id), _file(run, "a.png", b"same"), "a")
    b = svc.add_evidence(str(run.id), _file(run, "b.png", b"same"), "b")
    assert a.sha256 == b.sha256
    with db.connect() as conn:
        assert conn.execute("select count(*) n from evidence_blobs").fetchone()["n"] == 1


def test_evidence_file_from_db_when_cache_missing(svc, run):
    ev = svc.add_evidence(str(run.id), _file(run, "a.png", b"restore me"), "a")
    Path(ev.path).unlink()
    path, media = svc.evidence_file(str(ev.id))
    assert path.read_bytes() == b"restore me" and media == "image/png"


def test_legacy_row_served_from_cache_without_blob(svc, db, run):
    ev = svc.add_evidence(str(run.id), _file(run, "a.png", b"legacy"), "a")
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs")
    assert svc.evidence_file(str(ev.id))[0].read_bytes() == b"legacy"
    Path(ev.path).unlink()
    with pytest.raises(NotFound, match="assay evidence sync"):
        svc.evidence_file(str(ev.id))


def test_stream_large_blob_bounded_memory(db, tmp_path):
    import hashlib
    import os
    chunk = blobs.CHUNK_BYTES
    data = os.urandom(chunk) * 3 + b"x" * 17
    sha = hashlib.sha256(data).hexdigest()
    src = tmp_path / "big.bin"
    src.write_bytes(data)
    with db.connect() as conn:
        assert blobs.put(conn, sha, src) is True
        assert blobs.put(conn, sha, src) is False
    dest = tmp_path / "out" / "big"
    dest.parent.mkdir()
    with db.connect() as conn:
        tracemalloc.start()
        blobs.stream_to(conn, sha, dest)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    assert peak < 2 * chunk + 1024 * 1024
    assert dest.read_bytes() == data


def test_corrupt_blob_refused(svc, db, run):
    ev = svc.add_evidence(str(run.id), _file(run, "a.png", b"good bytes"), "a")
    Path(ev.path).unlink()
    with db.connect() as conn:
        conn.execute("update evidence_blob_chunks set data = %s where sha256 = %s and seq = 0", (b"bad", ev.sha256))
    with pytest.raises(NotFound, match="corrupt"):
        svc.evidence_file(str(ev.id))
    assert not Path(ev.path).exists()
    assert not list(Path(ev.path).parent.glob("*.tmp*"))


def test_blob_failure_fails_evidence_write(svc, db, run, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("blob store down")
    monkeypatch.setattr(blobs, "put", boom)
    with pytest.raises(RuntimeError):
        svc.add_evidence(str(run.id), _file(run, "a.png", b"x"), "a")
    with db.connect() as conn:
        assert conn.execute("select count(*) n from evidence").fetchone()["n"] == 0


def test_foreign_path_served_from_db(svc, db, run):
    ev = svc.add_evidence(str(run.id), _file(run, "a.png", b"remote bytes"), "a")
    Path(ev.path).unlink()
    with db.connect() as conn:
        conn.execute("update evidence set path = '/elsewhere/machine/x' where id = %s", (ev.id,))
    path, _ = svc.evidence_file(str(ev.id))
    assert path.read_bytes() == b"remote bytes"
    assert path == blobs.cache_path(ev.sha256).resolve()


def test_put_refuses_wrong_hash(db, tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"changed after hashing")
    with pytest.raises(Exception, match="do not match"):
        with db.connect() as conn:
            blobs.put(conn, "0" * 64, f)
    with db.connect() as conn:
        assert not blobs.has(conn, "0" * 64)
        assert conn.execute("select count(*) n from evidence_blob_chunks").fetchone()["n"] == 0


# ---- loose evidence, sync, question --evidence (Task 3) ----
from assay.errors import Invalid  # noqa: E402
from assay.service import runs as runs_mod  # noqa: E402


def test_add_loose_evidence(svc, db, project, tmp_path):
    f = tmp_path / "shot.png"
    f.write_bytes(b"explorer shot")
    ev = svc.add_loose_evidence("ACME", f, "login page")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        assert blobs.has(conn, ev.sha256)
    assert ev.run_id is None and ev.project_id == pid and ev.kind == "screenshot"
    assert _stored(db, ev.sha256) == b"explorer shot"
    page = tmp_path / "p.html"
    page.write_bytes(b"<html><body><script>alert(1)</script>hi</body></html>")
    ev2 = svc.add_loose_evidence("ACME", page, "page")
    assert _stored(db, ev2.sha256) == Path(ev2.path).read_bytes() != page.read_bytes()
    assert b"<script" not in _stored(db, ev2.sha256)


def test_loose_evidence_over_limit_refused(svc, project, tmp_path, monkeypatch):
    monkeypatch.setattr(runs_mod, "MAX_EVIDENCE_BYTES", 3)
    f = tmp_path / "big.png"
    f.write_bytes(b"12345")
    with pytest.raises(Invalid):
        svc.add_loose_evidence("ACME", f, "big")


def test_sync_copies_missing_and_reports_lost(svc, db, project, tmp_path):
    evs = []
    for name, data in (("a.png", b"has blob"), ("b.png", b"cache only"), ("c.png", b"lost")):
        f = tmp_path / name
        f.write_bytes(data)
        evs.append(svc.add_loose_evidence("ACME", f, name))
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = any(%s)", ([evs[1].sha256, evs[2].sha256],))
    Path(evs[2].path).unlink()
    out = svc.sync_evidence()
    assert out == {"copied": 1, "already": 1, "missing": [
        {"evidence_id": str(evs[2].id), "sha256": evs[2].sha256, "path": evs[2].path}]}
    with db.connect() as conn:
        assert blobs.has(conn, evs[1].sha256)
    assert _stored(db, evs[1].sha256) == b"cache only"
    assert svc.sync_evidence("ACME")["copied"] == 0


def test_sync_reports_corrupt_cache_file_and_keeps_earlier_blobs(svc, db, project, tmp_path):
    evs = []
    for name, data in (("a.png", b"good one"), ("b.png", b"will rot")):
        f = tmp_path / name
        f.write_bytes(data)
        evs.append(svc.add_loose_evidence("ACME", f, name))
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = any(%s)", ([e.sha256 for e in evs],))
    blobs.cache_path(evs[1].sha256).write_bytes(b"rotten bytes")
    out = svc.sync_evidence()
    assert out["copied"] == 1 and out["missing"] == [
        {"evidence_id": str(evs[1].id), "sha256": evs[1].sha256, "path": evs[1].path, "reason": "corrupt cache file"}]
    with db.connect() as conn:
        assert blobs.has(conn, evs[0].sha256) and not blobs.has(conn, evs[1].sha256)
        assert conn.execute("select count(*) as n from evidence_blob_chunks where sha256 = %s",
                            (evs[1].sha256,)).fetchone()["n"] == 0


def _loose_cli(run_cli, tmp_path, project="ACME", data=b"png"):
    f = tmp_path / f"{project}.png"
    f.write_bytes(data)
    return run_cli("evidence", "add", f, "--label", "shot", "--project", project)["evidence"]


def test_question_open_with_evidence(svc, project, run_cli, tmp_path):
    ev = _loose_cli(run_cli, tmp_path)
    q = run_cli("question", "open", "x", "--evidence", ev["id"], "--project", "ACME")["question"]
    refs = svc.refs_from("question", q["id"])
    assert [(r["to_kind"], str(r["to_id"]), r["rel"]) for r in refs] == [("evidence", ev["id"], "evidence")]
    assert run_cli("evidence", "sync", "--project", "ACME")["missing"] == []


def test_question_evidence_other_project_refused(svc, project, run_cli, tmp_path):
    svc.create_project("OTHER", "Other", {})
    ev = _loose_cli(run_cli, tmp_path, "OTHER", b"other")
    with pytest.raises(NotFound):
        svc.open_question("ACME", "x", evidence_ids=[ev["id"]])
    assert svc.list_questions("ACME", "all") == []


# ---- final review: hash confinement, state files, --id-only ----
import re as _re  # noqa: E402


@pytest.mark.parametrize("bad", ["/etc/hosts", "../../x", "ab", "A" * 64, "0" * 63 + "/", ""])
def test_cache_path_refuses_anything_but_a_sha256(bad):
    with pytest.raises(NotFound):
        blobs.cache_path(bad)
    assert blobs.cache_path("ab" * 32) == paths.evidence_dir() / "ab" / ("ab" * 32)


@pytest.mark.parametrize("bad", ["/etc/hosts", "../../outside"])
def test_evidence_with_hostile_sha_is_never_read_or_written(svc, db, run, bad):
    ev = svc.add_evidence(str(run.id), _file(run, "a.png", b"x"), "a")
    with db.connect() as conn:
        conn.execute("alter table evidence drop constraint evidence_sha256_check")  # the test plays a damaged row
        conn.execute("update evidence set sha256 = %s where id = %s", (bad, ev.id))
    try:
        with pytest.raises(NotFound):
            svc.evidence_file(str(ev.id))
        out = svc.sync_evidence()
        assert out["copied"] == 0 and out["missing"][0]["reason"] == "invalid sha256"
        with db.connect() as conn, pytest.raises(NotFound):
            blobs.stream_to(conn, bad, paths.evidence_dir() / "zz" / "out")
    finally:
        with db.connect() as conn:
            conn.execute("delete from evidence where id = %s", (ev.id,))
            conn.execute("alter table evidence add constraint evidence_sha256_check "
                         "check (sha256 ~ '^[0-9a-f]{64}$') not valid")
    assert not (paths.evidence_dir().parent / "outside").exists() and not (paths.evidence_dir() / "zz").exists()


def test_sha256_check_constraints_refuse_a_bad_hash(svc, db, run):
    import psycopg

    ev = svc.add_evidence(str(run.id), _file(run, "a.png", b"x"), "a")
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update evidence set sha256 = '../../x' where id = %s", (ev.id,))
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into evidence_blobs (sha256, size_bytes, chunk_count) values ('/etc/x', 1, 1)")
    with db.connect() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values ('/etc/x', 0, 'a')")


def test_sync_copies_a_shared_hash_once(svc, db, project, tmp_path):
    evs = []
    for name in ("a.png", "b.png"):
        f = tmp_path / name
        f.write_bytes(b"same bytes")
        evs.append(svc.add_loose_evidence("ACME", f, name))
    assert evs[0].sha256 == evs[1].sha256
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = %s", (evs[0].sha256,))
    assert svc.sync_evidence() == {"copied": 1, "already": 0, "missing": []}
    assert svc.sync_evidence() == {"copied": 0, "already": 1, "missing": []}


def test_evidence_add_id_only_prints_just_the_id(db, project, tmp_path, capsys):
    from assay import cli, config

    config.set_value("database_url", db.uri)
    config.set_value("user.name", "tester")
    f = tmp_path / "s.png"
    f.write_bytes(b"png")
    assert cli.main(["evidence", "add", str(f), "--label", "shot", "--project", "ACME", "--id-only"]) == 0
    out = capsys.readouterr().out
    assert _re.fullmatch(r"[0-9a-f-]{36}\n", out)
    with db.connect() as conn:
        assert str(conn.execute("select id from evidence").fetchone()["id"]) == out.strip()
    assert cli.main(["evidence", "add", str(tmp_path / "missing.png"), "--label", "x", "--project", "ACME",
                     "--id-only"]) == 1
    assert '"ok": false' in capsys.readouterr().out  # errors stay JSON


def test_state_and_secrets_files_are_never_evidence(svc, run, project, tmp_path):
    state = paths.home() / "state" / "browser"
    state.mkdir(parents=True, exist_ok=True)
    session = state / "acme-qa.json"
    session.write_text("{}")
    paths.secrets_file().parent.mkdir(parents=True, exist_ok=True)
    paths.secrets_file().write_text("a: b\n")
    for target in (session, paths.secrets_file()):
        with pytest.raises(Invalid, match="state or secrets"):
            svc.add_loose_evidence("ACME", target, "x")
        with pytest.raises(Invalid, match="state or secrets"):
            svc.add_evidence(str(run.id), target, "x")


def test_put_from_a_stream_keeps_chunk_boundaries(db, monkeypatch):
    """A readable stream (a bundle member) is stored chunk by chunk, with the same boundaries as bytes, and
    refused when it does not hash to the name."""
    import hashlib
    import io

    from assay.errors import Invalid
    from assay.storage import blobs

    monkeypatch.setattr(blobs, "CHUNK_BYTES", 10)

    class Trickle(io.RawIOBase):  # returns at most 3 bytes per read, like a decompressing stream may
        def __init__(self, data):
            self._b = io.BytesIO(data)

        def readable(self):
            return True

        def read(self, n=-1):
            return self._b.read(min(n, 3) if n and n > 0 else 3)

    data = bytes(range(25))
    sha = hashlib.sha256(data).hexdigest()
    with db.connect() as conn:
        assert blobs.put(conn, sha, Trickle(data)) is True
        chunks = [bytes(r["data"]) for r in conn.execute(
            "select data from evidence_blob_chunks where sha256 = %s order by seq", (sha,))]
        assert chunks == [data[:10], data[10:20], data[20:]]
    with pytest.raises(Invalid), db.connect() as conn:
        blobs.put(conn, hashlib.sha256(b"other").hexdigest(), Trickle(data))
