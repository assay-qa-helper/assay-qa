"""assay restore: verify the bundle, guard the schema and the target, restore in one transaction, verify, roll back."""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile

import psycopg
import pytest

from assay import paths
from assay.bundle.backup import backup
from assay.bundle.restore import restore
from assay.errors import QAError
from assay.storage import blobs, registry
from assay.storage.db import Database
from test_phase5_e2e import PNG_A, _other_database

_B = "assay_restore_b"


@pytest.fixture(scope="module")
def db_b_uri(pg_uri):
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"drop database if exists {_B} with (force)")
        admin.execute(f"create database {_B}")
    uri = _other_database(pg_uri, _B)
    yield uri
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"drop database if exists {_B} with (force)")


@pytest.fixture
def svc_b(db_b_uri):
    from assay.service import Service

    database = Database.open({"database_url": db_b_uri})
    with database.connect() as conn:
        tables = [r["tablename"] for r in conn.execute(
            "select tablename from pg_tables where schemaname='public' "
            "and tablename not in ('schema_migrations', 'assay_meta')")]
        conn.execute("truncate " + ", ".join(tables) + " cascade")
    return Service.for_local_user(database, "tester")


def _pids(db, *keys):
    with db.connect() as conn:
        return [r["id"] for r in conn.execute("select id from projects where key = any(%s)", (list(keys),))]


def _counts(db, *keys) -> dict:
    """Rows per project table for the projects `keys`, by the registry's project_sql."""
    pids = _pids(db, *keys)
    with db.connect() as conn:
        return {name: conn.execute(f"select count(*) n from ({t.project_sql}) s", {"pids": pids}).fetchone()["n"]
                for name, t in registry.TABLES.items() if t.scope == "project"}


def _all_counts(db) -> dict:
    with db.connect() as conn:
        return {n: conn.execute(f"select count(*) n from {n}").fetchone()["n"]
                for n, t in registry.TABLES.items() if n not in registry.EXCLUDED}


def _blob_hashes(db) -> dict:
    with db.connect() as conn:
        out = {}
        for b in conn.execute("select sha256, chunk_count from evidence_blobs").fetchall():
            h = hashlib.sha256()
            for seq in range(b["chunk_count"]):
                h.update(conn.execute("select data from evidence_blob_chunks where sha256 = %s and seq = %s",
                                      (b["sha256"], seq)).fetchone()["data"])
            out[b["sha256"]] = h.hexdigest()
        return out


def _seed_acme(svc, db, tmp_path):
    """ACME with a row in every table, plus a real loose evidence file."""
    from tests.test_registry import _populate

    svc.create_project("ACME", "Acme", {})
    shared = b"a screenshot"
    with db.connect() as conn:
        pid = _pids(db, "ACME")[0]
        _populate(conn, pid, svc.actor.id, hashlib.sha256(shared).hexdigest(), shared)
    f = tmp_path / "shot.png"
    f.write_bytes(PNG_A)
    return svc.add_loose_evidence("ACME", f, "a shot")


def _bundle(svc, db, tmp_path):
    ev = _seed_acme(svc, db, tmp_path)
    out = tmp_path / "acme.assay"
    manifest = backup(svc, out, ["ACME"], False)
    return out, manifest, ev


