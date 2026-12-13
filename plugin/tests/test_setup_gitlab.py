"""GitLab setup: plugin options, the setup check, and the setup, bug-triage and tech-analyst skills."""
import json
from pathlib import Path

from assay import plugin_config, trackers

PLUGIN = Path(__file__).resolve().parents[1]
ROOT = PLUGIN.parent
DEFAULT_REPO_NOTE = "`#12` and bug filing need tracker.default_repo"


def _skill(name: str) -> str:
    return (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _set(run_cli, settings: dict) -> None:
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    v = 1
    for path, value in settings.items():
        v = run_cli("project", "set", "ACME", path, value, "--base-version", v)["project"]["settings_version"]


def _gitlab_project(run_cli, access: str, default_repo: str = "") -> None:
    settings = {"tracker.type": "gitlab", "tracker.base_url": "https://gitlab.com", "tracker.access": access}
    if default_repo:
        settings["tracker.default_repo"] = default_repo
    _set(run_cli, settings)


# --- plugin options -------------------------------------------------------------------------------------------------

def test_plugin_json_matches_registry():
    fields = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["userConfig"]
    assert tuple(fields["tracker"]["options"]) == trackers.names()
    assert "gitlab" in fields["tracker"]["options"]
    repo = fields["tracker_repo"]
    assert repo["type"] == "string" and repo["required"] is False
    assert repo["title"] and "GitLab" in repo["description"] and "group/project" in repo["description"]
    assert "GitLab" in fields["tracker_url"]["description"]
    assert "GitLab" in fields["tracker_token"]["description"]


def test_tracker_repo_option_applies(svc):
    opts = plugin_config.read_options({"CLAUDE_PLUGIN_OPTION_TRACKER": "gitlab",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_ACCESS": "api",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "https://gitlab.com",
                                       "CLAUDE_PLUGIN_OPTION_TRACKER_REPO": "acme/notes",
                                       "CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME"})
    plugin_config.apply(opts, lambda: svc)
    assert svc.get_project("ACME").settings["tracker"]["default_repo"] == "acme/notes"


def test_version_is_bumped_to_0_13_0():
    import assay

    assert assay.__version__ == "0.13.0"
    assert 'version = "0.13.0"' in (PLUGIN / "pyproject.toml").read_text()


# --- the action input --------------------------------------------------------------------------------------------------

def test_action_input_tracker_repo_maps_to_the_plugin_option():
    import yaml

    action = yaml.safe_load((ROOT / ".github/actions/pr-check/action.yml").read_text())
    assert action["inputs"]["tracker-repo"]["default"] == ""
    env = next(s for s in action["runs"]["steps"] if "CLAUDE_PLUGIN_OPTION_TRACKER_REPO" in (s.get("env") or {}))["env"]
    assert env["CLAUDE_PLUGIN_OPTION_TRACKER_REPO"] == "${{ inputs.tracker-repo }}"


# --- the setup check ---------------------------------------------------------------------------------------------------

def test_setup_check_reports_missing_gitlab_token_and_default_repo(run_cli):
    from assay import secrets

    _gitlab_project(run_cli, "api")
    out = run_cli("setup", "check")
    assert out["tracker"] == "missing_token"
    assert any("assay secret set gitlab" in h for h in out["hints"])
    assert any(DEFAULT_REPO_NOTE in h for h in out["hints"])
    secrets.provider().set("gitlab", "t0ken")
    out = run_cli("setup", "check")
    assert out["tracker"] == "ok" and any(DEFAULT_REPO_NOTE in h for h in out["hints"])


def test_setup_check_with_a_default_repo_has_no_note(run_cli):
    _gitlab_project(run_cli, "api", default_repo="acme/notes")
    out = run_cli("setup", "check")
    assert not any(DEFAULT_REPO_NOTE in h for h in out["hints"])


def test_setup_check_default_repo_note_is_gitlab_only(run_cli):
    _set(run_cli, {"tracker.type": "jira", "tracker.access": "api"})
    assert not any(DEFAULT_REPO_NOTE in h for h in run_cli("setup", "check")["hints"])


def test_setup_check_mcp_reports_the_gitlab_server(run_cli, monkeypatch):
    _gitlab_project(run_cli, "mcp")
    out = run_cli("setup", "check")
    assert out["tracker"] == "mcp"
    assert out["tracker_server"].startswith("GitLab via ") and "not detected in Claude Code" in out["tracker_server"]
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("GitLab", "https://gitlab.com/api/v4/mcp")])
    out = run_cli("setup", "check")
    assert out["tracker_server"].startswith("GitLab via gitlab-mcp: ")


# --- the skills --------------------------------------------------------------------------------------------------------

def test_setup_skill_has_the_gitlab_block():
    text = _skill("setup")
    for needle in ("assay secret set gitlab", "/api/v4/mcp", "tracker.default_repo", "https://gitlab.com",
                   "read_api", "tracker.repos", "tracker.group", "bugs.project", "bugs.labels",
                   "assay integrations compare", "code.repos", "host: gitlab"):
        assert needle in text, needle
    assert "or `gitlab` for GitLab, in their own terminal" in text


def test_bug_triage_skill_names_save_work_item():
    text = _skill("bug-triage")
    assert "GitLab `save_work_item`" in text and "type_name: Issue" in text and "project path" in text


def test_tech_analyst_skill_reads_gitlab_merge_requests():
    text = _skill("tech-analyst")
    assert "glab" in text and "merge request" in text and "glab mr view" in text and "group/project!7" in text


def test_tech_analyst_skill_fetches_the_merge_request_head():
    text = _skill("tech-analyst")
    assert "fetch --quiet origin pull/<n>/head" in text
    assert "fetch --quiet origin refs/merge-requests/<n>/head" in text


def test_tracker_access_description_reads_once():
    fields = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["userConfig"]
    assert ", or Microsoft's" not in fields["tracker_access"]["description"]
    assert fields["tracker_access"]["description"].count(" or ") == 1
