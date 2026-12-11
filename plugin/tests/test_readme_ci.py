import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]
ACTION = ROOT / ".github/actions/pr-check/action.yml"


def section():
    """The PR check page (moved out of the README into docs/)."""
    return (ROOT / "docs" / "pr-check.md").read_text()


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
    for needle in ("issues: write", "statuses: write", "concurrency:", "cancel-in-progress: true",
                   "github.event.pull_request.number || github.event.issue.number"):
        assert needle in text


DEMO = Path("/Users/dianaandre/git/acme-notes-demo/.github/workflows/assay-pr-check.yml")


def readme_workflow():
    block = section().split("```yaml\n", 1)[1].split("```", 1)[0]
    return yaml.safe_load(block)


def evaluate(expression, context):
    """A GitHub expression of `==`, `&&`, `||`, `contains()`, strings and `github.…` lookups, evaluated the way
    GitHub does: `&&` binds tighter than `||` and both return an operand (as Python's `and` / `or`); `contains` is
    case-insensitive; a missing property is null."""
    def lookup(path):
        value = context
        for part in path.split(".")[1:]:
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def contains(haystack, needle):
        return str(needle).casefold() in str(haystack or "").casefold()

    code = re.sub(r"\bgithub(\.[A-Za-z_]+)+", lambda m: f"lookup({m.group(0)!r})", expression)
    code = code.replace("&&", " and ").replace("||", " or ")
    return eval(code, {"__builtins__": {}}, {"lookup": lookup, "contains": contains})  # noqa: S307 - test input


def check_groups(group):
    _, expression = re.fullmatch(r"(.*\}\}-)\$\{\{(.*)\}\}", group).groups()

    def kind(event_name, action, **event):
        return evaluate(expression, {"event_name": event_name, "run_id": "9001",
                                     "event": {"action": action, **event}})

    pr = {"pull_request": {"number": 7}}
    assert kind("pull_request", "synchronize", **pr) == "push"
    for action in ("opened", "reopened", "ready_for_review"):
        assert kind("pull_request", action, **pr) == "review", action
    comment = {"issue": {"number": 7}}
    assert kind("issue_comment", "created", comment={"body": "/assay review"}, **comment) == "review"
    assert kind("issue_comment", "created", comment={"body": "Please re-check, Assay: done"}, **comment) == "review"
    assert kind("pull_request_review", "submitted", review={"body": "lgtm assay: fixed"}, **pr) == "review"
    assert kind("issue_comment", "created", comment={"body": "> quoted line of the review"}, **comment) == "9001"
    assert kind("pull_request_review_comment", "created", comment={"body": "> quoted"}, **pr) == "9001"


def check_workflow(wf):
    on = wf.get("on", wf.get(True))
    assert on["pull_request"]["types"] == ["opened", "reopened", "ready_for_review", "synchronize"]
    assert on["issue_comment"]["types"] == ["created"]
    assert on["pull_request_review_comment"]["types"] == ["created"]
    assert on["pull_request_review"]["types"] == ["submitted"]
    assert wf["permissions"] == {"contents": "read", "pull-requests": "write", "statuses": "write",
                                 "issues": "write"}
    assert "concurrency" not in wf
    job = wf["jobs"]["assay"]
    group = job["concurrency"]["group"]
    assert group.startswith("assay-pr-check-${{ github.event.pull_request.number || github.event.issue.number }}-${{")
    for needle in ("'push'", "'review'", "github.run_id", "'synchronize'", "'/assay review'", "'assay:'"):
        assert needle in group, needle
    assert "\n" not in group
    assert job["concurrency"]["cancel-in-progress"] is True
    check_groups(group)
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


def test_concurrency_groups_table():
    text = section()
    for needle in ("| Group | Runs | A new run in the group |", "`assay-pr-check-<n>-push`",
                   "`assay-pr-check-<n>-review`", "`assay-pr-check-<n>-<run id>`"):
        assert needle in text, needle


def test_honest_ci_security_note_and_posting_identity():
    text = section()
    assert "enforced by code" not in text
    assert "write-capable `GH_TOKEN`" in text and "network calls" in text
    assert "`discussion-authors`" in text and "[withheld: comment from a non-collaborator]" in text
    assert "one posting identity per PR" in text
