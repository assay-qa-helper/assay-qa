"""Final whole-branch review fixes for the PR discussion feature (I1, I2, I3, I7 and the minors)."""
import json

import httpx
import pytest

from assay import ci
from assay.errors import Invalid

from test_ci_publish import MARKER, REPO, TOKEN, Fake, comment, pr_session, state  # noqa: F401
from test_pr_post import DATA, HEAD, PostFake

OLD_SHA = "aaaaaaa1111111111"
FINDINGS = [{"id": "F1", "kind": "risk", "summary": "Null deref", "status": "still open"}]
PREVIOUS_TEXT = "✅ Ready with concerns — ACME-1\n\n1 finding · 0 open questions"


def previous_review(text=PREVIOUS_TEXT, sha=OLD_SHA, findings=FINDINGS):
    return f"{text}\n{ci.encode_findings(sha, findings)}\n{MARKER}\n<sub>Assay reviewed {sha[:7]}</sub>"


def posted_body(fake):
    return json.loads([w for w in fake.writes if "/comments" in w[1]][0][2])["body"]


# I1: a failed re-review keeps the previous findings block, reviewed line and review text.

def test_failed_rereview_keeps_the_previous_block_and_reviewed_line(svc, project, tmp_path):
    fake = Fake([[comment(5, previous_review())]])
    ci.publish(svc, state(), TOKEN, tmp_path, failure="Claude timed out", transport=httpx.MockTransport(fake))
    body = posted_body(fake)
    assert ci.decode_findings(body) == {"v": 1, "sha": OLD_SHA, "findings": FINDINGS}
    assert ci.encode_findings(OLD_SHA, FINDINGS) in body  # re-embedded unchanged
    assert body.endswith(f"\n{MARKER}\n<sub>Assay reviewed aaaaaaa</sub>")  # the previous reviewed line
    failure = body.index("**Assay PR check could not complete:** Claude timed out")
    details = body.index("<details><summary>Previous review</summary>")
    assert failure < details < body.index(PREVIOUS_TEXT) < body.index("</details>") < body.index("assay:findings")


def test_failed_rereview_twice_does_not_nest_previous_reviews(svc, project, tmp_path):
    first = Fake([[comment(5, previous_review())]])
    ci.publish(svc, state(), TOKEN, tmp_path, failure="one", transport=httpx.MockTransport(first))
    second = Fake([[comment(5, posted_body(first))]])
    ci.publish(svc, state(), TOKEN, tmp_path, failure="two", transport=httpx.MockTransport(second))
    body = posted_body(second)
    assert body.count("<details><summary>Previous review</summary>") == 1
    assert "could not complete:** one" not in body and "could not complete:** two" in body
    assert PREVIOUS_TEXT in body
    assert ci.decode_findings(body)["sha"] == OLD_SHA


def test_outdated_still_works_after_a_failed_rereview(svc, project, tmp_path):
    from test_ci_outdated import Api

    fake = Fake([[comment(5, previous_review())]])
    ci.publish(svc, state(), TOKEN, tmp_path, failure="Claude timed out", transport=httpx.MockTransport(fake))
    api = Api([{"id": 5, "user": {"type": "Bot", "login": "github-actions[bot]"}, "body": posted_body(fake)}])
    result = api.run()
    assert result["reviewed_sha"] == OLD_SHA and result["commits_since"] == 2
    assert api.writes("/comments/5")[0]["body"].endswith(
        "<sub>Assay reviewed aaaaaaa · 2 new commits since — comment <code>/assay review</code> "
        "for a fresh review</sub>")


def test_failure_without_a_previous_review_is_unchanged(svc, project, tmp_path):
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, failure="timed out", transport=httpx.MockTransport(fake))
    body = posted_body(fake)
    assert "Previous review" not in body and ci.decode_findings(body) is None
    assert body.endswith(f"\n{MARKER}\n<sub>Assay reviewed abcdef1</sub>")


# I2: tolerant findings and questions.

