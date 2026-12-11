import json

import httpx
import pytest

from assay import ci

TOKEN = "ghp_supersecret123"
REPO = "o/app"
HEAD = "c0ffee1234567890"
REVIEW_BODY = ("## ⚪ Ready with concerns — ACME-12\n\nThe export now skips archived notes, which the story does not "
               "mention.\n\n" + ci.COMMENT_MARKER + "\n<sub>Assay reviewed c0ffee1</sub>")
QUESTIONS_BODY = ci.render_questions([{"id": "Q1", "text": "Should archived notes be exported as well?"}])


class Api:
    """A tiny GitHub: the PR, its comments, collaborator permissions and reactions."""

    def __init__(self, permission="write", head_repo=REPO, draft=False, comments=None, login_status=403):
        self.permission, self.head_repo, self.draft = permission, head_repo, draft
        self.comments = [{"id": 1, "user": {"type": "Bot", "login": "github-actions[bot]"}, "body": REVIEW_BODY},
                         {"id": 2, "user": {"type": "Bot", "login": "github-actions[bot]"}, "body": QUESTIONS_BODY}
                         ] if comments is None else comments
        self.login_status = login_status
        self.calls = []

    def __call__(self, request: httpx.Request):
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/user":
            return httpx.Response(self.login_status, json={"login": "assay-bot"} if self.login_status == 200 else {})
        if path == f"/repos/{REPO}/issues/7/comments":
            return httpx.Response(200, json=self.comments)
        if path.startswith(f"/repos/{REPO}/collaborators/"):
            if self.permission is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"permission": self.permission})
        if path == f"/repos/{REPO}/pulls/7":
            return httpx.Response(200, json={"head": {"sha": HEAD, "repo": {"full_name": self.head_repo}},
                                             "base": {"repo": {"full_name": REPO}}, "draft": self.draft})
        if path.endswith("/reactions"):
            return httpx.Response(201, json={})
        return httpx.Response(500)

    def resolve(self, event, name, **kw):
        return ci.resolve(event, name, TOKEN, transport=httpx.MockTransport(self), **kw)


def pr_event(action="opened", draft=False, head_repo=REPO):
    return {"action": action, "repository": {"full_name": REPO},
            "pull_request": {"number": 7, "draft": draft,
                             "head": {"sha": HEAD, "repo": {"full_name": head_repo} if head_repo else None},
                             "base": {"repo": {"full_name": REPO}}}}


def comment_event(body, name="issue_comment", user_type="User", login="dana", action=None):
    user = {"type": user_type, "login": login}
    if name == "issue_comment":
        return {"action": action or "created", "repository": {"full_name": REPO},
                "issue": {"number": 7, "pull_request": {"url": "u"}},
                "comment": {"id": 99, "body": body, "user": user}}
    key = "review" if name == "pull_request_review" else "comment"
    return {"action": action or ("submitted" if key == "review" else "created"), "repository": {"full_name": REPO},
            "pull_request": {"number": 7}, key: {"id": 99, "body": body, "user": user}}


@pytest.mark.parametrize("action,mode", [("opened", "review"), ("reopened", "review"), ("ready_for_review", "review"),
                                         ("synchronize", "outdated"), ("closed", "skip"), ("labeled", "skip")])
def test_pull_request_actions(action, mode):
    api = Api()
    got = api.resolve(pr_event(action), "pull_request")
    assert got["mode"] == mode
    assert (got["pr"], got["head_sha"], got["head_repo"], got["comment_id"], got["comment_kind"]) == (
        7, HEAD, REPO, None, None)
    assert api.calls == []  # everything comes from the event


def test_pull_request_draft_and_fork_skip():
    assert ci.resolve(pr_event("opened", draft=True), "pull_request")["mode"] == "skip"
    assert ci.resolve(pr_event("reopened", draft=True), "pull_request")["mode"] == "skip"
    # new commits on a draft still mark an earlier review outdated: free, no AI
    assert ci.resolve(pr_event("synchronize", draft=True), "pull_request")["mode"] == "outdated"
    assert ci.resolve(pr_event("synchronize", head_repo="someone/app"), "pull_request")["mode"] == "skip"
    fork = ci.resolve(pr_event("opened", head_repo="someone/app"), "pull_request")
    assert fork["mode"] == "skip" and "fork" in fork["reason"]
    assert ci.resolve(pr_event("opened", head_repo=None), "pull_request")["mode"] == "skip"  # deleted fork


