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

    def __init__(self, pages=None, status=None, login=None, user_status=403, check_status=201):
        self.pages = pages or [[]]
        self.status = status
        self.login = login  # the token's login for GET /user (a PAT); None: GET /user answers `user_status`
        self.user_status = user_status
        self.check_status = check_status  # POST /statuses/<sha> answer (403: no `statuses: write` permission)
        self.calls = []

    def __call__(self, request: httpx.Request):
        self.calls.append((request.method, request.url.path, request.content.decode() or None))
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.method == "GET" and request.url.path == "/user":
            if self.login:
                return httpx.Response(200, json={"login": self.login, "type": "User"})
            return httpx.Response(self.user_status, json={"message": "Resource not accessible by integration"})
        if self.status:
            return httpx.Response(self.status, json={"message": "nope"})
        if request.method == "POST" and "/statuses/" in request.url.path:
            if self.check_status >= 400:
                return httpx.Response(self.check_status, json={"message": "Resource not accessible by integration"})
            return httpx.Response(201, json={"state": "success"})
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


def comment(cid, body, user_type="Bot", login="github-actions[bot]"):
    return {"id": cid, "body": body, "user": {"type": user_type, "login": login}}


def test_pat_matches_marker_comments_by_the_token_login():
    fake = Fake([[comment(1, "quoting " + MARKER, user_type="User", login="alice"),
                  comment(2, "old " + MARKER, user_type="User", login="assay-bot-pat")]], login="assay-bot-pat")
    url = fake.client().upsert(7, "new " + MARKER, MARKER)
    assert url.endswith("issuecomment-2")
    assert [(m, p) for m, p, _ in fake.writes] == [("PATCH", "/repos/o/app/issues/comments/2")]


def test_pat_ignores_another_bots_marker_comment():
    fake = Fake([[comment(1, "old " + MARKER)]], login="assay-bot-pat")
    fake.client().upsert(7, "new " + MARKER, MARKER)
    assert [m for m, _, _ in fake.writes] == ["POST"]


@pytest.mark.parametrize("user_status", [403, 404])
def test_github_token_without_user_endpoint_falls_back_to_bot_type(user_status):
    fake = Fake([[comment(1, "quoting " + MARKER, user_type="User", login="alice"), comment(2, "old " + MARKER)]],
                user_status=user_status)
    fake.client().upsert(7, "new " + MARKER, MARKER)
    assert [(m, p) for m, p, _ in fake.writes] == [("PATCH", "/repos/o/app/issues/comments/2")]
    assert ("GET", "/user", None) in fake.calls


def test_user_endpoint_server_error_is_reported_without_the_token():
    with pytest.raises(Unavailable) as err:
        Fake(user_status=500).client().upsert(7, "x", MARKER)
    assert "500" in err.value.message and TOKEN not in err.value.message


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


def test_title_match_is_case_insensitive(svc, pr_session):
    art = save_check(svc, pr_session, title="pr Check O/App#7")
    assert ci.find_pr_check(svc, state()).artifact_key == art.key


def test_knowledge_mode_needs_the_title(svc, pr_session):
    save_check(svc, pr_session, title="Review of #7")
    assert ci.find_pr_check(svc, state()) is None


def test_throwaway_falls_back_to_the_newest_pr_check_of_this_run(svc, pr_session):
    save_check(svc, pr_session, title="Review A")
    newest = save_check(svc, pr_session, title="Review B")
    found = ci.find_pr_check(svc, state("throwaway", reason="no ASSAY_DATABASE_URL"))
    assert found.artifact_key == newest.key


def test_throwaway_fallback_ignores_artifacts_from_before_the_run(svc, pr_session):
    save_check(svc, pr_session, title="Review A")
    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert ci.find_pr_check(svc, state("throwaway", started=later, reason="x")) is None


def test_publish_reports_completed(svc, pr_session, tmp_path):
    fake = Fake()
    assert ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))["completed"] is False
    save_check(svc, pr_session)
    assert ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))["completed"] is True


