"""Phase 5 Part A acceptance: evidence bytes live in the database, a switch syncs them first, and the UI serves them
from the database after the disk cache is gone. Moving data between databases is Part B's acceptance, not this one."""
import hashlib
import json
import shutil
from urllib.parse import urlsplit, urlunsplit

import psycopg

from assay import config, dbswitch, paths
from assay.models import Step
from assay.storage import blobs
from assay.ui.server import UIServer
from test_ui_server import get, js, login

PNG_A = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f"
                      "0005fe02fea7d6050f0000000049454e44ae426082")
PNG_B = PNG_A + b"\x00loose"  # a different blob (trailing bytes after IEND)


def _other_database(pg_uri: str, name: str) -> str:
    p = urlsplit(pg_uri)
    if "dbname=" in p.query:
        query = "&".join("dbname=" + name if kv.startswith("dbname=") else kv for kv in p.query.split("&"))
        return urlunsplit((p.scheme, p.netloc, p.path, query, p.fragment))
    return urlunsplit((p.scheme, p.netloc, "/" + name, p.query, p.fragment))


def test_evidence_served_from_db_and_switch(svc, project, db, pg_uri, run_cli, tmp_path):
    shot, loose = tmp_path / "shot.png", tmp_path / "loose.png"
    shot.write_bytes(PNG_A)
    loose.write_bytes(PNG_B)
    t = svc.draft_test("ACME", "Share a note", "", [Step("Share", "Shared", basis="rule")], story_ref="ACME-1")
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    run_ev = svc.add_evidence(run.id, shot, "after share")
    loose_ev = svc.add_loose_evidence("ACME", loose, "explorer view")
    question = svc.open_question("ACME", "Is the share list sorted?", evidence_ids=[loose_ev.id])

    # One blob row disappears from the database: only this machine's cache still has its bytes.
    with db.connect() as conn:
        conn.execute("delete from evidence_blobs where sha256 = %s", (loose_ev.sha256,))
        assert not blobs.has(conn, loose_ev.sha256) and blobs.has(conn, run_ev.sha256)

    other_url = _other_database(pg_uri, "assay_b")
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute("drop database if exists assay_b")
        admin.execute("create database assay_b")
    try:
        switched = dbswitch.use("remote", url=other_url)
        # it synced first: the blob is back in the database we left
        with db.connect() as conn:
            assert blobs.has(conn, loose_ev.sha256)
        assert switched["to"]["url"] == dbswitch.redact(other_url) != dbswitch.redact(pg_uri)
        assert dbswitch.status(config.load())["url"] == dbswitch.redact(other_url)
        assert config.load()["database_url"] == other_url

        back = dbswitch.use("previous")
        assert back["to"]["url"] == dbswitch.redact(pg_uri)
        assert config.load()["database_url"] == pg_uri

        shutil.rmtree(paths.evidence_dir())  # no disk cache: every byte must come from the database
        srv = UIServer(lambda: svc)
        port = srv.start()
        try:
            cookie = login(srv, port)
            for ev, data in ((run_ev, PNG_A), (loose_ev, PNG_B)):
                resp, payload = get(port, f"/api/evidence/{ev.id}", cookie)
                assert resp.status == 200 and payload == data, ev.label
            resp, payload = get(port, "/api/p/ACME/approvals", cookie)
            assert resp.status == 200
            questions = js(payload)["questions"]
            assert [q["id"] for q in questions] == [str(question.id)]
            strip = questions[0]["evidence"]
            assert [(e["id"], e["label"], e["via"]) for e in strip] == [(str(loose_ev.id), "explorer view", "question")]
            resp, payload = get(port, "/api/db", cookie)
            assert resp.status == 200 and js(payload)["blob_bytes"] > 0
        finally:
            srv.stop()
    finally:
        with psycopg.connect(pg_uri, autocommit=True) as admin:
            admin.execute("drop database if exists assay_b with (force)")


# ---- Part B: backup on one server, restore into another, the UI on the second ----------------------------------------


def _seed_two_projects(svc, db, tmp_path):
    """Two projects on server A: runs with screenshot, video and page-HTML evidence; a question with loose evidence;
    knowledge and refs in every table (the registry's populate helper)."""
    from tests.test_registry import _populate

    svc.create_project("ACME", "Acme Notes", {})
    svc.create_project("BETA", "Beta", {})
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        shared = b"shared bytes"
        _populate(conn, pid, svc.actor.id, hashlib.sha256(shared).hexdigest(), shared)
    files = {}
    for name, data in (("shot.png", PNG_A), ("loose.png", PNG_B),
                       ("clip.webm", (b"fake-video-" * 1024)[:1024] * 5120),  # 5 MiB
                       ("page.html", b"<html><body><h1>Saved</h1><script>alert(1)</script></body></html>")):
        files[name] = tmp_path / name
        files[name].write_bytes(data)
    out = {}
    for key in ("ACME", "BETA"):
        t = svc.draft_test(key, f"Share a note {key}", "", [Step("Share", "Shared", basis="rule")],
                           story_ref=f"{key}-1")
        svc.approve_test(t.key, 1)
        run = svc.start_run(t.key, 1, "local")
        evs = {n: svc.add_evidence(run.id, files[n], n, 1 if n == "shot.png" else None)
               for n in ("shot.png", "clip.webm", "page.html")}
        out[key] = (run, evs)
    loose = svc.add_loose_evidence("ACME", files["loose.png"], "explorer view")
    question = svc.open_question("ACME", "Is the share list sorted?", evidence_ids=[loose.id])
    return out, loose, question


