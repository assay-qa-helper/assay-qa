from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
ACTION = ROOT / ".github/actions/pr-check/action.yml"


def section():
    readme = (ROOT / "README.md").read_text()
    return readme.split("## PR check in CI", 1)[1].split("\n## ", 1)[0]


def table_row(text, name):
    return next(line for line in text.splitlines() if line.startswith(f"| `{name}` |"))


def test_every_input_is_in_the_inputs_table_with_its_default():
    inputs = yaml.safe_load(ACTION.read_text())["inputs"]
    text = "| Input |" + section().split("| Input |", 1)[1]
    for name, spec in inputs.items():
        row = table_row(text, name)
        if spec.get("required"):
            assert "required" in row
            continue
        default = spec.get("default", "")
        shown = "empty" if default == "" else f"`{default}`"
        assert shown in row, (name, row)


def test_trigger_phrases_and_events():
    text = section()
    assert "/assay review" in text
    assert "`assay:`" in text
    assert "quoting a line of Assay's review or questions comment" in text
    for event in ("issue_comment", "pull_request_review_comment", "pull_request_review", "synchronize"):
        assert event in text
    assert "Outdated" in text


def test_statuses_documented():
    text = section()
    for status in ("fixed", "resolved by discussion", "moved out of scope by discussion",
                   "answered — kept", "disputed", "still open"):
        assert status in text
    assert "Since the last review" in text
    assert "decided by code" in text


def test_on_reply_values_and_token():
    text = section()
    for value in ("`keep`", "`accept`", "`accept-from`"):
        assert value in text
    assert "discussion-token" in text and "read:org" in text


def test_workflow_permissions_and_concurrency():
    text = section()
    for needle in ("issues: write", "checks: write", "concurrency:", "cancel-in-progress: true",
                   "github.event.pull_request.number || github.event.issue.number"):
        assert needle in text


DEMO = Path("/Users/dianaandre/git/acme-notes-demo/.github/workflows/assay-pr-check.yml")


def readme_workflow():
    block = section().split("```yaml\n", 1)[1].split("```", 1)[0]
    return yaml.safe_load(block)


def check_workflow(wf):
    on = wf.get("on", wf.get(True))
    assert on["pull_request"]["types"] == ["opened", "reopened", "ready_for_review", "synchronize"]
    assert on["issue_comment"]["types"] == ["created"]
    assert on["pull_request_review_comment"]["types"] == ["created"]
    assert on["pull_request_review"]["types"] == ["submitted"]
    assert wf["permissions"] == {"contents": "read", "pull-requests": "write", "checks": "write",
                                 "issues": "write"}
    assert "concurrency" not in wf
    job = wf["jobs"]["assay"]
    assert job["concurrency"]["group"] == (
        "assay-pr-check-${{ github.event.pull_request.number || github.event.issue.number }}")
    assert job["concurrency"]["cancel-in-progress"] is True
    assert "github.event.comment.body" in job["if"] and "github.event.review.body" in job["if"]
    assert "github.event.review.user.type" in job["if"]


def test_readme_workflow_example_parses():
    check_workflow(readme_workflow())


def test_demo_workflow_if_present():
    import pytest

    if not DEMO.exists():
        pytest.skip("demo repo not present")
    check_workflow(yaml.safe_load(DEMO.read_text()))


def test_compact_comment_and_questions_comment():
    text = section()
    assert "Assay — open questions" in text
    assert "All questions answered" in text
    assert "Full review" in text
    assert "merge ref" in text