def _rewrite(src, dst, member=None, manifest=None):
    """Copy a bundle, transforming one member's bytes (member(name, data) -> data) and the manifest dict."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        doc = json.loads(zin.read("manifest.json"))
        for info in zin.infolist():
            if info.filename == "manifest.json":
                continue
            data = zin.read(info.filename)
            if member:
                new = member(info.filename, data)
                if new != data:
                    doc["parts"][info.filename] = {**doc["parts"][info.filename],
                                                   "sha256": hashlib.sha256(new).hexdigest(), "bytes": len(new)}
                    data = new
            zout.writestr(info.filename, data)
        if manifest:
            manifest(doc)
        zout.writestr("manifest.json", json.dumps(doc))
    return dst


def test_restore_into_empty_db_round_trip(svc, db, svc_b, tmp_path):
    out, manifest, ev = _bundle(svc, db, tmp_path)
    result = restore(svc_b, out)
    assert result["dry_run"] is False and result["replaced"] is None
    assert [p["key"] for p in result["projects"]] == ["ACME"]
    assert result["blobs"] == manifest["blobs"]["count"]
    a, b = _counts(db, "ACME"), _counts(svc_b.db, "ACME")
    for table, n in manifest["counts"].items():
        if table != "users":
            assert b[table] == n == a[table], table
    assert {s: h for s, h in _blob_hashes(svc_b.db).items()} == {s: s for s in _blob_hashes(svc_b.db)}
    assert set(_blob_hashes(svc_b.db)) == set(_blob_hashes(db))
    with db.connect() as conn, svc_b.db.connect() as conn_b:
        uid_a = conn.execute("select uid from projects where key = 'ACME'").fetchone()["uid"]
        assert conn_b.execute("select uid from projects where key = 'ACME'").fetchone()["uid"] == uid_a
    shutil.rmtree(paths.evidence_dir(), ignore_errors=True)
    path, media = svc_b.evidence_file(ev.id)
    assert path.read_bytes() == PNG_A


def test_restore_refuses_non_empty(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    restore(svc_b, out)
    before = _all_counts(svc_b.db)
    with pytest.raises(QAError, match=r"--replace-project ACME --confirm ACME"):
        restore(svc_b, out)
    assert _all_counts(svc_b.db) == before
    # the same uid, confirmed: replaced in place
    result = restore(svc_b, out, replace_project="ACME", confirm="ACME")
    assert result["replaced"] == "ACME" and result.get("replaced_by_key_only") is False
    assert _all_counts(svc_b.db) == before


def test_replace_project_needs_matching_confirm(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    restore(svc_b, out)
    before = _all_counts(svc_b.db)
    with pytest.raises(QAError, match="confirm"):
        restore(svc_b, out, replace_project="ACME", confirm="ACMEX")
    with pytest.raises(QAError, match="confirm"):
        restore(svc_b, out, replace_project="ACME")
    assert _all_counts(svc_b.db) == before


def test_replace_project_leaves_other_projects(svc, db, svc_b, tmp_path):
    from tests.test_registry import _populate

    out, manifest, _ = _bundle(svc, db, tmp_path)
    svc_b.create_project("ACME", "Old acme", {})
    svc_b.open_question("ACME", "an old question")
    svc_b.create_project("OTHER", "Other", {})
    shared = b"a screenshot"  # the same bytes ACME's bundle carries: a blob both projects use
    with svc_b.db.connect() as conn:
        _populate(conn, _pids(svc_b.db, "OTHER")[0], svc_b.actor.id, hashlib.sha256(shared).hexdigest(), shared)
    other_before = _counts(svc_b.db, "OTHER")
    with pytest.raises(QAError, match="already exists"):
        restore(svc_b, out)
    result = restore(svc_b, out, replace_project="ACME", confirm="ACME")
    assert result["replaced"] == "ACME" and result["replaced_by_key_only"] is True
    assert _counts(svc_b.db, "OTHER") == other_before
    b = _counts(svc_b.db, "ACME")
    for table, n in manifest["counts"].items():
        if table != "users":
            assert b[table] == n, table
    with svc_b.db.connect() as conn:
        assert [r["name"] for r in conn.execute("select name from projects where key = 'ACME'")] == ["Acme"]
        assert conn.execute("select count(*) n from questions where text = 'an old question'").fetchone()["n"] == 0


def test_restore_refuses_newer_bundle(svc, db, svc_b, tmp_path):
    out, manifest, _ = _bundle(svc, db, tmp_path)
    newer = _rewrite(out, tmp_path / "newer.assay",
                     manifest=lambda d: d.update(schema_version=manifest["schema_version"] + 1))
    with pytest.raises(QAError, match="newer Assay"):
        restore(svc_b, newer)
    assert _counts(svc_b.db, "ACME")["projects"] == 0


def test_restore_refuses_tampered_parts(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    bad = tmp_path / "bad.assay"
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(bad, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            zout.writestr(info.filename, data + b"\n" if info.filename == "tables/questions.jsonl" else data)
    with pytest.raises(QAError, match="tables/questions.jsonl"):
        restore(svc_b, bad)


def test_restore_rolls_back_on_hash_mismatch(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    before = _all_counts(svc_b.db)
    blobs_before = set(_blob_hashes(svc_b.db))

    def tamper(name, data):
        return data[:-1] + bytes([data[-1] ^ 1]) if name.startswith("blobs/") else data

    bad = _rewrite(out, tmp_path / "bad.assay", member=tamper)
    with pytest.raises(QAError):
        restore(svc_b, bad)
    assert _counts(svc_b.db, "ACME")["projects"] == 0
    assert set(_blob_hashes(svc_b.db)) == blobs_before
    assert _all_counts(svc_b.db) == before


def test_restore_refuses_bad_evidence_sha(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)

    def bad_sha(name, data):
        if name != "tables/evidence.jsonl":
            return data
        rows = [json.loads(line) for line in data.splitlines()]
        rows[0]["sha256"] = "../../etc/passwd"
        return b"".join(json.dumps(r).encode() + b"\n" for r in rows)

    bad = _rewrite(out, tmp_path / "bad.assay", member=bad_sha)
    with pytest.raises(QAError, match="sha256"):
        restore(svc_b, bad)
    assert _counts(svc_b.db, "ACME")["projects"] == 0


def test_restore_refuses_unknown_column(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)

    def extra(name, data):
        if name != "tables/questions.jsonl":
            return data
        rows = [json.loads(line) for line in data.splitlines()]
        rows[0]["evil"] = 1
        return b"".join(json.dumps(r).encode() + b"\n" for r in rows)

    with pytest.raises(QAError, match="evil"):
        restore(svc_b, _rewrite(out, tmp_path / "bad.assay", member=extra))
    assert _counts(svc_b.db, "ACME")["projects"] == 0


def test_restore_never_writes_into_another_project(svc, db, svc_b, tmp_path):
    """A hostile bundle whose question claims another project's id is rolled back."""
    out, _, _ = _bundle(svc, db, tmp_path)
    svc_b.create_project("OTHER", "Other", {})
    other = str(_pids(svc_b.db, "OTHER")[0])
    other_before = _counts(svc_b.db, "OTHER")

    def move(name, data):
        if name != "tables/questions.jsonl":
            return data
        rows = [json.loads(line) for line in data.splitlines()]
        rows[0]["project_id"] = other
        return b"".join(json.dumps(r).encode() + b"\n" for r in rows)

    with pytest.raises(QAError):
        restore(svc_b, _rewrite(out, tmp_path / "bad.assay", member=move))
    assert _counts(svc_b.db, "OTHER") == other_before
    assert _counts(svc_b.db, "ACME")["projects"] == 0


