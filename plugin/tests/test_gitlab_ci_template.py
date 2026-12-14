import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
TEMPLATE = ROOT / "ci-templates/gitlab/assay-pr-check.yml"
DOC = ROOT / "docs/pr-check.md"
README = ROOT / "README.md"

RUNNER_ARGS = (
    "--host gitlab",
    '--host-url "$CI_SERVER_URL"',
    '--repo "$CI_MERGE_REQUEST_PROJECT_PATH"',
    '--pr "$CI_MERGE_REQUEST_IID"',
    '--head-sha "$CI_COMMIT_SHA"',
    '--prompt-file "$CI_BUILDS_DIR/.assay/.github/actions/pr-check/prompt.md"',
    '--assay-src "$CI_BUILDS_DIR/.assay/plugin"',
    '--workspace "$CI_PROJECT_DIR"',
    '--out "$CI_PROJECT_DIR/assay-out"',
)


def template():
    return yaml.safe_load(TEMPLATE.read_text())


def script_text(job):
    return "\n".join(job["script"])


def runner_command(job):
    """The ci_runner.py call as one line, with PowerShell spellings turned into the shell ones."""
    text = script_text(job)
    start = text.index("python -P")
    call = re.split(r"\n\s*\n|\n(?=\S)", text[start:])[0]
    call = re.sub(r"\s*(\\|`)\s*\n\s*", " ", call)
    return re.sub(r"\$env:(\w+)", r"$\1", call).replace("\n", " ")


def test_runs_only_on_merge_request_pipelines():
    hidden = template()[".assay-pr-check"]
    assert hidden["rules"] == [{"if": '$CI_PIPELINE_SOURCE == "merge_request_event"'}]
    assert template()["assay-pr-check"]["extends"] == ".assay-pr-check"
    assert template()["assay-pr-check"]["image"] == "python:3.12"


def test_runner_arguments_map_the_gitlab_variables():
    command = runner_command(template()["assay-pr-check"])
    for arg in RUNNER_ARGS:
        assert arg in command, arg
    assert command.startswith('python -P "$CI_BUILDS_DIR/.assay/plugin/assay/ci_runner.py" all ')
    text = script_text(template()["assay-pr-check"])
    assert ('git clone --depth 1 --branch "$ASSAY_REF" https://github.com/assay-qa-helper/assay-qa '
            '"$CI_BUILDS_DIR/.assay"') in text
    assert "nodejs npm" in text
    assert template()[".assay-pr-check"]["variables"]["ASSAY_REF"] == "main"


def test_variables_are_scoped_to_the_assay_jobs():
    """A copied or included template must not change the rest of the user's pipeline."""
    data = template()
    assert "variables" not in data
    assert data[".assay-pr-check"]["variables"] == {"ASSAY_REF": "main", "GIT_DEPTH": 0}
    for job in ("assay-pr-check", "assay-pr-check-windows"):
        assert data[job]["extends"] == ".assay-pr-check"


def test_never_uses_the_empty_source_branch_sha():
    assert "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA" not in TEMPLATE.read_text()


def test_guard_skips_forks_drafts_and_a_missing_key():
    for name, key in (("assay-pr-check", "$ANTHROPIC_API_KEY"), ("assay-pr-check-windows", "$env:ANTHROPIC_API_KEY")):
        first = template()[name]["script"][0]
        assert "ANTHROPIC_API_KEY" in first and key in first
        assert "CI_MERGE_REQUEST_SOURCE_PROJECT_PATH" in first
        assert "CI_MERGE_REQUEST_PROJECT_PATH" in first
        assert "CI_MERGE_REQUEST_DRAFT" in first
        assert "true" in first
        assert "exit 0" in first
        assert "ci_runner.py" not in first


def test_full_history_artifacts_and_never_failing():
    data = template()
    hidden = data[".assay-pr-check"]
    assert hidden["variables"]["GIT_DEPTH"] == 0
    assert hidden["allow_failure"] is True
    assert hidden["interruptible"] is True
    assert hidden["artifacts"] == {"paths": ["assay-out/"], "when": "always", "expire_in": "1 week"}


def test_windows_job_is_off_by_default_and_matches_linux_arguments():
    windows = template()["assay-pr-check-windows"]
    assert windows["extends"] == ".assay-pr-check"
    assert windows["tags"] == ["saas-windows-medium-amd64"]
    assert windows["rules"][0] == {"when": "never"}
    assert runner_command(windows) == runner_command(template()["assay-pr-check"])


def test_no_secret_values_in_the_template():
    text = TEMPLATE.read_text()
    assert "glpat-" not in text and "sk-ant-" not in text
    variables = template()[".assay-pr-check"]["variables"]
    for name in ("ANTHROPIC_API_KEY", "ASSAY_GITLAB_TOKEN", "ASSAY_DATABASE_URL"):
        assert name not in variables
    for job in ("assay-pr-check", "assay-pr-check-windows"):
        assert "variables" not in template()[job]


def test_header_and_doc_name_every_variable():
    header = TEMPLATE.read_text().split("\n.assay-pr-check:", 1)[0]
    for name in ("ANTHROPIC_API_KEY", "ASSAY_GITLAB_TOKEN", "ASSAY_ON_REPLY", "ASSAY_ACCEPT_FROM",
                 "ASSAY_DISCUSSION_AUTHORS", "ASSAY_VERDICT_STATUS"):
        assert name in header, name
    doc = DOC.read_text().split("## GitLab CI PR check", 1)[1]
    assert "CLAUDE_PLUGIN_OPTION_TRACKER_REPO" in doc and "CLAUDE_PLUGIN_OPTION_TRACKER_EMAIL" in doc
    assert "set `ASSAY_REF` to the same tag" in doc


def test_both_ways_in_are_in_the_header_and_documented():
    text = TEMPLATE.read_text()
    assert "include:" in text and "remote:" in text and "integrity: sha256-" in text
    doc = DOC.read_text()
    assert "## GitLab CI PR check" in doc
    for needle in ("integrity", "ANTHROPIC_API_KEY", "ASSAY_GITLAB_TOKEN", "Masked", "Protected",
                   "CI_JOB_TOKEN", "ASSAY_VERDICT_STATUS", "Developer", "Pipelines must succeed",
                   "CLAUDE_CONFIG_DIR", "ci-templates/gitlab"):
        assert needle in doc, needle
    assert "GitLab CI" in README.read_text()  # the README names it; the setup lives in docs/integrations.md
    assert "pr-check.md#gitlab-ci-pr-check" in (ROOT / "docs" / "integrations.md").read_text()
