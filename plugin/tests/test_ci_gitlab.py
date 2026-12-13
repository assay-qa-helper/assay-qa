"""The PR check on GitLab merge request pipelines: the default repo and token for a GitLab tracker, an opt-in verdict
status, and readable permission errors on publish."""
import json
from types import SimpleNamespace

import httpx
import pytest

from assay import ci, ci_runner, secrets
from assay.errors import Unavailable
from assay.service import Service

REPO = "acme/notes"
GL = "https://gitlab.example.test"
TOKEN = "glpat-secret-token-123"
GH_OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "https://yt.example.test",
           "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "perm:abc"}
GL_OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER": "gitlab"}
AZ_OPTS = {"CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_TRACKER": "azure",
           "CLAUDE_PLUGIN_OPTION_TRACKER_PROJECT": "Fabrikam"}
ROLE = "ASSAY_GITLAB_TOKEN needs the api scope and at least the Reporter role on the project"
STATUS_ROLE = "skipped: ASSAY_GITLAB_TOKEN needs at least the Developer role to set a commit status"
OFF = 'off: set the CI variable ASSAY_VERDICT_STATUS to "on" to post it'


@pytest.fixture
def local(qa_home, db, monkeypatch):
    svc = Service.for_local_user(db, "tester")
    monkeypatch.setattr(ci, "_backend", lambda: svc)
    return svc


def prepare(env, tmp_path, host="gitlab", host_url=GL, repo=REPO):
    return ci.prepare(env, tmp_path / "ws", repo, 7, "abc1234", host=host, host_url=host_url)


def stable(state: dict) -> dict:
    return {k: v for k, v in state.items() if k != "started_at"}


# ---------- prepare ----------

def test_prepare_gitlab_state_and_other_hosts_unchanged(local, tmp_path):
    extra = {"ASSAY_VERDICT_STATUS": "on", "CI_PIPELINE_ID": "321"}
    github = prepare({**GH_OPTS, **extra}, tmp_path, host="github", host_url=None)
    assert stable(github) == {"mode": "throwaway", "reason": "no ASSAY_DATABASE_URL", "project": "ACME",
                              "repo": REPO, "pr": 7, "head_sha": "abc1234"}
    azure = prepare({**GH_OPTS, **extra}, tmp_path, host="azure", host_url="https://dev.azure.com/acme/")
    assert stable(azure) == {"mode": "throwaway", "reason": "no ASSAY_DATABASE_URL", "project": "ACME",
                             "repo": REPO, "pr": 7, "head_sha": "abc1234", "host": "azure",
                             "host_url": "https://dev.azure.com/acme"}
    gitlab = prepare({**GL_OPTS, **extra}, tmp_path)
    assert stable(gitlab) == {"mode": "throwaway", "reason": "no ASSAY_DATABASE_URL", "project": "ACME",
                              "repo": REPO, "pr": 7, "head_sha": "abc1234", "host": "gitlab", "host_url": GL,
                              "verdict_status": "on", "pipeline_id": 321}
    assert json.loads(ci.state_file().read_text())["pipeline_id"] == 321


def test_gitlab_state_without_the_variables_has_neither_key(local, tmp_path):
    state = prepare({**GL_OPTS, "ASSAY_VERDICT_STATUS": "yes", "CI_PIPELINE_ID": "12ab"}, tmp_path)
    assert "verdict_status" not in state and "pipeline_id" not in state


def test_tracker_repo_option_sets_default_repo(local, tmp_path):
    env = {**GL_OPTS, "CLAUDE_PLUGIN_OPTION_TRACKER_REPO": "acme/other", "ASSAY_GITLAB_TOKEN": TOKEN}
    prepare(env, tmp_path)
    assert local.get_project("ACME").settings["tracker"]["default_repo"] == "acme/other"


def test_same_vendor_defaults_repo_and_token(local, tmp_path):
    state = prepare({**GL_OPTS, "ASSAY_GITLAB_TOKEN": TOKEN}, tmp_path, repo="acme/sub%20x/notes")
    assert state["mode"] == "throwaway"
    tracker = local.get_project("ACME").settings["tracker"]
    assert tracker["default_repo"] == "acme/sub x/notes"
    assert tracker["base_url"] == GL and tracker["token_alias"] == "gitlab" and "bearer" not in tracker
    assert secrets.provider().get("gitlab") == TOKEN
    assert TOKEN not in ci.state_file().read_text()


def test_the_repo_default_does_not_override_the_option(local, tmp_path):
    env = {**GL_OPTS, "CLAUDE_PLUGIN_OPTION_TRACKER_REPO": "acme/other", "ASSAY_GITLAB_TOKEN": TOKEN}
    prepare(env, tmp_path)
    assert local.get_project("ACME").settings["tracker"]["default_repo"] == "acme/other"


def test_no_default_repo_for_other_hosts(local, tmp_path):
    prepare({**AZ_OPTS, "ASSAY_AZURE_TOKEN": "pat-xyz"}, tmp_path, host="azure", host_url="https://dev.azure.com/a")
    assert "default_repo" not in local.get_project("ACME").settings["tracker"]


# ---------- publish ----------

