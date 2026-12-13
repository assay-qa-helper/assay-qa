from pathlib import Path

import pytest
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


@pytest.mark.skip(reason="superseded by test_action_inputs_include_tracker_repo (GitLab plan)")
def test_action_inputs():
    inputs = load()["inputs"]
    assert set(inputs) == {
        "anthropic-api-key", "github-token", "database-url", "tracker", "tracker-access",
        "tracker-url", "tracker-email", "tracker-token", "project", "max-turns", "assay-ref",
        "on-reply", "accept-from", "discussion-token", "discussion-authors", "tracker-project",
    }
    assert inputs["anthropic-api-key"]["required"] is True
    assert inputs["github-token"]["default"] == "${{ github.token }}"
    assert inputs["tracker-access"]["default"] == "api"
    assert inputs["max-turns"]["default"] == "80"
    assert inputs["assay-ref"]["default"] == ""


def test_action_inputs_include_tracker_repo():
    inputs = load()["inputs"]
    assert set(inputs) == {
        "anthropic-api-key", "github-token", "database-url", "tracker", "tracker-access",
        "tracker-url", "tracker-email", "tracker-token", "project", "max-turns", "assay-ref",
        "on-reply", "accept-from", "discussion-token", "discussion-authors", "tracker-project", "tracker-repo",
    }
    assert inputs["anthropic-api-key"]["required"] is True
    assert inputs["github-token"]["default"] == "${{ github.token }}"
    assert inputs["tracker-access"]["default"] == "api"
    assert inputs["max-turns"]["default"] == "80"
    assert inputs["assay-ref"]["default"] == ""
    assert inputs["tracker-repo"]["default"] == ""


def test_claude_and_publish_steps_continue_on_error():
    for step_id in ("prepare", "claude", "publish"):
        assert step_by_id(step_id)["continue-on-error"] is True
    assert "python -P -m assay.ci_runner review" in step_by_id("claude")["run"]
    assert "--timeout-s 1200" in step_by_id("claude")["run"]


def test_claude_step_calls_the_runner():
    run = step_by_id("claude")["run"].strip()
    assert run == (
        'python -P -m assay.ci_runner review --repo "$PR_REPO" --pr "$PR_NUMBER" --prompt-file "$PROMPT_FILE" \\\n'
        '  --discussion "$DISCUSSION_FILE" --plugin-dir "$ASSAY_PLUGIN_SRC" --permission-mode acceptEdits \\\n'
        '  --max-turns "$MAX_TURNS" --timeout-s 1200'
    )
    assert "timeout " not in run


def test_runner_warnings_and_failure_prefixes_match_the_action():
    from assay import ci_runner

    publish = step_by_id("publish")["run"].replace("\\`", "`")  # bash unescapes \` inside double quotes
    for warning in (ci_runner.WARN_NOT_POSTED, ci_runner.WARN_NOT_COMPLETED, ci_runner.WARN_VERDICT_SKIPPED):
        assert f'echo "::warning::{warning}"' in publish
    # The runner writes "<prefix>failure"; the action writes "<prefix>$<STEP>_OUTCOME" (failure, or cancelled).
    for failure, outcome in ((ci_runner.PREPARE_FAILURE, "$PREPARE_OUTCOME"),
                             (ci_runner.CLAUDE_FAILURE, "$CLAUDE_OUTCOME")):
        prefix = failure.removesuffix("failure")
        assert prefix != failure and f'--failure "{prefix}{outcome}"' in publish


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


def test_publish_warns_when_the_verdict_status_was_skipped():
    run = step_by_id("publish")["run"]
    assert '"verdict_check": *"skipped' in run
    assert "::warning::Assay verdict status skipped" in run and "statuses: write" in run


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
    run = step_by_id("guard")["run"]
    assert "not a pull request event" in run
    for event in ("pull_request", "issue_comment", "pull_request_review_comment", "pull_request_review"):
        assert event in run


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


def test_tracker_project_input_maps_to_the_plugin_option():
    assert load()["inputs"]["tracker-project"]["default"] == ""
    env = step_by_id("prepare")["env"]
    assert env["CLAUDE_PLUGIN_OPTION_TRACKER_PROJECT"] == "${{ inputs.tracker-project }}"


