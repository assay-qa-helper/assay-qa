"""assay backup: a registry-driven export of whole projects into a .assay bundle."""
from __future__ import annotations

import hashlib
import json
import zipfile

import pytest

from assay import config, paths
from assay.bundle import backup as backup_mod
from assay.bundle.backup import backup
from assay.bundle.format import BundleReader
from assay.errors import Invalid
from assay.models import RefTarget, Step
from assay.storage import registry

SECRET = "s3cr3t-VALUE-123"


def _seed(svc):
    svc.create_project("ACME", "Acme", {})
    svc.create_project("OTHER", "Other", {})
    q = svc.open_question("ACME", "what is shared?")
    t = svc.draft_test("OTHER", "Other test", "", [Step("a", "b")])
    return q, t


def _left(tmp_path):
    """File names in tmp_path other than the test's ASSAY_HOME."""
    return sorted(p.name for p in tmp_path.iterdir() if p.name != "qa-home")


def _ids(db, key):
    with db.connect() as conn:
        return conn.execute("select id from projects where key = %s", (key,)).fetchone()["id"]


def _rows(path, table):
    with BundleReader(path) as r:
        return list(r.rows(table))


def test_backup_project_contents(svc, db, tmp_path):
    q, t = _seed(svc)
    with db.connect() as conn:
        pid = _ids(db, "ACME")
        conn.execute("insert into refs (project_id, from_kind, from_id, rel, to_kind, to_id, created_by) "
                     "select %s, 'question', %s, 'relates_to', 'test', %s, id from users limit 1",
                     (pid, q.id, conn.execute("select id from tests where key = %s", (t.key,)).fetchone()["id"]))
        # a ref inside ACME is kept
        conn.execute("insert into refs (project_id, from_kind, from_id, rel, to_kind, to_id, created_by) "
                     "select %s, 'question', %s, 'about', 'question', %s, id from users limit 1", (pid, q.id, q.id))
        conn.execute("insert into users (name, email, is_local) values ('stranger', 'x@y.z', false)")
    out = tmp_path / "acme.assay"
    manifest = backup(svc, out, ["ACME"], False)
    assert manifest["omitted_refs"] == {"relates_to": 1}
    with db.connect() as conn:
        uid = str(conn.execute("select uid from projects where key = 'ACME'").fetchone()["uid"])
    assert manifest["projects"] == [{"key": "ACME", "uid": uid, "name": "Acme"}]
    assert uid != str(pid)
    assert [r["key"] for r in _rows(out, "projects")] == ["ACME"]
    assert [r["text"] for r in _rows(out, "questions")] == ["what is shared?"]
    assert _rows(out, "tests") == []
    assert len(_rows(out, "refs")) == 1
    users = _rows(out, "users")
    assert [u["name"] for u in users] == ["tester"]
    assert set(users[0]) == {"id", "name", "email", "is_local"}
    with db.connect() as conn:
        for table, n in manifest["counts"].items():
            if table == "questions":
                n_db = conn.execute("select count(*) n from questions where project_id = %s", (pid,)).fetchone()["n"]
                assert n == n_db == 1
        assert manifest["counts"]["refs"] == 1
    for table, n in manifest["counts"].items():
        assert len(_rows(out, table)) == n, table
    assert manifest["source_db_uid"]
    assert manifest["schema_version"] >= 30
    with BundleReader(out) as r:
        assert r.verify_parts() == []


def test_backup_all_includes_every_project(svc, db, tmp_path):
    _seed(svc)
    out = tmp_path / "all.assay"
    manifest = backup(svc, out, None, True)
    assert sorted(p["key"] for p in manifest["projects"]) == ["ACME", "OTHER"]
    assert sorted(r["key"] for r in _rows(out, "projects")) == ["ACME", "OTHER"]
    assert manifest["omitted_refs"] == {} and manifest["omitted_rows"] == {}
    with db.connect() as conn:
        for table, n in manifest["counts"].items():
            assert n == conn.execute(f"select count(*) n from {table}").fetchone()["n"], table


def test_backup_every_registry_table_populated(svc, project, db, tmp_path):
    """Two fully populated projects: the ACME bundle holds exactly ACME's rows in every table, nothing is omitted."""
    from tests.test_registry import _populate

    svc.create_project("OTHER", "Other", {})
    shared = b"a screenshot both projects hold"
    sha = hashlib.sha256(shared).hexdigest()
    with db.connect() as conn:
        ids = {r["key"]: r["id"] for r in conn.execute("select id, key from projects")}
        exp = _populate(conn, ids["ACME"], svc.actor.id, sha, shared)
        _populate(conn, ids["OTHER"], svc.actor.id, sha, shared)
    out = tmp_path / "full.assay"
    manifest = backup(svc, out, ["ACME"], False)
    assert manifest["omitted_rows"] == {} and manifest["omitted_refs"] == {}
    for table, keys in exp.items():
        if table in ("evidence_blobs", "evidence_blob_chunks"):
            continue  # the bytes travel as blobs/
        assert manifest["counts"][table] == len(keys), table
    assert manifest["blobs"]["count"] == 2
    assert [u["name"] for u in _rows(out, "users")] == ["tester"]
    with BundleReader(out) as r:
        assert r.verify_parts() == []


