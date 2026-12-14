"""The story-less path through the CLI only, as a separate process per command."""
import json
import subprocess
import sys
from pathlib import Path

from conftest import PNG_1X1

PLUGIN = Path(__file__).resolve().parent.parent


def test_story_less_path(db, qa_home, tmp_path):
    env = {"ASSAY_HOME": str(qa_home), "PATH": "/usr/bin:/bin"}

    def assay(*argv, ok=True):
        p = subprocess.run([sys.executable, "-m", "assay", *map(str, argv)], cwd=PLUGIN, env=env,
                           capture_output=True, text=True, timeout=120)
        out = json.loads(p.stdout)
        assert (p.returncode == 0) == ok, (argv, out, p.stderr)
        return out

    def write(name, data):
        f = tmp_path / name
        f.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return f

    assay("config", "set", "database_url", db.uri)
    assay("config", "set", "user.name", "tester")
    assay("project", "create", "ACME", "--name", "Acme Notes")
    assay("project", "use", "ACME")
    assay("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    assay("project", "set", "ACME", "roles.member.description", "regular user", "--base-version", 2)

    e = assay("explore", "start", "--env", "staging", "--role", "member")["exploration"]
    assert e["status"] == "awaiting_approval"
    assert assay("frontier", "claim", e["id"], ok=False)["error"]["code"] == "not_approved"
    assay("explore", "approve", e["id"])

    assay("frontier", "add", e["id"], "/notebooks", "--title", "Notebooks")
    assay("frontier", "add", e["id"], "/notebooks/1/share", "--title", "Share dialog")
    outside = assay("frontier", "add", e["id"], "https://help.example.test/", "--title", "Help")["entries"]
    assert outside[0]["status"] == "off_limits"
    claimed = assay("frontier", "claim", e["id"], "--limit", 5)["entries"]
    assert [c["title"] for c in claimed] == ["Notebooks", "Share dialog"]

    obs = assay("source", "add", "--kind", "observation", "--title", "Share dialog",
                "--origin", "https://staging.app.local/notebooks/1/share (staging, member)",
                "--content-file", write("obs.txt", "Share with: [email] [Share]\nShared with 1 person"))["source"]["id"]
    for c in claimed:
        assay("frontier", "mark", c["id"], "--exploration", e["id"], "--source", obs)

    area = assay("area", "propose", "Sharing", "--description", "Sharing notebooks")["area"]
    page = assay("kb", "propose", "--type", "page", "--title", "Share dialog", "--body-file", write("b.md", "Shares a notebook"),
                 "--cite", f"{obs}::Shared with 1 person", "--area", area["key"],
                 "--structured-file", write("s.json", {"how_to_reach": "Notebook › Share"}))["revision"]

    test = assay("test", "draft", "--file", write("t.json", {
        "title": "Share list shows recipients", "area_ref": area["key"],
        "steps": [{"action": "Open the share dialog", "expected": "Shows 'Shared with 1 person'", "basis": "observed"}]}))["test"]
    assay("test", "review-skip", test["key"])
    rnd = assay("trial", "start", "--env", "staging", "--test", test["key"], "--goal", "learn sharing")["round"]
    run = assay("run", "start", test["key"], "--version", 1, "--env", "staging", "--trial", "--round", rnd["key"])["run"]
    assay("run", "video", run["id"], "unavailable", "--reason", "staging has no recorder")
    shot = tmp_path / "s.png"
    shot.write_bytes(PNG_1X1)
    assay("run", "evidence", run["id"], shot, "--label", "share dialog", "--step", 1, "--kind", "screenshot")
    assay("run", "step", run["id"], 1, "--status", "passed", "--actual", "the dialog showed Shared with 1 person")
    assay("run", "finish", run["id"], "--verdict", "runnable", "--actual-file", write("a.txt", "Shared with 1 person"))

    assert assay("test", "approve", test["key"], "--version", 1, ok=False)["error"]["code"] == "not_approved"
    assert assay("test", "approve", test["key"], "--version", 1, "--accept-observed")["test"]["status"] == "approved"

    review = assay("review", "area", area["key"])
    assert review["knowledge"]["page"][0]["title"] == "Share dialog"
    assert review["tests"][0]["latest_trial"] == "runnable"
    out = assay("review", "confirm", area["key"], "--base-version", 1, "--reviewed-at", review["reviewed_at"])
    assert out["confirmed"] == [page["item_id"]]
    assert assay("area", "show", area["key"])["area"]["status"] == "confirmed"

    assert assay("run", "list")["runs"] == []
    assay("explore", "finish", e["id"], "--counts", '{"explored": 2}')
