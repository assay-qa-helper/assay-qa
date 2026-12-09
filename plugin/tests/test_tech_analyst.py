"""Tech analyst: code sources, dispatch, and read-only access to development repositories."""
import pytest

from assay import agent_bindings, dispatch, hooks

POLICY = hooks.load_policy()


def decide(payload):
    return hooks.pre_tool_use(payload, POLICY, lambda: None)

TA = {"agent_id": "t1", "agent_type": "assay:tech-analyst"}


@pytest.fixture
def bound():
    agent_bindings.write("t1", {"agent_run_id": "r-t1", "agent": "tech-analyst", "item": "ACME-12", "mode": None,
                               "project": "ACME"})  # bound, as after `assay dispatch bind`


def bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **TA}


def test_code_source_kind(svc, project):
    src = svc.add_source("ACME", "code", "Impact analysis ACME-12", "## Existing behaviour\n…",
                         "code-analysis:ACME-12", {"repos": {"web": "abc123"}})
    assert src.kind == "code"


def test_dispatch_tech_analyst():
    out = dispatch.build("tech-analyst", "ACME-12", "ACME", "impact", {}, agent_run_id="r1")
    assert "assay:tech-analyst" in out["prompt"] or out.get("subagent_type") == "assay:tech-analyst"


def test_tech_analyst_reads_but_never_changes_repositories(bound):
    for cmd in ("git -C ~/src/web commit -m x", "git -C ~/src/web push", "git checkout main",
                "git -C ../web reset --hard origin/main", "git merge feature", "git rebase main",
                "git clean -fdx", "git stash", "git -C web switch -c x", "git apply p.diff"):
        assert not decide(bash(cmd)).allow, cmd
    for cmd in ("git -C ~/src/web fetch --quiet origin", "git -C ~/src/web grep -n -F 'canShare' origin/main -- src",
                "git -C ~/src/web show origin/main:src/share.ts", "git -C web diff --stat origin/main...origin/feat",
                "gh pr view 42 --repo acme/web --json headRefName,baseRefName,state"):
        assert decide(bash(cmd)).allow, cmd


def test_tech_analyst_has_no_browser(bound):
    d = decide({"tool_name": "mcp__plugin_playwright_playwright__browser_navigate", "tool_input": {}, **TA})
    assert not d.allow


def test_find_prior_code_analysis(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    f = tmp_path / "a.md"
    f.write_text("## Repos & refs analysed\n| web | origin/main | abc123 |", encoding="utf-8")
    run_cli("source", "add", "--project", "ACME", "--kind", "code", "--title", "Impact analysis ACME-12",
            "--origin", "code-analysis:ACME-12", "--content-file", f)
    found = run_cli("source", "find", "--project", "ACME", "--origin", "code-analysis:ACME-12")["sources"]
    assert len(found) == 1 and found[0]["kind"] == "code"


def _skill(name):
    from pathlib import Path
    return (Path(__file__).resolve().parent.parent / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def test_forecast_mode_documented():
    text = _skill("tech-analyst")
    for phrase in ("code-forecast:", "changed but not forecast", "forecast but unchanged", "Forecast:",
                   "Forecast vs change"):
        assert phrase in text, phrase
    pr = text.split("## Mode: `pr`")[1]
    assert "code-forecast:" in pr and "Forecast vs change" in pr


def test_feature_analyst_dispatches_forecast_when_repos_configured():
    text = _skill("feature-analyst")
    assert "code-forecast:KEY" in text
    assert "settings.code.repos" in text
    assert "grooming" in text


def test_forecast_guards_search_failure_reads_defects_and_deltas():
    text = _skill("tech-analyst")
    assert "succeeded and lists no branch or pull request" in text
    assert "return without a forecast and say the change search failed" in text
    assert "known defects" in text
    assert "forecast delta" in text


def test_find_prior_forecast(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    f = tmp_path / "f.md"
    f.write_text("**Forecast:** web@origin/main:src/share.ts:10 likely changes", encoding="utf-8")
    run_cli("source", "add", "--project", "ACME", "--kind", "code", "--title", "Impact forecast ACME-12",
            "--origin", "code-forecast:ACME-12", "--content-file", f)
    found = run_cli("source", "find", "--project", "ACME", "--origin", "code-forecast:ACME-12")["sources"]
    assert len(found) == 1 and found[0]["kind"] == "code"
