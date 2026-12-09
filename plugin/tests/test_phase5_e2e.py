"""Phase 5 Part A acceptance: evidence bytes live in the database, a switch syncs them first, and the UI serves them
from the database after the disk cache is gone. Moving data between databases is Part B's acceptance, not this one."""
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