def test_cli_publish_in_failed_mode_needs_no_database(qa_home, tmp_path, monkeypatch, capsys):
    from assay import cli
    from assay.cli import _common

    failed = {"mode": "failed", "reason": "project is not set", "repo": REPO, "pr": 7,
              "head_sha": "abcdef1234567890", "started_at": datetime.now(timezone.utc).isoformat()}
    ci.state_file().parent.mkdir(parents=True, exist_ok=True)
    ci.state_file().write_text(json.dumps(failed))
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)

    def no_database(*a, **k):
        raise AssertionError("publish in failed mode must not open the database")

    monkeypatch.setattr(_common, "backend", no_database)
    posted = []
    monkeypatch.setattr(GitHubComments, "find", lambda self, pr, marker: None)  # no earlier review to keep
    monkeypatch.setattr(GitHubComments, "upsert",
                        lambda self, pr, body, marker: posted.append(body) or "https://github.com/o/app/pull/7#c")
    code = cli.main(["ci", "publish", "--out", str(tmp_path / "out"), "--failure", "Prepare step failure"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert out["completed"] is False and out["mode"] == "failed"
    assert "could not complete" in posted[0] and "project is not set" in posted[0]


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


# --- the "Assay verdict" commit status ---------------------------------------------------------------------------------

REVIEW = "## Assay PR check: {v}\n\nThree of the seven criteria are not met.\n\n### Acceptance criteria\n| # |\n"


def save_verdict(svc, pr_session, verdict):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title=TITLE,
                               body_md=REVIEW.format(v=verdict), data={"verdict": verdict, "items": []})
    return art


def statuses(fake):
    return [json.loads(body) for method, path, body in fake.calls if method == "POST" and "/statuses/" in path]


@pytest.mark.parametrize("verdict,state_,description", [
    ("Ready — no QA needed", "success", "Ready — no QA needed"),
    ("Ready with concerns", "success", "Ready with concerns — see the review comment"),
    ("Needs QA or changes", "failure", "Needs QA or changes"),
    ("needs qa or changes", "failure", "Needs QA or changes"),
])
def test_verdict_status_state(svc, pr_session, tmp_path, verdict, state_, description):
    save_verdict(svc, pr_session, verdict)
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    [status] = statuses(fake)
    assert status["context"] == "Assay verdict" and status["state"] == state_
    assert status["description"] == description
    assert [p for m, p, _ in fake.writes if "/statuses/" in p] == ["/repos/o/app/statuses/abcdef1234567890"]
    assert result["verdict_check"] == state_


def test_verdict_status_links_to_the_review_comment_and_fits_the_description_limit(svc, pr_session, tmp_path):
    save_verdict(svc, pr_session, "Ready with concerns")
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    [status] = statuses(fake)
    assert status["target_url"] == "https://github.com/o/app/pull/7#issuecomment-new"
    assert 0 < len(status["description"]) <= 140


def test_verdict_status_posted_after_the_comment(svc, pr_session, tmp_path):
    save_verdict(svc, pr_session, "Needs QA or changes")
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert [p.rsplit("/", 1)[1] for m, p, _ in fake.writes] == ["comments", "abcdef1234567890"]


def test_no_verdict_check_when_the_review_could_not_complete(svc, project, tmp_path):
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, failure="Claude timed out", transport=httpx.MockTransport(fake))
    assert statuses(fake) == [] and result["verdict_check"] is None


def test_no_verdict_check_in_failed_mode(tmp_path):
    fake = Fake()
    result = ci.publish(None, state(mode="failed", reason="project is not set"), TOKEN, tmp_path,
                        transport=httpx.MockTransport(fake))
    assert statuses(fake) == [] and result["verdict_check"] is None


def test_unrecognised_verdict_gets_no_check(svc, pr_session, tmp_path):
    save_verdict(svc, pr_session, "Probably fine")
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert statuses(fake) == [] and result["verdict_check"] is None


@pytest.mark.parametrize("status", [403, 404])
def test_missing_statuses_permission_skips_the_status_but_keeps_the_comment(svc, pr_session, tmp_path, status):
    save_verdict(svc, pr_session, "Needs QA or changes")
    fake = Fake(check_status=status)
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert result["url"].endswith("issuecomment-new") and result["completed"] is True
    assert result["verdict_check"].startswith("skipped:") and "statuses: write" in result["verdict_check"]


def test_verdict_status_error_names_no_token(svc, pr_session, tmp_path):
    save_verdict(svc, pr_session, "Ready with concerns")
    fake = Fake(check_status=500)
    with pytest.raises(Unavailable) as err:
        ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert "500" in err.value.message and TOKEN not in err.value.message