def _table_state(database):
    from test_restore import _all_counts, _blob_hashes

    return _all_counts(database), _blob_hashes(database)


def test_spec_acceptance_round_trip_two_servers(svc, db, db_b, pg_uri, pg_uri_b, run_cli, tmp_path):
    from assay.service import Service

    runs, loose, question = _seed_two_projects(svc, db, tmp_path)
    bundle = tmp_path / "x.assay"
    backed = run_cli("backup", "--all", "--out", bundle)
    assert bundle.is_file() and {p["key"] for p in backed["projects"]} == {"ACME", "BETA"}
    state_a = _table_state(db)

    switched = run_cli("db", "use", "remote", "--url", pg_uri_b)
    assert config.load()["database_url"] == pg_uri_b and switched["to"]["url"] == dbswitch.redact(pg_uri_b)
    restored = run_cli("restore", bundle)
    assert restored["dry_run"] is False and restored["replaced"] is None

    state_b = _table_state(db_b)
    assert state_b[0] == state_a[0]
    assert state_b[1] == state_a[1] and len(state_a[1]) >= 4  # every blob, same hash

    svc_b = Service.for_local_user(db_b, "tester")
    shutil.rmtree(paths.evidence_dir(), ignore_errors=True)  # no disk cache: bytes come from server B
    srv = UIServer(lambda: svc_b)
    port = srv.start()
    try:
        cookie = login(srv, port)
        for key, (run, evs) in runs.items():
            resp, payload = get(port, f"/api/runs/{run.id}", cookie)
            assert resp.status == 200
            listed = {e["label"]: e for e in js(payload)["run"]["evidence"]}
            assert set(listed) == {"shot.png", "clip.webm", "page.html"}, key
            for name, ev in evs.items():
                if name == "page.html":
                    continue
                resp, body = get(port, f"/api/evidence/{ev.id}", cookie)
                assert resp.status == 200 and hashlib.sha256(body).hexdigest() == ev.sha256, name
                assert len(body) == ev.size_bytes
            html = evs["page.html"]
            resp, body = get(port, f"/api/evidence/{html.id}/view", cookie)
            assert resp.status == 200
            assert resp.getheader("Content-Security-Policy") == (
                "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'")
            assert resp.getheader("Content-Type") == "text/html; charset=utf-8"
            assert resp.getheader("X-Content-Type-Options") == "nosniff"
            assert b"alert(1)" not in body and b"<h1>Saved</h1>" in body
        resp, payload = get(port, "/api/p/ACME/approvals", cookie)
        assert resp.status == 200
        questions = js(payload)["questions"]
        mine = [q for q in questions if q["id"] == str(question.id)]  # (the populate helper adds one of its own)
        assert len(mine) == 1
        assert [(e["id"], e["label"]) for e in mine[0]["evidence"]] == [(str(loose.id), "explorer view")]
        resp, body = get(port, f"/api/evidence/{loose.id}", cookie)
        assert resp.status == 200 and body == PNG_B
    finally:
        srv.stop()


def test_spec_acceptance_non_empty_refused(svc, db, db_b, pg_uri_b, run_cli, tmp_path):
    _seed_two_projects(svc, db, tmp_path)
    bundle = tmp_path / "x.assay"
    run_cli("backup", "--all", "--out", bundle)
    run_cli("db", "use", "remote", "--url", pg_uri_b)
    run_cli("restore", bundle)
    before = _table_state(db_b)
    refused = run_cli("restore", bundle, ok=False)
    assert "already exists" in json.dumps(refused)
    assert _table_state(db_b) == before


def test_spec_acceptance_secret_refused(svc, project, db, run_cli, tmp_path):
    from assay.models import Citation

    src = svc.add_source("ACME", "document", "Spec", "Only the owner can share", "spec.md")
    svc.propose_knowledge("ACME", "domain_rule", "Sharing", "Owners share", [Citation(src.id, "Only the owner can share")])
    secret = "s3cr3t-VALUE-4711"
    config.set_secret("tracker_token", secret)
    with db.connect() as conn:  # a quote that carries the secret (it was stored before the secret was known)
        conn.execute("update citations set quote = quote || %s", (" " + secret,))
    out = tmp_path / "x.assay"
    refused = run_cli("backup", "--all", "--out", out, ok=False)
    assert "citations.quote" in json.dumps(refused) and secret not in json.dumps(refused)
    assert not list(tmp_path.glob("x.assay*"))