def test_users_matched_by_name_or_created(svc, db, svc_b, tmp_path):
    svc.create_project("ACME", "Acme", {})
    with db.connect() as conn:
        alice = conn.execute("insert into users (name, email, is_local) values ('alice', 'a@x.io', false) "
                             "returning id").fetchone()["id"]
    q = svc.open_question("ACME", "who wrote this?")
    with db.connect() as conn:
        conn.execute("update questions set author_id = %s where id = %s", (alice, q.id))
    svc.open_question("ACME", "and this?")  # by tester
    out = tmp_path / "acme.assay"
    backup(svc, out, ["ACME"], False)
    tester_b = svc_b.actor.id
    assert tester_b != svc.actor.id
    dry = restore(svc_b, out, dry_run=True)
    assert dry["users"] == {"matched": 1, "created": 1}
    result = restore(svc_b, out)
    assert result["users"] == {"matched": 1, "created": 1}
    with svc_b.db.connect() as conn:
        rows = {r["text"]: (r["name"], r["email"], r["is_local"], r["uid"]) for r in conn.execute(
            "select q.text, u.name, u.email, u.is_local, u.id as uid from questions q join users u on u.id = q.author_id")}
        assert rows["and this?"][3] == tester_b
        assert rows["who wrote this?"][:3] == ("alice", "a@x.io", False)
        assert set(conn.execute("select * from users where name = 'alice'").fetchone()) == {
            "id", "name", "email", "is_local", "created_at"}


def test_dry_run_changes_nothing(svc, db, svc_b, tmp_path):
    out, manifest, _ = _bundle(svc, db, tmp_path)
    before = _all_counts(svc_b.db)
    result = restore(svc_b, out, dry_run=True)
    assert result["dry_run"] is True
    assert result["counts"] == manifest["counts"]
    assert [p["key"] for p in result["projects"]] == ["ACME"]
    assert _all_counts(svc_b.db) == before