def test_other_events_skip():
    got = ci.resolve({"repository": {"full_name": REPO}}, "push")
    assert got["mode"] == "skip" and "not a pull request event" in got["reason"]


def test_no_api_key_skips_review_but_not_outdated():
    got = ci.resolve(pr_event("opened"), "pull_request", api_key=False)
    assert got["mode"] == "skip" and "Anthropic API key" in got["reason"]
    assert ci.resolve(pr_event("synchronize"), "pull_request", api_key=False)["mode"] == "outdated"


@pytest.mark.parametrize("body", ["/assay review", "  \n/assay review please", "Fixed it. ASSAY: re-check",
                                  "assay: the export is intended"])
def test_comment_triggers(body):
    api = Api()
    got = api.resolve(comment_event(body), "issue_comment")
    assert (got["mode"], got["pr"], got["head_sha"], got["head_repo"]) == ("review", 7, HEAD, REPO)
    assert (got["comment_id"], got["comment_kind"]) == (99, "conversation")


@pytest.mark.parametrize("name,kind", [("pull_request_review_comment", "inline"), ("pull_request_review", "review")])
def test_review_events_kinds(name, kind):
    got = Api().resolve(comment_event("assay: done", name=name), name)
    assert (got["mode"], got["comment_kind"], got["pr"]) == ("review", kind, 7)


@pytest.mark.parametrize("body", ["@assay please look", "LGTM", "the assay review was fine", "/assay reviewing? no",
                                  "> LGTM\n\nagreed"])
def test_no_trigger_skips(body):
    got = Api().resolve(comment_event(body), "issue_comment")
    assert got["mode"] == "skip" and "trigger" in got["reason"]


def test_quote_of_our_review_triggers():
    body = "> The export now skips archived notes, which the story does not mention.\n\nThat is on purpose."
    assert Api().resolve(comment_event(body), "issue_comment")["mode"] == "review"


def test_quote_of_our_questions_triggers_through_markdown():
    body = "> **Question #1** Should archived notes be exported as well?\n\nNo, never."
    assert Api().resolve(comment_event(body), "issue_comment")["mode"] == "review"
    plain = "> Question #1 Should archived notes be exported as well?\n\nNo."
    assert Api().resolve(comment_event(plain), "issue_comment")["mode"] == "review"


def test_quote_too_short_or_of_someone_else_skips():
    assert Api().resolve(comment_event("> concerns\n\nok"), "issue_comment")["mode"] == "skip"
    other = [{"id": 1, "user": {"type": "User", "login": "eve"}, "body": REVIEW_BODY}]  # a copy, not ours
    body = "> The export now skips archived notes, which the story does not mention.\n\nok"
    assert Api(comments=other).resolve(comment_event(body), "issue_comment")["mode"] == "skip"


def test_quote_matches_by_login_when_the_token_has_one():
    ours = [{"id": 1, "user": {"type": "User", "login": "assay-bot"}, "body": REVIEW_BODY}]
    body = "> The export now skips archived notes, which the story does not mention.\n\nok"
    assert Api(comments=ours, login_status=200).resolve(comment_event(body), "issue_comment")["mode"] == "review"


def test_comment_gate_bot_marker_phrase_permission_fork_draft():
    bot = Api().resolve(comment_event("/assay review", user_type="Bot", login="dependabot[bot]"), "issue_comment")
    assert bot["mode"] == "skip" and "bot" in bot["reason"]
    for marker in (ci.COMMENT_MARKER, ci.QUESTIONS_MARKER):
        got = Api().resolve(comment_event(f"/assay review\n{marker}"), "issue_comment")
        assert got["mode"] == "skip" and "Assay's own" in got["reason"]
    assert "trigger" in Api().resolve(comment_event("nice"), "issue_comment")["reason"]
    for perm in ("read", "triage", "none", None):
        got = Api(permission=perm).resolve(comment_event("/assay review"), "issue_comment")
        assert got["mode"] == "skip" and "write access" in got["reason"]
    for perm in ("write", "maintain", "admin"):
        assert Api(permission=perm).resolve(comment_event("/assay review"), "issue_comment")["mode"] == "review"
    fork = Api(head_repo="someone/app").resolve(comment_event("/assay review"), "issue_comment")
    assert fork["mode"] == "skip" and "fork" in fork["reason"]
    draft = Api(draft=True).resolve(comment_event("/assay review"), "issue_comment")
    assert draft["mode"] == "skip" and "draft" in draft["reason"]


