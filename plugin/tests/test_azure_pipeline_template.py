from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
DIR = ROOT / "ci-templates/azure-pipelines"
PIPELINE = DIR / "assay-pr-check.yml"
STEPS = DIR / "steps.yml"
README = ROOT / "docs/pr-check.md"

RUNNER_ARGS = (
    "--host azure",
    "--host-url $(System.CollectionUri)",
    '--repo "$(System.TeamProject)/$(Build.Repository.Name)"',
    "--pr $(System.PullRequest.PullRequestId)",
    "--head-sha $(System.PullRequest.SourceCommitId)",
    "--prompt-file $(Agent.TempDirectory)/assay/.github/actions/pr-check/prompt.md",
)


def pipeline():
    return yaml.safe_load(PIPELINE.read_text())


def pipeline_steps():
    return pipeline()["jobs"][0]["steps"]


def template_steps():
    return yaml.safe_load(STEPS.read_text())["steps"]


def runner_step(steps):
    return next(s for s in steps if "ci_runner.py" in s.get("pwsh", ""))


def test_template_maps_pr_variables_to_runner_inputs():
    script = runner_step(pipeline_steps())["pwsh"]
    for arg in RUNNER_ARGS:
        assert arg in script, arg
    assert "python -P " in script
    assert "ci_runner.py all" in script
    assert "https://github.com/assay-qa-helper/assay-qa" in script
    assert "--branch $(ASSAY_REF)" in script
    assert "--out $(Build.ArtifactStagingDirectory)/assay" in script


def test_secrets_are_mapped_explicitly():
    env = runner_step(pipeline_steps())["env"]
    assert env["SYSTEM_ACCESSTOKEN"] == "$(System.AccessToken)"
    assert env["ANTHROPIC_API_KEY"] == "$(ANTHROPIC_API_KEY)"
    for name in ("ASSAY_DATABASE_URL", "ASSAY_ON_REPLY", "ASSAY_ACCEPT_FROM", "ASSAY_DISCUSSION_AUTHORS",
                 "CLAUDE_PLUGIN_OPTION_TRACKER", "CLAUDE_PLUGIN_OPTION_TRACKER_ACCESS",
                 "CLAUDE_PLUGIN_OPTION_TRACKER_URL", "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN",
                 "CLAUDE_PLUGIN_OPTION_TRACKER_PROJECT", "CLAUDE_PLUGIN_OPTION_PROJECT_KEY"):
        assert env[name] == f"$({_var(name)})", name


def _var(name):
    return {
        "CLAUDE_PLUGIN_OPTION_TRACKER": "ASSAY_TRACKER",
        "CLAUDE_PLUGIN_OPTION_TRACKER_ACCESS": "ASSAY_TRACKER_ACCESS",
        "CLAUDE_PLUGIN_OPTION_TRACKER_URL": "ASSAY_TRACKER_URL",
        "CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN": "ASSAY_TRACKER_TOKEN",
        "CLAUDE_PLUGIN_OPTION_TRACKER_PROJECT": "ASSAY_TRACKER_PROJECT",
        "CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ASSAY_PROJECT_KEY",
    }.get(name, name)


def test_full_history_and_no_pr_trigger():
    data = pipeline()
    assert data["trigger"] == "none"
    assert "pr" not in data
    checkout = next(s for s in pipeline_steps() if "checkout" in s)
    assert checkout["checkout"] == "self"
    assert checkout["fetchDepth"] == 0
    assert data["jobs"][0]["pool"]["vmImage"] == "${{ parameters.vmImage }}"
    param = next(p for p in data["parameters"] if p["name"] == "vmImage")
    assert param["default"] == "ubuntu-latest"
    assert data["variables"] == [{"name": "ASSAY_REF", "value": "main"}] or \
        {"name": "ASSAY_REF", "value": "main"} in data["variables"]


def test_never_fails_the_pipeline():
    for steps in (pipeline_steps(), template_steps()):
        assert runner_step(steps)["continueOnError"] is True
        publish = next(s for s in steps if s.get("task", "").startswith("PublishPipelineArtifact@1"))
        assert publish["condition"] == "and(always(), eq(variables['ASSAY_OUT_READY'], 'true'))"
        assert publish["continueOnError"] is True
        assert publish["inputs"]["artifact"] == "assay-pr-check"
        assert publish["inputs"]["targetPath"] == "$(Build.ArtifactStagingDirectory)/assay"
        for s in steps:
            if s.get("task", "").startswith(("UsePythonVersion", "UseNode")):
                assert "ASSAY_SKIP" in s["condition"]


def test_skips_forks_and_missing_key():
    guide = next(s for s in pipeline_steps() if "ASSAY_SKIP" in s.get("pwsh", ""))["pwsh"]
    assert "System.PullRequest.IsFork" in guide
    assert "Build.Reason" in guide and "PullRequest" in guide
    assert "ASSAY_OUT_READY" in runner_step(pipeline_steps())["pwsh"]
    assert "ANTHROPIC_API_KEY" in guide
    assert "##vso[task.logissue type=warning]" in guide
    assert "##vso[task.setvariable variable=ASSAY_SKIP]true" in guide
    tools = {s["task"]: s for s in pipeline_steps() if "task" in s}
    assert tools["UsePythonVersion@0"]["inputs"]["versionSpec"] == "3.12"
    assert tools["UseNode@1"]["inputs"]["version"] == "20.x"


def test_steps_template_matches_the_pipeline_steps():
    script = runner_step(template_steps())["pwsh"]
    for arg in RUNNER_ARGS:
        assert arg in script, arg
    assert runner_step(template_steps())["env"] == runner_step(pipeline_steps())["env"]
    assert "assayRef" in {p["name"] for p in yaml.safe_load(STEPS.read_text())["parameters"]}
    assert "${{ parameters.assayRef }}" in script
    # both uses are documented in the pipeline's comments
    text = PIPELINE.read_text()
    assert "resources:" in text and "steps.yml@" in text


def test_readme_documents_the_setup():
    text = README.read_text()
    assert "## Azure Pipelines PR check" in text
    for needle in ("Build validation", "Build Service", "Contribute to pull requests", "View work items",
                   "resources.repositories", "GitHub service connection", "ANTHROPIC_API_KEY",
                   "ASSAY_REF", "never fail", "ci-templates/azure-pipelines"):
        assert needle in text, needle