def test_backup_needs_exactly_one_selector(svc, tmp_path):
    _seed(svc)
    with pytest.raises(Invalid):
        backup(svc, tmp_path / "a.assay", None, False)
    with pytest.raises(Invalid):
        backup(svc, tmp_path / "a.assay", ["ACME"], True)


def test_backup_omits_rows_that_point_outside_the_bundle(svc, db, tmp_path):
    """A set member whose test lives in another project would break restore: omitted and counted."""
    _seed(svc)
    with db.connect() as conn:
        pid = _ids(db, "ACME")
        uid = conn.execute("select id from users limit 1").fetchone()["id"]
        other_test = conn.execute("select id from tests limit 1").fetchone()["id"]
        sid = conn.execute("insert into test_sets (project_id, key, seq, name, created_by) "
                           "values (%s, 'ACME-S1', 1, 's', %s) returning id", (pid, uid)).fetchone()["id"]
        conn.execute("insert into test_set_members (set_id, test_id, added_by) values (%s, %s, %s)",
                     (sid, other_test, uid))
    manifest = backup(svc, tmp_path / "a.assay", ["ACME"], False)
    assert manifest["omitted_rows"] == {"test_set_members": 1}
    assert manifest["counts"]["test_set_members"] == 0
    assert manifest["counts"]["test_sets"] == 1


def test_backup_refuses_secret(svc, tmp_path):
    svc.create_project("ACME", "Acme", {})
    config.set_secret("tracker_token", SECRET)
    svc.open_question("ACME", f"the token is {SECRET} apparently")
    out = tmp_path / "x.assay"
    with pytest.raises(Invalid) as exc:
        backup(svc, out, ["ACME"], False)
    assert "questions.text" in str(exc.value)
    assert SECRET not in str(exc.value)
    assert _left(tmp_path) == []


def test_backup_refuses_secret_inside_json(svc, db, tmp_path):
    svc.create_project("ACME", "Acme", {})
    config.set_secret("tracker_token", SECRET)
    with db.connect() as conn:
        conn.execute("update projects set settings = %s::jsonb", (json.dumps({"a": [{"b": f"x{SECRET}"}]}),))
    with pytest.raises(Invalid) as exc:
        backup(svc, tmp_path / "x.assay", ["ACME"], False)
    assert "projects.settings" in str(exc.value) and SECRET not in str(exc.value)
    assert _left(tmp_path) == []


def test_backup_refuses_secret_in_json_key(svc, db, tmp_path):
    svc.create_project("ACME", "Acme", {})
    config.set_secret("tracker_token", SECRET)
    with db.connect() as conn:
        conn.execute("update projects set settings = %s::jsonb", (json.dumps({f"k-{SECRET}": 1}),))
    with pytest.raises(Invalid) as exc:
        backup(svc, tmp_path / "x.assay", ["ACME"], False)
    assert "projects.settings" in str(exc.value) and SECRET not in str(exc.value)
    assert _left(tmp_path) == []


def test_backup_refuses_secret_in_a_user_row(svc, db, tmp_path):
    svc.create_project("ACME", "Acme", {})
    svc.open_question("ACME", "q")
    config.set_secret("tracker_token", SECRET)
    with db.connect() as conn:
        conn.execute("update users set email = %s", (f"{SECRET}@x.io",))
    with pytest.raises(Invalid) as exc:
        backup(svc, tmp_path / "x.assay", ["ACME"], False)
    assert "users.email" in str(exc.value) and SECRET not in str(exc.value)
    assert _left(tmp_path) == []


def test_backup_refuses_corrupt_blob(svc, db, project, tmp_path):
    sha = hashlib.sha256(b"what it should be").hexdigest()
    with db.connect() as conn:
        conn.execute("insert into evidence_blob_chunks (sha256, seq, data) values (%s, 0, %s)", (sha, b"damaged"))
        conn.execute("insert into evidence_blobs (sha256, size_bytes, chunk_count) values (%s, 7, 1)", (sha,))
        conn.execute("insert into evidence (project_id, label, sha256, path, size_bytes, media_type, kind) "
                     "values (%s, 'x', %s, '/nowhere', 7, 'image/png', 'screenshot')", (_ids(db, "ACME"), sha))
    with pytest.raises(Invalid) as exc:
        backup(svc, tmp_path / "c.assay", ["ACME"], False)
    assert "corrupt" in str(exc.value) and sha in str(exc.value)
    assert _left(tmp_path) == []