def test_no_secret_in_run_scripts():
    for step in steps():
        run = step.get("run", "")
        assert "inputs." not in run
        assert "secrets." not in run


def test_fork_guard_present():
    # forks, drafts, bots, triggers and permissions are decided by `assay ci resolve` (unit-tested in
    # test_ci_resolve.py); the step reports the reason as a notice
    resolve = step_by_id("resolve")
    assert "assay ci resolve" in resolve["run"]
    assert '--event-path "$GITHUB_EVENT_PATH"' in resolve["run"]
    assert '--github-output "$GITHUB_OUTPUT"' in resolve["run"]
    assert "::notice::Assay PR check skipped" in resolve["run"]
    assert resolve["env"]["GITHUB_TOKEN"] == "${{ inputs.github-token }}"
    assert resolve["env"]["EVENT_NAME"] == "${{ github.event_name }}"


REVIEW = "steps.resolve.outputs.mode == 'review'"


def test_inputs_on_reply_accept_from_discussion_token():
    inputs = load()["inputs"]
    assert inputs["on-reply"]["default"] == "keep"
    assert inputs["accept-from"]["default"] == ""
    assert inputs["discussion-token"]["default"] == ""


def test_discussion_authors_input_is_passed_to_the_collector():
    assert load()["inputs"]["discussion-authors"]["default"] == "collaborators"
    step = step_by_id("discussion")
    assert step["env"]["DISCUSSION_AUTHORS"] == "${{ inputs.discussion-authors }}"
    assert '--authors "$DISCUSSION_AUTHORS"' in step["run"]


def test_outdated_mode_runs_no_claude():
    outdated = step_by_id("outdated")
    assert outdated["if"] == "steps.resolve.outputs.mode == 'outdated'"
    assert "assay ci outdated" in outdated["run"] and "claude" not in outdated["run"]
    assert outdated["continue-on-error"] is True
    assert outdated["env"]["PR_NUMBER"] == "${{ steps.resolve.outputs.pr }}"
    for name in ("Set up Node", "Install Claude Code"):
        assert REVIEW in next(s for s in steps() if s["name"] == name)["if"]
    for step_id in ("prepare", "discussion", "claude", "publish", "upload"):
        assert REVIEW in step_by_id(step_id)["if"], step_id
    # before resolve only the guard and the Assay install run; none of them needs the API key or Claude
    names = [s.get("id") or s["name"] for s in steps()]
    assert names.index("resolve") < names.index("outdated") < names.index("Set up Node")


def test_comment_gate_bot_marker_phrase_permission_fork_draft():
    run = step_by_id("resolve")["run"]
    assert "--no-api-key" in run and "API_KEY" in step_by_id("resolve")["env"]
    # a failing resolve never runs the review
    assert "mode=skip" in run and "::warning::" in run


def test_own_review_comment_never_triggers():
    from assay import ci

    body = ci.render_comment("## ✅ Ready — ACME-12\n\nassay: fine", {"mode": "knowledge", "head_sha": "abc1234"})
    event = {"action": "created", "repository": {"full_name": "o/app"},
             "issue": {"number": 7, "pull_request": {}},
             "comment": {"id": 1, "body": body, "user": {"type": "User", "login": "me"}}}
    assert ci.resolve(event, "issue_comment", None)["mode"] == "skip"  # no token needed: decided before any call


def test_comment_events_checkout_pr_head():
    step = step_by_id("checkout")
    assert step["if"] == f"{REVIEW} && github.event_name != 'pull_request'"
    assert step["working-directory"] == "${{ github.workspace }}"
    assert 'git fetch --no-tags origin "refs/pull/$PR_NUMBER/head"' in step["run"]
    assert step["env"] == {"PR_NUMBER": "${{ steps.resolve.outputs.pr }}",
                           "PR_HEAD_SHA": "${{ steps.resolve.outputs.head_sha }}"}
    names = [s.get("id") for s in steps()]
    assert names.index("checkout") < names.index("prepare")
    prepare = step_by_id("prepare")["env"]
    assert prepare["PR_NUMBER"] == "${{ steps.resolve.outputs.pr }}"
    assert prepare["PR_HEAD_SHA"] == "${{ steps.resolve.outputs.head_sha }}"
    assert step_by_id("claude")["env"]["PR_NUMBER"] == "${{ steps.resolve.outputs.pr }}"
    assert "github.event.pull_request" not in ACTION.read_text()


