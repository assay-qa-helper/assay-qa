import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from assay import ci
from assay.connectors.github_comments import GitHubComments
from assay.errors import Unavailable

MARKER = "<!-- assay:pr-check -->"
TOKEN = "ghp_supersecret123"
REPO = "o/app"
TITLE = "PR check o/app#7"


class Fake:
    """A tiny GitHub issue-comments API."""

    def __init__(self, pages=None, status=None):
        self.pages = pages or [[]]
        self.status = status
        self.calls = []

    def __call__(self, request: httpx.Request):
        self.calls.append((request.method, request.url.path, request.content.decode() or None))
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if self.status:
            return httpx.Response(self.status, json={"message": "nope"})
        if request.method == "GET":
            page = int(request.url.params.get("page", "1"))
            headers = {}
            if page < len(self.pages):
                headers["Link"] = f'<https://api.github.com{request.url.path}?per_page=100&page={page + 1}>; rel="next"'
            return httpx.Response(200, json=self.pages[page - 1], headers=headers)
        if request.method == "PATCH":
            cid = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"html_url": f"https://github.com/o/app/pull/7#issuecomment-{cid}"})
        if request.method == "POST":
            return httpx.Response(201, json={"html_url": "https://github.com/o/app/pull/7#issuecomment-new"})
        return httpx.Response(500)

    def client(self):
        return GitHubComments(TOKEN, REPO, transport=httpx.MockTransport(self))

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


def comment(cid, body, user_type="Bot"):
    return {"id": cid, "body": body, "user": {"type": user_type}}


def test_creates_comment_when_none():
    fake = Fake()
    url = fake.client().upsert(7, "hello " + MARKER, MARKER)
    assert url.endswith("issuecomment-new")
    assert [(m, p) for m, p, _ in fake.writes] == [("POST", "/repos/o/app/issues/7/comments")]
    assert json.loads(fake.writes[0][2]) == {"body": "hello " + MARKER}


def test_edits_existing_marker_comment():
    fake = Fake([[comment(1, "unrelated"), comment(2, "old " + MARKER)]])
    url = fake.client().upsert(7, "new " + MARKER, MARKER)
    assert url.endswith("issuecomment-2")
    assert [(m, p) for m, p, _ in fake.writes] == [("PATCH", "/repos/o/app/issues/comments/2")]


def test_ignores_marker_in_human_comment():
    fake = Fake([[comment(1, "quoting " + MARKER, user_type="User")]])
    fake.client().upsert(7, "new " + MARKER, MARKER)
    assert [m for m, _, _ in fake.writes] == ["POST"]


def test_finds_marker_on_second_page():
    fake = Fake([[comment(1, "a")], [comment(2, "b"), comment(3, MARKER)]])
    fake.client().upsert(7, "new " + MARKER, MARKER)
    assert [(m, p) for m, p, _ in fake.writes] == [("PATCH", "/repos/o/app/issues/comments/3")]


def test_github_error_has_no_token_in_message():
    with pytest.raises(Unavailable) as err:
        Fake(status=403).client().upsert(7, "x", MARKER)
    assert "403" in err.value.message
    assert TOKEN not in err.value.message and TOKEN not in str(err.value)


def state(mode="knowledge", started=None, reason=None):
    return {"mode": mode, "reason": reason, "project": "ACME", "repo": REPO, "pr": 7,
            "head_sha": "abcdef1234567890",
            "started_at": (started or datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()}


def test_render_throwaway_has_disclaimer_with_reason():
    text = ci.render_comment("BODY", state("throwaway", reason="no shared database configured"))
    assert text.startswith(
        "> ⚠️ **Not knowledge-aware.** This check ran without Assay's database (no shared database configured), "
        "so it did not use approved analyses, product knowledge, Assay tests or recorded bugs. It judged the change "
        "against the diff, the code and the tracker item only.")
    assert "BODY" in text


def test_render_knowledge_has_no_disclaimer():
    assert "Not knowledge-aware" not in ci.render_comment("BODY", state())


def test_render_ends_with_marker_and_short_sha():
    text = ci.render_comment("BODY", state())
    assert text.endswith("\n\n<!-- assay:pr-check -->\n<sub>Assay reviewed abcdef1</sub>")


def test_render_failure_when_no_body():
    text = ci.render_comment(None, state(), failure="the run was cancelled")
    assert "**Assay PR check could not complete:** the run was cancelled" in text


@pytest.fixture
def pr_session(svc, project):
    return svc.open_session("ACME", "o/app#7", "pr", "pr", subject_kind="pr")


def save_check(svc, pr_session, title=TITLE, body="Verdict: **Ready**\n\nAll good.\n"):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title=title, body_md=body)
    return art