def test_reader_refuses_oversized_line(tmp_path, monkeypatch):
    from assay.bundle import format as fmt

    path = tmp_path / "b.assay"
    with fmt.BundleWriter(path) as w:
        with w.part("tables/t.jsonl") as f:
            f.write(b'{"a":"' + b"x" * 200 + b'"}\n')
        w.finish({"format_version": fmt.FORMAT_VERSION})
    monkeypatch.setattr(fmt, "MAX_LINE", 100)
    with fmt.BundleReader(path) as r:
        with pytest.raises(Invalid):
            list(r.rows("t"))


def test_no_secrets_means_no_scanning(svc, tmp_path, monkeypatch):
    svc.create_project("ACME", "Acme", {})
    monkeypatch.setattr(backup_mod, "_contains", lambda *a: pytest.fail("scanned without secrets"))
    backup(svc, tmp_path / "x.assay", ["ACME"], False)


def test_backup_never_contains_config_or_secrets(svc, tmp_path):
    _seed(svc)
    config.set_secret("tracker_token", SECRET)
    out = tmp_path / "a.assay"
    backup(svc, out, None, True)
    with zipfile.ZipFile(out) as z:
        for name in z.namelist():
            assert name == "manifest.json" or name.startswith(("tables/", "blobs/")), name
            assert SECRET.encode() not in z.read(name)
    assert _left(tmp_path) == ["a.assay"]


def test_backup_includes_loose_and_run_blobs(svc, project, tmp_path):
    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    folder = paths.tmp_dir() / str(run.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "step-1.png").write_bytes(b"run-bytes-1")
    ev1 = svc.add_evidence(run.id, folder / "step-1.png", "run shot", 1, "screenshot")
    loose = tmp_path / "loose.png"
    loose.write_bytes(b"loose-bytes-2")
    ev2 = svc.add_loose_evidence("ACME", loose, "loose shot", "screenshot")
    out = tmp_path / "e.assay"
    manifest = backup(svc, out, ["ACME"], False)
    assert manifest["blobs"]["count"] == 2
    assert manifest["blobs"]["bytes"] == len(b"run-bytes-1") + len(b"loose-bytes-2")
    with BundleReader(out) as r:
        for ev, data in ((ev1, b"run-bytes-1"), (ev2, b"loose-bytes-2")):
            sha = hashlib.sha256(data).hexdigest()
            assert ev.sha256 == sha
            assert r.blob(sha).read() == data
            assert r.manifest["parts"][f"blobs/{sha}"]["sha256"] == sha
        assert len(list(r.rows("evidence"))) == 2
        assert r.verify_parts() == []


def test_backup_refuses_missing_evidence(svc, db, project, tmp_path):
    with db.connect() as conn:
        pid = _ids(db, "ACME")
        conn.execute("insert into evidence (project_id, label, sha256, path, size_bytes, media_type, kind) "
                     "values (%s, 'gone', %s, '/nowhere', 1, 'image/png', 'screenshot')", (pid, "a" * 64))
    with pytest.raises(Invalid):
        backup(svc, tmp_path / "m.assay", ["ACME"], False)
    assert _left(tmp_path) == []
    manifest = backup(svc, tmp_path / "m.assay", ["ACME"], False, allow_missing_evidence=True)
    assert manifest["blobs"]["missing"] == 1


def test_backup_cli(run_cli, svc, tmp_path):
    _seed(svc)
    out = tmp_path / "c.assay"
    res = run_cli("backup", "--project", "ACME", "--out", str(out))
    assert out.exists() and res["counts"]["projects"] == 1
    res = run_cli("backup", "--all", "--out", str(tmp_path / "d.assay"))
    assert res["counts"]["projects"] == 2
    run_cli("backup", "--out", str(tmp_path / "e.assay"), ok=False)


def test_assay_meta_is_excluded_and_unique(db):
    assert registry.TABLES["assay_meta"].scope == "excluded"
    with db.connect() as conn:
        conn.execute("insert into assay_meta (key, value) values ('db_uid', 'u') on conflict do nothing")
        assert conn.execute("select count(*) n from assay_meta where key = 'db_uid'").fetchone()["n"] == 1


def test_backup_refuses_to_overwrite_unless_forced(svc, tmp_path):
    _seed(svc)
    out = tmp_path / "acme.assay"
    out.write_bytes(b"precious")
    with pytest.raises(Invalid, match="--force"):
        backup(svc, out, ["ACME"], False)
    assert out.read_bytes() == b"precious"
    backup(svc, out, ["ACME"], False, force=True)
    assert zipfile.is_zipfile(out)


def test_backup_cli_force(svc, run_cli, tmp_path):
    _seed(svc)
    out = tmp_path / "acme.assay"
    run_cli("backup", "--project", "ACME", "--out", out)
    refused = run_cli("backup", "--project", "ACME", "--out", out, ok=False)
    assert "--force" in json.dumps(refused)
    run_cli("backup", "--project", "ACME", "--out", out, "--force")
