"""The stage-1 path through the CLI only, as a separate process per command."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
EXAMPLE = PLUGIN.parent / "examples" / "acme-notes"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@pytest.fixture
def youtrack():
    issue = (EXAMPLE / "youtrack-ACME-12.json").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/api/issues/ACME-12") and self.headers.get("Authorization") == "Bearer tok":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(issue)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_stage1_path(db, qa_home, youtrack, tmp_path):
    env = {"ASSAY_HOME": str(qa_home), "ASSAY_SECRET_YOUTRACK": "tok", "PATH": "/usr/bin:/bin"}

    def qa(*argv, ok=True):
        p = subprocess.run([sys.executable, "-m", "assay", *map(str, argv)], cwd=PLUGIN, env=env,
                           capture_output=True, text=True, timeout=120)
        out = json.loads(p.stdout)
        assert (p.returncode == 0) == ok, (argv, out, p.stderr)
        return out

    qa("config", "set", "database_url", db.uri)
    qa("config", "set", "user.name", "first-tester")
    qa("project", "create", "ACME", "--name", "Acme Notes")
    qa("project", "use", "ACME")
    for i, (path, value) in enumerate([("tracker.type", "youtrack"), ("tracker.base_url", youtrack),
                                       ("tracker.token_alias", "youtrack"), ("browser_driver", "cli")], start=1):
        qa("project", "set", "ACME", path, value, "--base-version", i)

    doc = qa("kb", "ingest", EXAMPLE / "docs" / "sharing.md")["source"]
    story = qa("story", "fetch", "ACME-12")
    assert story["issue"]["status"] == "In Progress"

    body = tmp_path / "rule.md"
    body.write_text("Only the owner can share; editors cannot.", encoding="utf-8")
    rule = qa("kb", "propose", "--type", "domain_rule", "--title", "Only owners share", "--body-file", body,
              "--cite", f"{doc['id']}::Only the owner can share a notebook.")["revision"]
    qa("question", "open", "Can an editor re-share a notebook?", "--source", story["source_id"],
       "--knowledge", rule["item_id"])

    t = tmp_path / "t.json"
    t.write_text(json.dumps({"title": "Owner shares a notebook as Reader", "story_ref": "ACME-12",
                             "knowledge": [rule["id"]],
                             "steps": [{"action": "Share with member@example.test as Reader",
                                        "expected": "Share list shows 'Shared with 1 person'"}]}), encoding="utf-8")
    test = qa("test", "draft", "--file", t)["test"]
    qa("test", "approve", test["key"], "--version", 1)
    run = qa("run", "start", test["key"], "--version", 1, "--env", "local", "--driver", "cli")["run"]
    shot = tmp_path / "step-1.png"
    shot.write_bytes(PNG)
    qa("run", "video", run["id"], "started")
    qa("run", "evidence", run["id"], shot, "--label", "step 1: share list", "--step", 1, "--kind", "screenshot")
    actual = tmp_path / "actual.md"
    actual.write_text("Share list shows 'Shared with 1 person'", encoding="utf-8")
    qa("run", "step", run["id"], 1, "--status", "passed", "--actual", "the share list showed one person")
    qa("run", "finish", run["id"], "--verdict", "pass", "--actual-file", actual)

    t.write_text(json.dumps({"steps": [{"action": "Share with member@example.test as Editor",
                                        "expected": "Share list shows 'Shared with 1 person'"}]}), encoding="utf-8")
    qa("test", "revise", test["key"], "--base-version", 1, "--file", t)
    qa("test", "approve", test["key"], "--version", 2)

    qa("config", "set", "user.name", "second-tester")
    first = qa("run", "show", run["id"])["run"]
    assert (first["test_version"], first["verdict"], first["author"]) == (1, "pass", "first-tester")
    assert first["evidence"][0]["label"] == "step 1: share list"
    v1 = qa("test", "show", test["key"], "--version", 1)["test"]
    assert v1["steps"][0]["action"].endswith("as Reader") and v1["knowledge_revision_ids"] == [rule["id"]]
    assert qa("test", "show", test["key"])["test"]["version"] == 2
    assert len(qa("question", "list")["questions"]) == 1