def test_no_artifact_posts_could_not_complete(svc, project, tmp_path):
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, failure="Claude timed out", transport=httpx.MockTransport(fake))
    assert result["artifact"] is None and result["version"] is None
    posted = json.loads(fake.writes[0][2])["body"]
    assert "could not complete" in posted and "Claude timed out" in posted
    assert (tmp_path / "pr-check.md").read_text() == posted
    assert not (tmp_path / "pr-check-artifact.md").exists()


def test_no_artifact_without_failure_text_still_explains(svc, project, tmp_path):
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert "could not complete" in json.loads(fake.writes[0][2])["body"]


def test_failed_state_posts_could_not_complete_with_reason(svc, tmp_path):
    fake = Fake()
    failed = {"mode": "failed", "reason": "CLAUDE_PLUGIN_OPTION_PROJECT_KEY is not set", "repo": REPO, "pr": 7,
              "head_sha": "abcdef1234567890", "started_at": datetime.now(timezone.utc).isoformat()}
    result = ci.publish(svc, failed, TOKEN, tmp_path, failure="Prepare step failure",
                        transport=httpx.MockTransport(fake))
    posted = json.loads(fake.writes[0][2])["body"]
    assert "could not complete" in posted and "PROJECT_KEY is not set" in posted
    assert "Not knowledge-aware" not in posted
    assert result["artifact"] is None


def test_older_artifact_from_previous_run_not_reposted(svc, pr_session, tmp_path):
    save_check(svc, pr_session)
    fake = Fake()
    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    result = ci.publish(svc, state(started=later), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert result["artifact"] is None
    assert "could not complete" in json.loads(fake.writes[0][2])["body"]


def test_other_pr_artifact_ignored(svc, pr_session):
    save_check(svc, pr_session, title="PR check o/app#8")
    assert ci.find_pr_check(svc, state()) is None


def test_knowledge_mode_records_bare_post(svc, pr_session, tmp_path):
    art = save_check(svc, pr_session)
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert (result["artifact"], result["version"], result["mode"]) == (art.key, 1, "knowledge")
    assert result["url"].endswith("issuecomment-new")
    assert (tmp_path / "pr-check-artifact.md").read_text() == "Verdict: **Ready**\n\nAll good.\n"
    posted = json.loads(fake.writes[0][2])["body"]
    assert "Verdict: **Ready**" in posted and posted.endswith("Assay reviewed abcdef1</sub>")
    _, version = svc.get_artifact(art.key)
    assert [(p["target"], p["url"]) for p in version.posts] == [("o/app#7", result["url"])]


def test_throwaway_mode_still_posts(svc, pr_session, tmp_path):
    art = save_check(svc, pr_session)
    fake = Fake()
    result = ci.publish(svc, state("throwaway", reason="database unreachable"), TOKEN, tmp_path,
                        transport=httpx.MockTransport(fake))
    assert result["mode"] == "throwaway" and result["artifact"] == art.key
    assert "Not knowledge-aware" in json.loads(fake.writes[0][2])["body"]
    assert svc.get_artifact(art.key)[1].posts == []


def test_outputs_written(svc, pr_session, tmp_path):
    save_check(svc, pr_session)
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path / "out", transport=httpx.MockTransport(fake))
    assert (tmp_path / "out" / "pr-check.md").read_text() == json.loads(fake.writes[0][2])["body"]
