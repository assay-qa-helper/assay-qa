"""`assay pr view|diff` and `assay tmp file`: the code-host layer on the command line."""
import dataclasses
import os
from pathlib import Path

import httpx
import pytest

from assay import cli, code_hosts, pr_drafts
from assay.code_hosts.github import GitHubHost

SKILLS = Path(__file__).resolve().parents[1] / "skills"
DIFF = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"


def _handler(seen):
    pr = {"number": 42, "title": "Add login", "body": "text", "html_url": "https://github.com/acme/web/pull/42",
          "state": "open", "draft": False, "base": {"ref": "main", "sha": "b1"},
          "head": {"ref": "feature/ACME-12", "sha": "h1"}}

    def handler(request: httpx.Request):
        seen.append(request)
        path = request.url.path.removeprefix("/api/v3")
        if path.endswith("/files"):
            return httpx.Response(200, json=[{"filename": "a.py", "additions": 1, "deletions": 1}])
        if path.endswith("/commits"):
            return httpx.Response(200, json=[{"sha": "c1", "commit": {"message": "first\n\nmore"}}])
        if path == "/repos/acme/web/pulls/42":
            if "diff" in request.headers.get("accept", ""):
                return httpx.Response(200, text=DIFF)
            return httpx.Response(200, json=pr)
        return httpx.Response(404, json={"message": "not found"})
    return handler


@pytest.fixture
def seen(monkeypatch):
    """GitHub answered by a MockTransport; the requests it saw."""
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    requests = []
    transport = httpx.MockTransport(_handler(requests))
    real = code_hosts.get("github")
    monkeypatch.setitem(code_hosts._REGISTRY, "github", dataclasses.replace(
        real, make=lambda **kw: GitHubHost(**{**kw, "transport": transport})))
    return requests


def _plain(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out = capsys.readouterr().out
    return code, out


def test_pr_view_by_url(run_cli, seen):
    out = run_cli("pr", "view", "https://github.com/acme/web/pull/42")
    assert out["number"] == 42 and out["headRefName"] == "feature/ACME-12"
    assert out["files"] == [{"path": "a.py", "additions": 1, "deletions": 1}]
    assert {r.url.host for r in seen} == {"api.github.com"}


def _configure(svc, base_url):
    from assay import config

    svc.create_project("ACME", "Acme Notes", {"code_hosts": {"github": {"base_url": base_url}}})
    config.set_value("active_project", "ACME")


def test_pr_view_refuses_an_unconfigured_host_before_any_request(run_cli, seen, monkeypatch):
    monkeypatch.setattr("assay.ci.github_token", lambda *a, **k: pytest.fail("token fetched"))
    for cmd in ("view", "diff"):
        out = run_cli("pr", cmd, "https://evil.example/a/b/pull/1", ok=False)
        assert out["error"]["code"] == "invalid" and "evil.example is not a configured GitHub host" in out["error"]["message"]
    assert seen == []


def test_pr_view_refuses_a_ghe_url_when_the_project_names_another_host(run_cli, svc, seen):
    _configure(svc, "https://ghe.other.io/api/v3")
    assert run_cli("pr", "view", "https://ghe.acme.io/acme/web/pull/42", ok=False)["error"]["code"] == "invalid"
    assert seen == []


@pytest.mark.parametrize("base_url", ["https://ghe.acme.io/api/v3", "https://ghe.acme.io"])
def test_pr_view_accepts_the_configured_ghe_host(run_cli, svc, seen, base_url):
    _configure(svc, base_url)
    run_cli("pr", "view", "https://ghe.acme.io/acme/web/pull/42")
    assert {r.url.host for r in seen} == {"ghe.acme.io"}
    assert seen[0].url.path.startswith("/api/v3/repos/acme/web/pulls/42")


def test_pr_view_repo_and_number_use_the_project_base_url(run_cli, svc, seen):
    _configure(svc, "https://ghe.acme.io/api/v3")
    run_cli("pr", "view", "--repo", "acme/web", "--number", "42")
    assert {r.url.host for r in seen} == {"ghe.acme.io"}


def test_pr_view_api_github_com_base_url_means_github_com(run_cli, svc, seen):
    _configure(svc, "https://api.github.com")
    run_cli("pr", "view", "https://github.com/acme/web/pull/42")
    assert {r.url.host for r in seen} == {"api.github.com"}


def test_pr_view_by_canonical_ref(run_cli, seen):
    assert run_cli("pr", "view", "acme/web#42")["number"] == 42


def test_pr_view_by_repo_and_number(run_cli, seen):
    out = run_cli("pr", "view", "--repo", "acme/web", "--number", "42")
    assert out["number"] == 42 and out["baseRefOid"] == "b1"


def test_pr_view_needs_a_ref_or_repo_and_number(run_cli, seen):
    assert run_cli("pr", "view", ok=False)["error"]["code"] == "invalid"
    assert run_cli("pr", "view", "--repo", "acme/web", ok=False)["error"]["code"] == "invalid"
    assert run_cli("pr", "view", "--number", "42", ok=False)["error"]["code"] == "invalid"


def test_pr_view_rejects_a_non_reference(run_cli, seen):
    assert run_cli("pr", "view", "banana", ok=False)["error"]["code"] == "invalid"


def test_pr_diff_prints_plain(capsys, seen):
    code, out = _plain(capsys, "pr", "diff", "https://github.com/acme/web/pull/42")
    assert code == 0 and out.startswith("diff --git") and out == DIFF + "\n"


def test_pr_diff_by_repo_and_number(capsys, seen):
    code, out = _plain(capsys, "pr", "diff", "--repo", "acme/web", "--number", "42")
    assert code == 0 and out.startswith("diff --git")


def test_tmp_file_creates_a_unique_private_file(capsys, qa_home):
    code, out = _plain(capsys, "tmp", "file", "pr-check-acme-web-42")
    p = Path(out.strip())
    assert code == 0 and p.parent == qa_home / "tmp" and pr_drafts.NAME_RE.match(p.name) and p.stat().st_size == 0
    if os.name == "posix":
        assert p.stat().st_mode & 0o777 == 0o600
    _, again = _plain(capsys, "tmp", "file", "pr-check-acme-web-42")
    assert again.strip() != out.strip()


@pytest.mark.parametrize("prefix", ["../x", "a/b", ".x", ""])
def test_tmp_file_rejects_a_path_prefix(run_cli, prefix):
    assert run_cli("tmp", "file", prefix, ok=False)["error"]["code"] == "invalid"


def test_tech_analyst_skill_uses_assay_pr_not_gh():
    text = (SKILLS / "tech-analyst/SKILL.md").read_text()
    assert "gh pr view" not in text and "gh pr diff" not in text and "mktemp" not in text
    assert "assay pr view" in text and "assay pr diff" in text and "assay tmp file pr-check-" in text