AVAILABLE = "steps.checkout.outputs.available != 'false'"


def test_checkout_is_the_resolved_head_sha():
    run = step_by_id("checkout")["run"]
    assert 'git checkout --detach "$PR_HEAD_SHA"' in run and "FETCH_HEAD" not in run
    assert 'git cat-file -e "$PR_HEAD_SHA^{commit}"' in run
    missing = run.split('git cat-file -e "$PR_HEAD_SHA^{commit}"', 1)[1].split("fi", 1)[0]
    assert "::notice::" in missing and "available=false" in missing and "exit 0" in missing
    assert "available=true" in run
    # a head that is gone stops the whole review path, quietly
    for name in ("Set up Node", "Install Claude Code"):
        assert AVAILABLE in next(s for s in steps() if s["name"] == name)["if"]
    for step_id in ("prepare", "discussion", "claude", "publish", "upload"):
        assert AVAILABLE in step_by_id(step_id)["if"], step_id


def test_checkout_failure_posts_could_not_complete():
    assert step_by_id("checkout")["continue-on-error"] is True
    assert "steps.checkout.outcome != 'failure'" in step_by_id("claude")["if"]
    publish = step_by_id("publish")
    assert publish["env"]["CHECKOUT_OUTCOME"] == "${{ steps.checkout.outcome }}"
    run = publish["run"]
    assert 'if [ "$CHECKOUT_OUTCOME" = "failure" ]; then' in run
    assert 'args+=(--failure "Checkout of the pull request head failed")' in run
    assert run.index("CHECKOUT_OUTCOME") < run.index("PREPARE_OUTCOME")


def test_reaction_step():
    step = step_by_id("react")
    assert step["if"] == (f"{REVIEW} && (steps.resolve.outputs.comment_kind == 'conversation' || "
                          "steps.resolve.outputs.comment_kind == 'inline')")
    assert step["continue-on-error"] is True
    assert 'assay ci react --repo "$PR_REPO" --comment-id "$COMMENT_ID" --kind "$COMMENT_KIND"' in step["run"]
    assert step["env"]["GITHUB_TOKEN"] == "${{ inputs.github-token }}"


def test_discussion_step_continue_on_error():
    step = step_by_id("discussion")
    assert step["continue-on-error"] is True
    assert step["env"]["GITHUB_TOKEN"] == "${{ inputs.discussion-token || inputs.github-token }}"
    assert step["env"]["ON_REPLY"] == "${{ inputs.on-reply }}"
    assert step["env"]["ACCEPT_FROM"] == "${{ inputs.accept-from }}"
    assert ('assay pr discussion --repo "$PR_REPO" --pr "$PR_NUMBER" --out "$ASSAY_HOME/tmp/discussion.md" '
            '--on-reply "$ON_REPLY" --accept-from "$ACCEPT_FROM"') in " ".join(step["run"].replace("\\\n", " ").split())
    names = [s.get("id") for s in steps()]
    assert names.index("discussion") < names.index("claude")


def test_prompt_names_discussion_file():
    prompt = (ACTION_DIR / "prompt.md").read_text()
    line = next(x for x in prompt.splitlines() if "{discussion}" in x)
    assert line == "Read the PR discussion in {discussion} (if it exists) and follow the skill's discussion step."
    claude = step_by_id("claude")
    assert claude["env"]["DISCUSSION_FILE"] == "${{ runner.temp }}/assay-home/tmp/discussion.md"
    assert '--discussion "$DISCUSSION_FILE"' in claude["run"]


def test_upload_artifact_major_bumped():
    # v6 moved to node24; v7 is the current major (checked against the action's releases, 2026-12)
    assert step_by_id("upload")["uses"] == "actions/upload-artifact@v7"


def test_prompt_mentions_no_posting():
    prompt = (ACTION_DIR / "prompt.md").read_text()
    assert "do not post" in prompt.lower()
    assert "{repo}" in prompt and "{pr}" in prompt


def test_readme_pr_check_section_states_requirements_and_ci_hint(monkeypatch):
    from assay.storage.db import Database

    section = (ROOT / "docs" / "pr-check.md").read_text()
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
