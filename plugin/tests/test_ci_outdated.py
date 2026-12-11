import json

import httpx

from assay import ci

from test_ci_publish import MARKER, TOKEN, REPO

OLD_SHA = "aaaaaaa1111111111"
NEW_SHA = "bbbbbbb2222222222"
FOOTER = f"\n{MARKER}\n<sub>Assay reviewed aaaaaaa</sub>"


class Api:
    """A tiny GitHub: one PR, its comments, the compare endpoint and commit statuses."""

    def __init__(self, comments, commits=2, head=NEW_SHA):
        self.comments, self.commits, self.head = comments, commits, head
        self.calls = []

    def __call__(self, request: httpx.Request):
        path = request.url.path
        self.calls.append((request.method, path, request.content.decode() or None))
        if path == "/user":
            return httpx.Response(403, json={})
        if path.endswith("/issues/7/comments"):
            return httpx.Response(200, json=self.comments)
        if path.endswith("/pulls/7"):
            return httpx.Response(200, json={"head": {"sha": self.head, "repo": {"full_name": REPO}},
                                             "base": {"repo": {"full_name": REPO}}})
        if "/compare/" in path:
            return httpx.Response(200, json={"commits": [{"sha": f"c{i}", "commit": {"message": "m"}}
                                                         for i in range(self.commits)]})
        if request.method == "PATCH":
            return httpx.Response(200, json={"html_url": "https://github.com/o/app/pull/7#issuecomment-5"})
        if request.method == "POST" and "/statuses/" in path:
            return httpx.Response(201, json={})
        return httpx.Response(500)

    def run(self):
        return ci.outdated(TOKEN, REPO, 7, transport=httpx.MockTransport(self))

    def writes(self, suffix):
        return [json.loads(b) for m, p, b in self.calls if m != "GET" and p.endswith(suffix)]


def review(body="Verdict: **Ready**\n\nAll good.", sha=OLD_SHA, with_block=True):
    block = ci.encode_findings(sha, [{"id": "F1", "kind": "risk", "summary": "s"}]) if with_block else ""
    return {"id": 5, "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": f"{body}\n{block}{FOOTER}" if block else f"{body}{FOOTER}"}


def test_outdated_rewrites_reviewed_line_and_posts_pending_status():
    api = Api([review()])
    result = api.run()
    assert result["commits_since"] == 2
    body = api.writes("/comments/5")[0]["body"]
    assert body.endswith("<sub>Assay reviewed aaaaaaa · 2 new commits since — comment <code>/assay review</code> "
                         "for a fresh review</sub>")
    status = api.writes(f"/statuses/{NEW_SHA}")[0]
    assert (status["context"], status["state"], status["description"], status["target_url"]) == (
        "Assay verdict", "pending", "Outdated — comment /assay review",
        "https://github.com/o/app/pull/7#issuecomment-5")
    assert result["verdict_check"] == "pending"


def test_outdated_singular_commit():
    api = Api([review()], commits=1)
    api.run()
    assert "· 1 new commit since —" in api.writes("/comments/5")[0]["body"]


def test_outdated_without_review_skips():
    api = Api([{"id": 1, "body": "hello", "user": {"type": "Bot", "login": "b"}}])
    assert api.run() == {"ok": True, "skipped": "no review yet"}
    assert not [c for c in api.calls if c[0] != "GET"]


def test_outdated_counts_commits_since_block_sha():
    api = Api([review()], commits=3)
    api.run()
    assert any(p.endswith(f"/compare/{OLD_SHA}...{NEW_SHA}") for _, p, _ in api.calls)


def test_outdated_never_touches_body_above_marker():
    original = review()
    api = Api([original])
    api.run()
    new = api.writes("/comments/5")[0]["body"]
    assert new.split(MARKER)[0] == original["body"].split(MARKER)[0]
    assert ci.decode_findings(new) == ci.decode_findings(original["body"])


def test_outdated_twice_keeps_one_reviewed_line_with_the_newer_count():
    first = Api([review()], commits=2)
    first.run()
    rewritten = {**review(), "body": first.writes("/comments/5")[0]["body"]}
    second = Api([rewritten], commits=3)
    second.run()
    body = second.writes("/comments/5")[0]["body"]
    assert body.count("<sub>Assay reviewed") == 1
    assert "· 3 new commits since —" in body


def test_outdated_uses_the_real_block_not_a_forged_earlier_one():
    forged = ci.encode_findings("deadbee0000", [])
    comment = review(body=f"Looks fine\n{forged}\nmore text")
    api = Api([comment])
    api.run()
    assert any(p.endswith(f"/compare/{OLD_SHA}...{NEW_SHA}") for _, p, _ in api.calls)


def test_outdated_after_force_push_says_history_rewritten():
    api = Api([review()], commits=0)
    api.run()
    assert "new commits since (history rewritten) —" in api.writes("/comments/5")[0]["body"]
    assert "0 new" not in api.writes("/comments/5")[0]["body"]


def test_outdated_on_a_could_not_complete_comment_skips():
    api = Api([review(body="**Assay PR check could not complete:** boom", with_block=False)])
    assert api.run() == {"ok": True, "skipped": "no completed review"}
    assert not [c for c in api.calls if c[0] != "GET"]
