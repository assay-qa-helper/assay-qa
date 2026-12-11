import json
import subprocess

import httpx
import pytest

from assay import ci
from assay.errors import Invalid

from test_ci_publish import MARKER, REPO, TOKEN, Fake, pr_session  # noqa: F401

HEAD = "abcdef1234567890"
DATA = {"verdict": "Ready with concerns", "findings": [{"id": "F1", "kind": "risk", "summary": "s", "status": "open"}]}


class PostFake(Fake):
    def __call__(self, request):
        if request.method == "GET" and request.url.path.endswith("/pulls/7"):
            self.calls.append(("GET", request.url.path, None))
            return httpx.Response(200, json={"head": {"sha": HEAD, "repo": {"full_name": REPO}},
                                             "base": {"repo": {"full_name": REPO}}})
        return super().__call__(request)


def test_pr_post_uses_marker_block_and_records_post(svc, pr_session):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="Verdict: **Ready with concerns**\n\nFine.\n", data=DATA)
    fake = PostFake()
    result = ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(fake))
    body = json.loads([w for w in fake.writes if w[1].endswith("/issues/7/comments")][0][2])["body"]
    assert body.endswith(f"\n{MARKER}\n<sub>Assay reviewed abcdef1</sub>")
    assert "Not knowledge-aware" not in body
    assert ci.decode_findings(body)["sha"] == HEAD
    assert [f["id"] for f in ci.decode_findings(body)["findings"]] == ["F1"]
    assert result["verdict_check"] == "neutral" and result["artifact"] == art.key
    assert svc.get_artifact(art.key)[1].posts  # recorded


def test_pr_post_token_fallback_order(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ghs_fromgh\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert ci.github_token({"GITHUB_TOKEN": "a", "GH_TOKEN": "b"}) == "a"
    assert ci.github_token({"GH_TOKEN": "b"}) == "b"
    assert not calls
    assert ci.github_token({}) == "ghs_fromgh"
    assert calls == [["gh", "auth", "token"]]
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="x"))
    with pytest.raises(Invalid):
        ci.github_token({})


def test_publish_unchanged_after_refactor():
    # the behaviour is pinned by tests/test_ci_publish.py and tests/test_ci_findings_block.py
    assert callable(ci.post_review) and callable(ci.publish)


def test_pr_post_rejects_a_non_pr_check_artifact(svc, pr_session):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="analysis", title="A", body_md="x")
    with pytest.raises(Invalid):
        ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(PostFake()))


def test_pr_post_cli_smoke(svc, pr_session, run_cli, monkeypatch):
    from assay.connectors import github_api

    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="Verdict: **Ready with concerns**\n\nFine.\n", data=DATA)
    fake = PostFake()
    original = github_api.GitHubAPI.__init__

    def init(self, token, repo, api="https://api.github.com", transport=None):
        original(self, token, repo, api, httpx.MockTransport(fake))

    monkeypatch.setattr(github_api.GitHubAPI, "__init__", init)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    out = run_cli("pr", "post", "--repo", REPO, "--pr", 7, "--artifact", art.key)
    assert out["artifact"] == art.key and out["url"].endswith("issuecomment-new")