class Api:
    """A GitLab that records every request. `notes` / `statuses` are the status codes of the two writes."""

    def __init__(self, notes=201, statuses=201):
        self.seen = []
        self.notes, self.statuses = notes, statuses

    def __call__(self, request):
        self.seen.append(request)
        path = request.url.path
        if path.endswith("/api/v4/user"):
            return httpx.Response(200, json={"id": 5})
        if "/statuses/" in path:
            return httpx.Response(self.statuses, json={})
        if path.endswith("/notes") and request.method == "GET":
            return httpx.Response(200, json=[])
        if path.endswith("/notes"):
            return httpx.Response(self.notes, json={"id": 77})
        if request.method == "GET":
            return httpx.Response(200, json={"web_url": f"{GL}/{REPO}/-/merge_requests/7"})
        return httpx.Response(404, json={})

    def posts(self, fragment: str):
        return [r for r in self.seen if r.method == "POST" and fragment in r.url.path]


def version(verdict="Ready with concerns — see notes"):
    return SimpleNamespace(body_md="Review text.", data={"verdict": verdict, "findings": []}, artifact_key="pr-1",
                           version=1)


def gl_state(**extra):
    return {"mode": "throwaway", "reason": "no database", "project": "ACME", "repo": REPO, "pr": 7,
            "head_sha": "abc1234", "started_at": "2026-01-01T00:00:00+00:00", "host": "gitlab", "host_url": GL,
            **extra}


def publish(state, tmp_path, api, monkeypatch):
    monkeypatch.setattr(ci, "find_pr_check", lambda svc, st: version())
    return ci.publish(None, state, TOKEN, tmp_path / "out", transport=httpx.MockTransport(api))


def test_verdict_status_is_opt_in(local, tmp_path, monkeypatch):
    off = Api()
    result = publish(gl_state(), tmp_path, off, monkeypatch)
    assert off.posts("/statuses/") == []
    assert off.posts("/notes") and result["verdict_check"].startswith("off:")
    assert result["verdict_check"] == OFF

    state = prepare({**GL_OPTS, "ASSAY_GITLAB_TOKEN": TOKEN, "ASSAY_VERDICT_STATUS": "On ",
                     "CI_PIPELINE_ID": "321"}, tmp_path)
    on = Api()
    result = publish(state, tmp_path, on, monkeypatch)
    posts = on.posts("/statuses/abc1234")
    assert len(posts) == 1
    body = json.loads(posts[0].content)
    assert body["pipeline_id"] == 321 and body["state"] == "success" and body["name"] == ci.VERDICT_CHECK
    assert result["verdict_check"] == "success"


def test_status_403_is_skipped_not_failed(local, tmp_path, monkeypatch, capsys):
    api = Api(statuses=403)
    result = publish(gl_state(verdict_status="on", pipeline_id=9), tmp_path, api, monkeypatch)
    assert api.posts("/notes")
    assert result["verdict_check"] == STATUS_ROLE
    assert TOKEN not in json.dumps(result)
    assert TOKEN not in capsys.readouterr().out


def test_publish_403_names_the_role(qa_home, tmp_path):
    seen = Api(notes=403)

    def handler(request):
        if request.method == "POST":
            return httpx.Response(403, json={"message": "403 Forbidden"})
        return seen(request)

    with pytest.raises(Unavailable) as caught:
        ci.publish(None, {**gl_state(), "mode": "failed", "reason": "boom"}, TOKEN, tmp_path / "out",
                   transport=httpx.MockTransport(handler))
    assert caught.value.message == f"could not post: {ROLE}"
    assert TOKEN not in caught.value.message


def test_publish_401_on_the_read_names_the_role(qa_home, tmp_path):
    handler = lambda request: httpx.Response(401, json={"message": "401 Unauthorized"})  # noqa: E731
    with pytest.raises(Unavailable) as caught:
        ci.publish(None, {**gl_state(), "mode": "failed", "reason": "boom"}, TOKEN, tmp_path / "out",
                   transport=httpx.MockTransport(handler))
    assert caught.value.message == f"could not post: {ROLE}"


def test_publish_other_gitlab_errors_pass_through(qa_home, tmp_path):
    handler = lambda request: httpx.Response(500)  # noqa: E731
    with pytest.raises(Unavailable) as caught:
        ci.publish(None, {**gl_state(), "mode": "failed", "reason": "boom"}, TOKEN, tmp_path / "out",
                   transport=httpx.MockTransport(handler))
    assert "Reporter" not in caught.value.message


# ---------- the runner's warnings ----------

def result_with(check):
    return json.dumps({"ok": True, "completed": True, "verdict_check": check})


def test_runner_warning_for_gitlab_skip_names_the_token_role():
    assert ci_runner._publish_warnings(result_with(STATUS_ROLE)) == [STATUS_ROLE]


def test_github_and_azure_skips_keep_their_warning():
    assert ci_runner._publish_warnings(result_with(ci.CHECK_SKIPPED_CI)) == [ci_runner.WARN_VERDICT_SKIPPED]


def test_off_is_not_a_warning():
    assert ci_runner._publish_warnings(result_with(OFF)) == []
