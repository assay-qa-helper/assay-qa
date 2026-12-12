"""Azure PR refs: percent-encoded parts round-trip through parsing, artifacts, drafts and routing."""
import pytest

from assay import pr_drafts
from assay.code_hosts import PrRef, format_pr_ref, parse_pr_ref
from assay.errors import Invalid
from assay.route import route
from assay.service.artifacts import PR_REF_RE


def test_azure_ref_with_spaces_round_trips(tmp_path):
    ref = format_pr_ref("azure", "My%20Project/Web%20App", 12)
    assert ref == "My%20Project/Web%20App!12"
    assert PR_REF_RE.match(ref)
    assert parse_pr_ref("My Project/Web App!12", default_host="azure") == PrRef("azure", "My%20Project/Web%20App", 12)
    assert parse_pr_ref(ref, default_host="azure") == parse_pr_ref("My Project/Web App!12", default_host="azure")
    name = f"pr-check-{pr_drafts.flat(ref)}-abc123"
    assert pr_drafts.NAME_RE.match(name)
    (tmp_path / name).write_text("body")
    found = pr_drafts.scan(tmp_path, {ref})
    assert [i["ref"] for i in found["identified"]] == [ref]
    assert found["unidentified"] == []
    assert route("check the PR https://dev.azure.com/org/My%20Project/_git/Web%20App/pullrequest/12")["intent"] == "pr_check"


def test_repo_name_with_bang_splits_on_last():
    ref = parse_pr_ref("P/a!b!7", default_host="azure")
    assert ref == PrRef("azure", "P/a%21b", 7)
    assert format_pr_ref("azure", ref.repo, ref.number) == "P/a%21b!7"
    assert PR_REF_RE.match("P/a%21b!7")


def test_github_refs_unchanged():
    assert parse_pr_ref("o/r#3") == PrRef("github", "o/r", 3)
    with pytest.raises(Invalid):
        parse_pr_ref("o/r/x#3")
    assert PR_REF_RE.match("o/r#3")
    assert not PR_REF_RE.match("o/r/x#3")
    assert pr_drafts.flat("o/r#3") == "o-r-3"


@pytest.mark.parametrize("text", [
    "review https://org.visualstudio.com/Proj/_git/repo/pullrequest/5",
    "see https://dev.azure.com/org/Proj/_git/repo/pullrequest/5",
    "P/r!12",
    "review My%20Project/Web%20App!12",
])
def test_route_azure_pr_check(text):
    assert route(text)["intent"] == "pr_check"


@pytest.mark.parametrize("text", ["and/or!5 is fine", "this is great!5 times", "look at Proj/repo!5"])
def test_route_bare_bang_prose_is_not_pr_check(text):
    assert route(text)["intent"] != "pr_check"


def test_bang_ref_edge_spaces_are_stripped():
    assert parse_pr_ref(" P / r !5", default_host="azure") == PrRef("azure", "P/r", 5)
    assert parse_pr_ref("My Project / Web App!5", default_host="azure") == PrRef("azure", "My%20Project/Web%20App", 5)