def test_restore_cli(svc, db, run_cli, tmp_path):
    """In place, through the CLI: refused without the flags, then ACME is replaced and OTHER untouched."""
    out, manifest, _ = _bundle(svc, db, tmp_path)
    svc.create_project("OTHER", "Other", {})
    svc.open_question("OTHER", "other's question")
    other_before = _counts(db, "OTHER")
    acme_before = _counts(db, "ACME")
    refused = run_cli("restore", out, ok=False)
    assert "--replace-project ACME --confirm ACME" in json.dumps(refused)
    dry = run_cli("restore", out, "--dry-run", "--replace-project", "ACME", "--confirm", "ACME")
    assert dry["dry_run"] is True and dry["replaced"] == "ACME"
    done = run_cli("restore", out, "--replace-project", "ACME", "--confirm", "ACME")
    assert done["replaced"] == "ACME" and done["replaced_by_key_only"] is False
    assert _counts(db, "OTHER") == other_before
    assert _counts(db, "ACME") == acme_before
    with db.connect() as conn:
        for sha in conn.execute("select distinct sha256 from evidence").fetchall():
            assert blobs.has(conn, sha["sha256"])


def test_final_verification_catches_corrupt_stored_blob(svc, db, svc_b, tmp_path, monkeypatch):
    """Bytes that went in wrong (whatever the cause) are caught by the recomputed hash, and nothing stays."""
    from assay.bundle import restore as restore_mod

    out, _, _ = _bundle(svc, db, tmp_path)
    before = _all_counts(svc_b.db)
    def bad_put(conn, sha, src):  # stores other bytes under the name, as a broken store would
        conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values (%s, 0, 'not the bytes')", (sha,))
        conn.execute("insert into evidence_blobs (sha256, size_bytes, chunk_count) values (%s, 13, 1)", (sha,))
        return True

    monkeypatch.setattr(restore_mod.blobs, "put", bad_put)
    with pytest.raises(QAError, match="does not hash"):
        restore(svc_b, out)
    assert _all_counts(svc_b.db) == before


def test_count_mismatch_rolls_back(svc, db, svc_b, tmp_path):
    out, manifest, _ = _bundle(svc, db, tmp_path)
    before = _all_counts(svc_b.db)
    bad = _rewrite(out, tmp_path / "bad.assay",
                   manifest=lambda d: d["counts"].update(questions=d["counts"]["questions"] + 1))
    with pytest.raises(QAError, match="verification failed.*questions"):
        restore(svc_b, bad)
    assert _all_counts(svc_b.db) == before


def test_self_references_inserted_parents_first(svc, db, svc_b, tmp_path, monkeypatch):
    """One row per statement: an execution whose id sorts first but points at a later one still goes in."""
    from assay.bundle import restore as restore_mod

    svc.create_project("ACME", "Acme", {})
    pid = _pids(db, "ACME")[0]
    with db.connect() as conn:
        conn.execute("insert into executions (id, project_id, key, seq, title, environment, created_by) values "
                     "('ffffffff-0000-0000-0000-000000000000', %s, 'ACME-E2', 2, 'p', 'qa', %s)", (pid, svc.actor.id))
        conn.execute("insert into executions (id, project_id, key, seq, title, environment, created_by, "
                     "parent_execution_id) values ('00000000-0000-0000-0000-000000000001', %s, 'ACME-E1', 1, 'c', "
                     "'qa', %s, 'ffffffff-0000-0000-0000-000000000000')", (pid, svc.actor.id))
    out = tmp_path / "acme.assay"
    backup(svc, out, ["ACME"], False)
    monkeypatch.setattr(restore_mod, "BATCH", 1)
    restore(svc_b, out)
    assert _counts(svc_b.db, "ACME")["executions"] == 2


