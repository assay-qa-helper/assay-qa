"""`assay ci prepare` and `ci publish` are host-neutral: the host is recorded in the state and picks the client."""
import json

import pytest

from assay import ci, code_hosts, plugin_config, trackers
from assay.service import Service
from assay.trackers import TrackerType

REPO = "o/app.js"
OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "https://yt.example.test",
        "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "perm:abc"}


@pytest.fixture
def local(qa_home, db, monkeypatch):
    svc = Service.for_local_user(db, "tester")
    monkeypatch.setattr(ci, "_backend", lambda: svc)
    return svc


class FakeClient:
    def __init__(self):
        self.upserts = []

    def find(self, pr, marker):
        return None

    def edit(self, comment_id, body):
        return "edited"

    def upsert(self, pr, body, marker):
        self.upserts.append((pr, marker))
        return "https://fake.test/c/1"

    def commit_status(self, sha, state, context, description, target_url=None):
        return True


class FakeHost:
    def __init__(self, client):
        self.client = client

    def comment_client(self, repo):
        return self.client


@pytest.fixture
def fakehost():
    client = FakeClient()
    code_hosts.register(code_hosts.HostType("fakehost", "Fake", "!", ("FAKE_TOKEN",),
                                            make=lambda **kw: FakeHost(client), parse_url=lambda text: None))
    yield client
    code_hosts.unregister("fakehost")


def prepare(env, tmp_path, **kw):
    return ci.prepare(env, tmp_path / "ws", REPO, 7, "abc123", **kw)


def test_github_state_and_repos_entry_have_no_host_key(local, tmp_path):
    state = prepare(dict(OPTS), tmp_path)
    assert "host" not in state
    repos = local.get_project("ACME").settings["code"]["repos"]
    assert repos["app.js"] == {"path": str(tmp_path / "ws"), "remote": REPO}


def test_non_github_host_is_recorded(local, tmp_path, fakehost):
    state = prepare(dict(OPTS), tmp_path, host="fakehost")
    assert state["host"] == "fakehost"
    assert local.get_project("ACME").settings["code"]["repos"]["app.js"]["host"] == "fakehost"


def test_failed_state_records_the_host(local, tmp_path, fakehost):
    with pytest.raises(Exception):
        prepare({}, tmp_path, host="fakehost")
    assert json.loads(ci.state_file().read_text())["host"] == "fakehost"


def test_publish_uses_the_state_hosts_comment_client(local, tmp_path, fakehost):
    state = {"mode": "failed", "reason": "boom", "repo": REPO, "pr": 7, "head_sha": "abc123",
             "started_at": "2026-01-01T00:00:00+00:00", "host": "fakehost"}
    ci.publish(None, state, "tok", tmp_path / "out")
    assert fakehost.upserts and fakehost.upserts[0][0] == 7


def test_publish_reads_the_hosts_token_variable(run_cli, qa_home, monkeypatch, fakehost):
    monkeypatch.delenv("FAKE_TOKEN", raising=False)
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps({"mode": "failed", "reason": None, "repo": REPO, "pr": 7,
                                           "head_sha": "abc", "started_at": "x", "host": "fakehost"}))
    out = run_cli("ci", "publish", "--out", "/tmp/unused-ci-host-out", ok=False)
    assert "FAKE_TOKEN is not set" in json.dumps(out)


def test_github_missing_token_message_is_unchanged(run_cli, qa_home, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps({"mode": "failed", "reason": None, "repo": REPO, "pr": 7,
                                           "head_sha": "abc", "started_at": "x"}))
    out = run_cli("ci", "publish", "--out", "/tmp/unused-ci-host-out", ok=False)
    assert "GITHUB_TOKEN is not set" in json.dumps(out)


def test_tracker_url_not_required_when_the_type_has_a_default(local, tmp_path, monkeypatch):
    real = trackers.get("youtrack")
    fake = TrackerType(name="faketracker", label="Fake", default_token_alias="faketracker",
                       default_base_url="https://fake.test", needs_email=False, mcp_hints=(), keys=real.keys,
                       make_connector=real.make_connector)
    trackers.register(fake)
    monkeypatch.setattr(plugin_config, "SUPPORTED_TRACKERS", trackers.names())
    monkeypatch.setattr(plugin_config, "API_TRACKERS", trackers.api_names())
    try:
        env = {k: v for k, v in OPTS.items() if k != "CLAUDE_PLUGIN_OPTION_TRACKER_URL"}
        env["CLAUDE_PLUGIN_OPTION_TRACKER"] = "faketracker"
        state = prepare(env, tmp_path)
        assert state["project"] == "ACME"
    finally:
        trackers.unregister("faketracker")


def test_tracker_url_still_required_without_a_default(local, tmp_path):
    env = {k: v for k, v in OPTS.items() if k != "CLAUDE_PLUGIN_OPTION_TRACKER_URL"}
    with pytest.raises(Exception, match="tracker-url is not set"):
        prepare(env, tmp_path)


def test_prepare_rejects_an_unknown_host(run_cli, tmp_path):
    out = run_cli("ci", "prepare", "--workspace", str(tmp_path), "--repo", REPO, "--pr", 7, "--head-sha", "abc",
                  "--host", "nosuchhost", ok=False)
    assert out["error"]["code"] == "invalid"