def test_own_review_comment_never_triggers():
    """Our own comments, even when the token is a person's (not a Bot), contain /assay review and assay: text."""
    state = {"mode": "knowledge", "head_sha": HEAD}
    review = ci.render_comment("## ✅ Ready — ACME-12\n\nassay: fine", state)
    review = review.replace(f"\n{ci.COMMENT_MARKER}", f"\n{ci.encode_findings(HEAD, [])}\n{ci.COMMENT_MARKER}")
    review += "\n<sub>comment <code>/assay review</code> for a fresh review</sub>"
    for body in (review, QUESTIONS_BODY, ci.QUESTIONS_ANSWERED + "\n\n" + ci.QUESTIONS_MARKER):
        for name in ("issue_comment", "pull_request_review_comment", "pull_request_review"):
            api = Api()
            got = api.resolve(comment_event(body, name=name, login="assay-bot"), name)
            assert got["mode"] == "skip"
            assert api.calls == []


def test_comment_actions_and_non_pr_issue_skip():
    assert Api().resolve(comment_event("/assay review", action="edited"), "issue_comment")["mode"] == "skip"
    assert Api().resolve(comment_event("/assay review", name="pull_request_review", action="dismissed"),
                         "pull_request_review")["mode"] == "skip"
    issue = comment_event("/assay review")
    del issue["issue"]["pull_request"]
    got = Api().resolve(issue, "issue_comment")
    assert got["mode"] == "skip" and "not on a pull request" in got["reason"]


def test_review_without_body_skips():
    event = comment_event(None, name="pull_request_review")
    assert Api().resolve(event, "pull_request_review")["mode"] == "skip"


def test_comment_without_api_key_skips_before_github_calls():
    api = Api()
    got = api.resolve(comment_event("/assay review"), "issue_comment", api_key=False)
    assert got["mode"] == "skip" and "Anthropic API key" in got["reason"]
    assert api.calls == []


def test_cli_resolve_writes_outputs(tmp_path, monkeypatch, capsys):
    from assay import cli

    event = tmp_path / "event.json"
    event.write_text(json.dumps(pr_event("synchronize")))
    out = tmp_path / "output"
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    code = cli.main(["ci", "resolve", "--event-path", str(event), "--github-output", str(out)])
    result = json.loads(capsys.readouterr().out)
    assert code == 0, result
    assert result["mode"] == "outdated" and result["pr"] == 7
    lines = out.read_text().splitlines()
    assert "mode=outdated" in lines and "pr=7" in lines and f"head_sha={HEAD}" in lines
    assert "comment_id=" in lines and "comment_kind=" in lines and "reason=" in lines


def test_cli_resolve_no_api_key_and_event_name_flag(tmp_path, capsys):
    from assay import cli

    event = tmp_path / "event.json"
    event.write_text(json.dumps(pr_event("opened")))
    code = cli.main(["ci", "resolve", "--event-path", str(event), "--event-name", "pull_request", "--no-api-key"])
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["mode"] == "skip"


def test_cli_resolve_comment_without_token_fails(tmp_path, monkeypatch, capsys):
    from assay import cli

    event = tmp_path / "event.json"
    event.write_text(json.dumps(comment_event("/assay review")))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    code = cli.main(["ci", "resolve", "--event-path", str(event), "--event-name", "issue_comment"])
    assert code == 1 and "GITHUB_TOKEN" in capsys.readouterr().out


@pytest.mark.parametrize("kind,path", [("conversation", "/repos/o/app/issues/comments/99/reactions"),
                                       ("inline", "/repos/o/app/pulls/comments/99/reactions")])
def test_cli_react(kind, path, monkeypatch, capsys):
    from assay import cli
    from assay.connectors import github_api

    api = Api()
    real = github_api.GitHubAPI.__init__

    def init(self, token, repo, api_url="https://api.github.com", transport=None):
        real(self, token, repo, api_url, transport=httpx.MockTransport(api))

    monkeypatch.setattr(github_api.GitHubAPI, "__init__", init)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    code = cli.main(["ci", "react", "--repo", REPO, "--comment-id", "99", "--kind", kind])
    assert code == 0, capsys.readouterr().out
    assert ("POST", path) in api.calls