def test_encode_findings_ignores_non_dict_entries_and_non_lists():
    got = ci.decode_findings(ci.encode_findings("s", [1, "x", None, ["y"], {"id": "D1", "kind": "defect",
                                                                             "summary": "z"}]))
    assert got["findings"] == [{"id": "D1", "kind": "defect", "summary": "z"}]
    for bad in ("not a list", {"id": "D1"}, 7, None):
        assert ci.decode_findings(ci.encode_findings("s", bad))["findings"] == []


@pytest.mark.parametrize("junk", ["text", {"id": "D1"}, 7, [1, "a"]])
def test_publish_survives_junk_findings_and_questions(svc, pr_session, tmp_path, junk):
    # saving already requires data.findings to be a list; its entries and data.questions may hold anything
    svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7", body_md="V.\n",
                      data={"verdict": "Ready with concerns", "findings": [1, "a", None], "questions": junk})
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert result["completed"] and result["questions"]["state"] == "none"
    assert ci.decode_findings(posted_body(fake))["findings"] == []


# I3: one posting identity per PR.

class IdentityFake(PostFake):
    pass


def test_pr_post_refuses_when_another_identity_posted_the_review(svc, pr_session):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="V.\n", data=DATA)
    fake = IdentityFake([[comment(5, previous_review())]], login="alice")
    with pytest.raises(Invalid) as err:
        ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(fake))
    assert err.value.message == ("This pull request's Assay review is posted by github-actions[bot]; comment "
                                 "/assay review to re-review it there.")
    assert not fake.writes


def test_pr_post_allowed_for_the_same_identity_and_ignores_quotes(svc, pr_session):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="V.\n", data=DATA)
    quoted = "\n".join("> " + line for line in previous_review().splitlines())
    fake = IdentityFake([[comment(4, quoted, user_type="User", login="bob"),
                          comment(5, previous_review(), user_type="User", login="alice")]], login="alice")
    result = ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(fake))
    assert result["url"].endswith("issuecomment-5")


# I7: a pr_check version without verdict data cannot be posted.

@pytest.mark.parametrize("data", [None, {}, {"findings": []}, {"verdict": ""}])
def test_pr_post_refuses_a_version_without_verdict(svc, pr_session, data):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="V.\n", data=data)
    fake = PostFake()
    with pytest.raises(Invalid) as err:
        ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(fake))
    assert err.value.message == "this version has no verdict data; save it with --data from the review"
    assert not fake.writes


# Minor: the head SHA the review analysed.

def test_pr_post_uses_the_reviewed_head_sha_from_data(svc, pr_session):
    reviewed = "1234567deadbeef0"
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="V.\n", data={**DATA, "head_sha": reviewed})
    fake = PostFake()
    ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(fake))
    body = posted_body(fake)
    assert ci.decode_findings(body)["sha"] == reviewed and body.endswith("<sub>Assay reviewed 1234567</sub>")
    run = json.loads([w for w in fake.writes if w[1].endswith("/check-runs")][0][2])
    assert run["head_sha"] == reviewed
    assert not any(p.endswith("/pulls/7") for _, p, _ in fake.calls)


def test_pr_post_without_data_head_sha_uses_the_pull_head(svc, pr_session):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="V.\n", data={**DATA, "head_sha": "not a sha"})
    fake = PostFake()
    ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(fake))
    assert ci.decode_findings(posted_body(fake))["sha"] == HEAD


# Minor: a laptop token that cannot create check runs.

def test_pr_post_on_a_laptop_explains_the_check_run_403(svc, pr_session, monkeypatch):
    art, _ = svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title="PR check o/app#7",
                               body_md="V.\n", data=DATA)
    monkeypatch.delenv("ASSAY_CI", raising=False)
    result = ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(PostFake(check_status=403)))
    assert result["verdict_check"] == ("skipped: this token cannot create check runs (only GitHub App / workflow "
                                       "tokens can)")
    monkeypatch.setenv("ASSAY_CI", "1")
    result = ci.post_pr(svc, TOKEN, REPO, 7, art.key, transport=httpx.MockTransport(PostFake(check_status=403)))
    assert result["verdict_check"] == "skipped: the workflow token lacks the checks: write permission"


def test_version_is_0_8_0():
    from pathlib import Path

    import assay

    assert assay.__version__ == "0.8.0"
    assert 'version = "0.8.0"' in (Path(__file__).parents[1] / "pyproject.toml").read_text()