def test_transform_applied_in_order(monkeypatch):
    from assay.bundle import transforms

    monkeypatch.setitem(transforms.TRANSFORMS, 30, lambda t, r: {("renamed" if k == "old" else k): v
                                                                 for k, v in r.items()})
    monkeypatch.setitem(transforms.TRANSFORMS, 31, lambda t, r: {**r, "v": 31})
    rows = [{"old": 1}, {"old": 2}, {"old": 3}]
    assert list(transforms.upgrade(iter(rows), "questions", 30, 32)) == [
        {"renamed": 1, "v": 31}, {"renamed": 2, "v": 31}, {"renamed": 3, "v": 31}]
    assert list(transforms.upgrade(iter([{"old": 1}]), "questions", 31, 32)) == [{"old": 1, "v": 31}]
    assert list(transforms.upgrade(iter([{"old": 1}]), "questions", 32, 32)) == [{"old": 1}]


def test_every_new_migration_has_a_transform_decision():
    from assay.bundle import transforms
    from assay.storage import migrate

    undecided = [n for n, _, _ in migrate._migrations() if n > transforms.MIN_BUNDLE_SCHEMA
                 and n not in transforms.TRANSFORMS and n not in transforms.NO_TRANSFORM_NEEDED]
    assert not undecided, f"migrations {undecided} need a TRANSFORMS entry or a NO_TRANSFORM_NEEDED reason"
    assert all(isinstance(why, str) and why for why in transforms.NO_TRANSFORM_NEEDED.values())


def test_restore_refuses_bad_blob_part_name(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)

    def rename(doc):
        sha = next(n for n in doc["parts"] if n.startswith("blobs/"))
        doc["parts"]["blobs/../x"] = doc["parts"].pop(sha)

    bad = _rewrite(out, tmp_path / "bad.assay", manifest=rename)
    with pytest.raises(QAError):
        restore(svc_b, bad)
    assert _counts(svc_b.db, "ACME")["projects"] == 0


def test_restore_uses_transforms(svc, db, svc_b, tmp_path, monkeypatch):
    from assay.bundle import restore as restore_mod, transforms

    out, _, _ = _bundle(svc, db, tmp_path)
    old = _rewrite(out, tmp_path / "old.assay", manifest=lambda d: d.update(schema_version=30))
    monkeypatch.setattr(restore_mod, "_schema_version", lambda conn: 31)
    monkeypatch.setitem(transforms.TRANSFORMS, 30,
                        lambda t, r: {**r, "probe": "filled"} if t == "questions" else r)
    with svc_b.db.connect() as conn:
        conn.execute("alter table questions add column probe text")
    try:
        result = restore(svc_b, old)
        assert result["schema_version"] == 30
        with svc_b.db.connect() as conn:
            probes = [r["probe"] for r in conn.execute("select probe from questions")]
        assert probes and set(probes) == {"filled"}
    finally:
        with svc_b.db.connect() as conn:
            conn.execute("alter table questions drop column if exists probe")


