from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
ACTION_DIR = ROOT / ".github/actions/pr-check"
ACTION = ACTION_DIR / "action.yml"


def load():
    return yaml.safe_load(ACTION.read_text())


def steps():
    return load()["runs"]["steps"]


def step_by_id(step_id):
    return next(s for s in steps() if s.get("id") == step_id)


def test_action_inputs():
    inputs = load()["inputs"]
    assert set(inputs) == {
        "anthropic-api-key", "github-token", "database-url", "tracker", "tracker-access",
        "tracker-url", "tracker-email", "tracker-token", "project", "max-turns", "assay-ref",
    }
    assert inputs["anthropic-api-key"]["required"] is True
    assert inputs["github-token"]["default"] == "${{ github.token }}"
    assert inputs["tracker-access"]["default"] == "api"
    assert inputs["max-turns"]["default"] == "80"
    assert inputs["assay-ref"]["default"] == ""


def test_claude_and_publish_steps_continue_on_error():
    for step_id in ("prepare", "claude", "publish"):
        assert step_by_id(step_id)["continue-on-error"] is True
    assert "timeout 20m claude -p" in step_by_id("claude")["run"]


def test_node_and_claude_install_continue_on_error():
    for name in ("Set up Node", "Install Claude Code"):
        assert next(s for s in steps() if s["name"] == name)["continue-on-error"] is True
    # the Claude step still runs only after a successful prepare; without Claude Code it fails and publish
    # posts "could not complete"
    assert "steps.prepare.outcome == 'success'" in step_by_id("claude")["if"]


def test_publish_warns_when_the_check_could_not_complete():
    run = step_by_id("publish")["run"]
    assert '"completed": *false' in run
    assert "::warning::Assay PR check could not complete" in run


def test_publish_warns_when_the_verdict_check_was_skipped():
    run = step_by_id("publish")["run"]
    assert '"verdict_check": *"skipped' in run
    assert "::warning::Assay verdict check skipped" in run and "checks: write" in run


def test_no_composite_step_has_timeout_minutes():
    assert not [s for s in steps() if "timeout-minutes" in s]


def test_assay_comes_from_the_action_checkout_by_default():
    text = ACTION.read_text()
    assert "../../../plugin" in text
    assert "--plugin-dir \"$ASSAY_PLUGIN_SRC\"" in step_by_id("claude")["run"]
    assert "ASSAY_PLUGIN_SRC" in next(s for s in steps() if s["name"] == "Install Assay")["run"]


def test_publish_warns_and_artifact_name_is_unique():
    assert "::warning::Assay could not post the PR check comment" in step_by_id("publish")["run"]
    upload = next(s for s in steps() if s.get("uses", "").startswith("actions/upload-artifact"))
    assert "github.job" in upload["with"]["name"] and "github.run_attempt" in upload["with"]["name"]


def test_non_pull_request_notice():
    assert "not a pull_request event" in step_by_id("guard")["run"]


def test_claude_step_has_no_plugin_option_env():
    env = step_by_id("claude")["env"]
    assert not [k for k in env if k.startswith("CLAUDE_PLUGIN_OPTION_")]
    assert "ASSAY_DATABASE_URL" not in env
    assert {"ANTHROPIC_API_KEY", "GH_TOKEN", "ASSAY_HOME", "ASSAY_CI"} <= set(env)
    assert "acceptEdits" in step_by_id("claude")["run"]


def test_prepare_step_maps_options():
    env = step_by_id("prepare")["env"]
    assert env["CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN"] == "${{ inputs.tracker-token }}"
    assert env["CLAUDE_PLUGIN_OPTION_PROJECT_KEY"] == "${{ inputs.project }}"
    assert env["ASSAY_DATABASE_URL"] == "${{ inputs.database-url }}"


def test_no_secret_in_run_scripts():
    for step in steps():
        run = step.get("run", "")
        assert "inputs." not in run
        assert "secrets." not in run


def test_fork_guard_present():
    text = ACTION.read_text()
    assert "github.event.pull_request.head.repo.full_name" in text
    assert "github.repository" in text
    assert "::notice::" in text


def test_prompt_mentions_no_posting():
    prompt = (ACTION_DIR / "prompt.md").read_text()
    assert "do not post" in prompt.lower()
    assert "{repo}" in prompt and "{pr}" in prompt


def test_readme_pr_check_section_states_requirements_and_ci_hint(monkeypatch):
    from assay.storage.db import Database

    readme = (ROOT / "README.md").read_text()
    section = readme.split("## PR check in CI", 1)[1].split("\n## ", 1)[0]
    assert "Only `anthropic-api-key` is required by the action itself" in section
    assert "`project` and `tracker-url`" in section and "prepare step fails" in section
    assert "needed for API access" in section
    assert "GitHub App token" in section and "personal access token works too" in section
    assert "rather than `@main` once releases exist" in section
    monkeypatch.setenv("ASSAY_CI", "1")
    assert Database.update_hint() in section.replace("\n", " ")


def test_skill_step10_names_ci_publish():
    tech = (ROOT / "plugin/skills/tech-analyst/SKILL.md").read_text()
    orch = (ROOT / "plugin/skills/orchestrator/SKILL.md").read_text()
    assert "${ASSAY_HOME:-$HOME/.assay}/tmp/pr-check-" in tech
    assert "~/.assay/tmp/pr-check-" not in tech
    assert "or, in CI, `assay ci publish` — posts that same file" in tech
    assert "`assay ci publish`" in orch