def test_pre_bundle_schema_refused(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    old = _rewrite(out, tmp_path / "old.assay", manifest=lambda d: d.update(schema_version=29))
    with pytest.raises(QAError, match=r"schema \(29\) predates bundles; back it up again with this Assay"):
        restore(svc_b, old)
    assert _counts(svc_b.db, "ACME")["projects"] == 0


# ---- final review fixes (Phase 5.1) -----------------------------------------------------------------------------------


def _cross_project_ref(svc, db):
    """ACME with a question, plus a relates_to ref from it to a test in OTHER (left out of an ACME-only bundle)."""
    svc.create_project("ACME", "Acme", {})
    svc.create_project("OTHER", "Other", {})
    q = svc.open_question("ACME", "what is shared?")
    from assay.models import Step
    t = svc.draft_test("OTHER", "Other test", "", [Step("a", "b")])
    with db.connect() as conn:
        conn.execute("insert into refs (project_id, from_kind, from_id, rel, to_kind, to_id, created_by) "
                     "select %s, 'question', %s, 'relates_to', 'test', %s, id from users limit 1",
                     (_pids(db, "ACME")[0], q.id, conn.execute("select id from tests where key = %s",
                                                               (t.key,)).fetchone()["id"]))


def test_restore_reports_what_the_bundle_left_out(svc, db, svc_b, tmp_path):
    _cross_project_ref(svc, db)
    out = tmp_path / "acme.assay"
    manifest = backup(svc, out, ["ACME"], False)
    assert manifest["omitted_refs"] == {"relates_to": 1}
    dry = restore(svc_b, out, dry_run=True)
    assert dry["omitted_refs"] == {"relates_to": 1} and dry["omitted_rows"] == {} and dry["blobs_missing"] == 0
    done = restore(svc_b, out)
    assert done["omitted_refs"] == {"relates_to": 1} and done["omitted_rows"] == {} and done["blobs_missing"] == 0


def test_restore_reports_missing_blobs_and_omitted_rows(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    bad = _rewrite(out, tmp_path / "m.assay", manifest=lambda d: (d["blobs"].update(missing=2),
                                                                  d.update(omitted_rows={"test_set_members": 3})))
    result = restore(svc_b, bad, dry_run=True)
    assert result["blobs_missing"] == 2 and result["omitted_rows"] == {"test_set_members": 3}
    worse = _rewrite(out, tmp_path / "w.assay", manifest=lambda d: d.update(omitted_refs=["nope"]))
    with pytest.raises(QAError, match="omitted_refs"):
        restore(svc_b, worse, dry_run=True)


def test_replace_confirm_names_the_target_key(svc, db, svc_b, tmp_path):
    """The target project holds the bundle's uid under another key: --confirm must name that key."""
    out, _, _ = _bundle(svc, db, tmp_path)
    with db.connect() as conn:
        uid = conn.execute("select uid from projects where key = 'ACME'").fetchone()["uid"]
    svc_b.create_project("RENAMED", "Renamed", {})
    with svc_b.db.connect() as conn:
        conn.execute("update projects set uid = %s where key = 'RENAMED'", (uid,))
    before = _all_counts(svc_b.db)
    with pytest.raises(QAError, match=r"--confirm RENAMED"):
        restore(svc_b, out, replace_project="ACME", confirm="ACME")
    assert _all_counts(svc_b.db) == before
    result = restore(svc_b, out, replace_project="ACME", confirm="RENAMED")
    assert result["replaced"] == "RENAMED"
    assert _pids(svc_b.db, "ACME") and not _pids(svc_b.db, "RENAMED")


def test_restore_ignores_concurrent_commits_in_other_projects(svc, db, svc_b, tmp_path, monkeypatch):
    """REPEATABLE READ: a commit in another project while the restore runs does not trip the unchanged check."""
    from assay.bundle import restore as restore_mod

    out, _, _ = _bundle(svc, db, tmp_path)
    svc_b.create_project("OTHER", "Other", {})
    real_put = restore_mod.blobs.put
    fired = []

    def put_and_commit_elsewhere(conn, sha, src):
        if not fired:
            fired.append(1)
            svc_b.open_question("OTHER", "asked while the restore runs")  # its own connection, committed
        return real_put(conn, sha, src)

    monkeypatch.setattr(restore_mod.blobs, "put", put_and_commit_elsewhere)
    result = restore(svc_b, out)
    assert fired and result["replaced"] is None
    with svc_b.db.connect() as conn:
        assert conn.execute("select count(*) n from questions where text = 'asked while the restore runs'"
                            ).fetchone()["n"] == 1


def test_other_projects_refusal_mentions_concurrent_activity(svc, db, svc_b, tmp_path, monkeypatch):
    from assay.bundle import restore as restore_mod

    out, _, _ = _bundle(svc, db, tmp_path)
    svc_b.create_project("OTHER", "Other", {})
    calls = []
    real = restore_mod._project_counts

    def skewed(conn, pids, tables):
        counts = real(conn, pids, tables)
        calls.append(1)
        if len(calls) == 3 and pids:  # the "after" pass of the other projects
            counts["questions"] += 1
        return counts

    monkeypatch.setattr(restore_mod, "_project_counts", skewed)
    with pytest.raises(QAError, match="concurrent"):
        restore(svc_b, out)


def test_malformed_bundles_are_invalid_and_rolled_back(svc, db, svc_b, tmp_path):
    out, _, _ = _bundle(svc, db, tmp_path)
    before = _all_counts(svc_b.db)
    # a non-dict parts entry
    bad = _rewrite(out, tmp_path / "p.assay", manifest=lambda d: d["parts"].update({"tables/questions.jsonl": 5}))
    with pytest.raises(QAError, match="bundle is malformed"):
        restore(svc_b, bad)
    # a self-reference value that is not hashable
    def corrupt(name, data):
        if name != "tables/executions.jsonl":
            return data
        rows = [json.loads(line) for line in data.splitlines() if line.strip()]
        rows[0]["parent_execution_id"] = ["x"]
        return b"".join(json.dumps(r).encode() + b"\n" for r in rows)

    bad = _rewrite(out, tmp_path / "s.assay", member=corrupt)
    with pytest.raises(QAError, match="bundle is malformed"):
        restore(svc_b, bad)
    # a JSON line that does not decode, found mid-restore
    bad = _rewrite(out, tmp_path / "j.assay",
                   member=lambda n, d: d + b"{not json\n" if n == "tables/questions.jsonl" else d,
                   manifest=lambda d: d["counts"].update(questions=d["counts"]["questions"] + 1))
    with pytest.raises(QAError, match="bundle is malformed"):
        restore(svc_b, bad)
    assert _all_counts(svc_b.db) == before


_ROUND_TRIP_SKIP = {("test_area_events", "id"), ("evidence_blobs", "created_at")}


def _table_rows(db, table) -> list[str]:
    """The project's rows of a table as sorted JSON, minus generated columns, per-database ids and user ids."""
    pids = _pids(db, "ACME")
    with db.connect() as conn:
        generated = {r["column_name"] for r in conn.execute(
            "select column_name from information_schema.columns where table_schema = 'public' "
            "and table_name = %s and is_generated = 'ALWAYS'", (table,))}
        users = {str(r["id"]): r["name"] for r in conn.execute("select id, name from users")}
        out = []
        for r in conn.execute(f"select to_jsonb(s) as j from ({registry.TABLES[table].project_sql}) s",
                              {"pids": pids}):
            row = {k: users.get(v, v) if isinstance(v, str) else v for k, v in r["j"].items()
                   if k not in generated and (table, k) not in _ROUND_TRIP_SKIP}
            out.append(json.dumps(row, sort_keys=True))
        return sorted(out)


def test_row_content_round_trip(svc, db, svc_b, tmp_path):
    """Every project table, restored into an empty database, holds the same row content as the source."""
    out, _, _ = _bundle(svc, db, tmp_path)
    restore(svc_b, out)
    tables = [n for n, t in registry.TABLES.items() if t.scope == "project"]
    assert len(tables) > 40
    for table in tables:
        a = _table_rows(db, table)
        assert a, f"{table} was not populated in the source"
        assert _table_rows(svc_b.db, table) == a, table


def test_transform_can_rename_table(svc, db, svc_b, tmp_path, monkeypatch):
    """A transform may rename a table: the manifest's names are mapped before they are compared with this Assay's."""
    from assay.bundle import transforms

    out, _, _ = _bundle(svc, db, tmp_path)
    old = tmp_path / "old.assay"
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(old, "w", zipfile.ZIP_DEFLATED) as zout:
        doc = json.loads(zin.read("manifest.json"))
        for info in zin.infolist():
            if info.filename == "manifest.json":
                continue
            name = "tables/old_name.jsonl" if info.filename == "tables/tests.jsonl" else info.filename
            zout.writestr(name, zin.read(info.filename))
        doc["parts"]["tables/old_name.jsonl"] = doc["parts"].pop("tables/tests.jsonl")
        doc["counts"]["old_name"] = doc["counts"].pop("tests")
        zout.writestr("manifest.json", json.dumps(doc))
    with pytest.raises(QAError):
        restore(svc_b, old)
    monkeypatch.setattr(transforms, "renamed_tables", lambda a, b: {"old_name": "tests"})
    result = restore(svc_b, old)
    assert result["counts"]["tests"] >= 1
    assert _counts(svc_b.db, "ACME")["tests"] == _counts(db, "ACME")["tests"]


def test_rename_onto_a_name_already_in_the_manifest_is_refused():
    from assay.bundle.restore import _renamed_manifest
    from assay.errors import Invalid

    m = {"counts": {"old_name": 1, "tests": 2}, "parts": {"tables/old_name.jsonl": "x", "tables/tests.jsonl": "y"}}
    with pytest.raises(Invalid, match="old_name.*tests"):
        _renamed_manifest(m, {"old_name": "tests"})
    only_old = {"counts": {"old_name": 1}, "parts": {"tables/old_name.jsonl": "x"}}
    assert _renamed_manifest(only_old, {"old_name": "tests"})["counts"] == {"tests": 1}
