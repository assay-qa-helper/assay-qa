"""The separate open-questions comment: posted, edited, "all answered", or not posted at all."""
import json

import httpx

from assay import ci

from test_ci_publish import MARKER, TOKEN, TITLE, Fake, comment, pr_session, state  # noqa: F401
from test_ci_outdated import Api, review

QMARKER = "<!-- assay:pr-questions -->"
QUESTIONS = [{"id": "Q1", "text": "Is the limit 50 or 100?"}, {"id": "Q3", "text": "Who may unpin?\nOnly admins?"}]


def _save(svc, pr_session, questions=None, body="## ❌ Needs QA or changes — ACME-12\n"):
    data = {"verdict": "Needs QA or changes", "findings": [{"id": "D1", "kind": "defect", "summary": "x"}]}
    if questions is not None:
        data["questions"] = questions
    svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title=TITLE, body_md=body, data=data)


def _bodies(fake, method=None):
    return [(m, p, json.loads(b)["body"]) for m, p, b in fake.writes
            if "/statuses/" not in p and (method is None or m == method)]


def test_marker_constant():
    assert ci.QUESTIONS_MARKER == QMARKER


def test_questions_comment_created_with_one_line_per_question(svc, pr_session, tmp_path):
    _save(svc, pr_session, QUESTIONS)
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    posts = _bodies(fake, "POST")
    assert len(posts) == 2
    review_body, questions_body = posts[0][2], posts[1][2]
    assert MARKER in review_body and QMARKER not in review_body
    assert questions_body.startswith("### Assay — open questions\n")
    assert "**Question 1** Is the limit 50 or 100?" in questions_body
    assert "**Question 3** Who may unpin? Only admins?" in questions_body
    assert "Reply here and include assay: to re-check." in questions_body
    assert questions_body.rstrip().endswith(QMARKER)
    assert MARKER not in questions_body and "assay:findings" not in questions_body
    assert result["questions"]["state"] == "open" and result["questions"]["count"] == 2


def test_questions_comment_edited_in_place(svc, pr_session, tmp_path):
    _save(svc, pr_session, QUESTIONS[:1])
    fake = Fake([[comment(3, "old review\n" + MARKER), comment(4, "### Assay — open questions\n\n**Q1** old\n" + QMARKER)]])
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    patches = _bodies(fake, "PATCH")
    assert [p for _, p, _ in patches] == ["/repos/o/app/issues/comments/3", "/repos/o/app/issues/comments/4"]
    assert "**Question 1** Is the limit 50 or 100?" in patches[1][2]
    assert not _bodies(fake, "POST")


def test_no_open_questions_edits_earlier_comment_to_all_answered(svc, pr_session, tmp_path):
    _save(svc, pr_session, [])
    fake = Fake([[comment(3, "old review\n" + MARKER), comment(4, "### Assay — open questions\n\n**Q1** old\n" + QMARKER)]])
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    patches = _bodies(fake, "PATCH")
    assert patches[1][1] == "/repos/o/app/issues/comments/4"
    assert patches[1][2].startswith("### Assay — open questions\n✅ All questions answered.")
    assert patches[1][2].rstrip().endswith(QMARKER)
    assert result["questions"]["state"] == "answered"


def test_no_questions_and_no_earlier_comment_posts_nothing(svc, pr_session, tmp_path):
    _save(svc, pr_session)  # no "questions" key at all
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert len(_bodies(fake)) == 1  # the review only
    assert result["questions"] == {"state": "none", "count": 0, "answered": 0, "url": None}


def test_a_humans_questions_marker_comment_is_not_ours(svc, pr_session, tmp_path):
    _save(svc, pr_session, [])
    fake = Fake([[comment(4, "spoof " + QMARKER, user_type="User", login="mallory")]])
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert not _bodies(fake, "PATCH")


def test_could_not_complete_leaves_questions_alone(svc, project, tmp_path):
    fake = Fake([[comment(4, "### Assay — open questions\n\n**Q1** old\n" + QMARKER)]])
    result = ci.publish(svc, state(), TOKEN, tmp_path, failure="timed out", transport=httpx.MockTransport(fake))
    assert result["questions"] is None
    assert [p for _, p, _ in _bodies(fake)] == ["/repos/o/app/issues/7/comments"]


def test_markers_in_ai_text_are_defused(svc, pr_session, tmp_path):
    _save(svc, pr_session, [{"id": "Q1", "text": f"see {MARKER} and {QMARKER}"}], body=f"review {QMARKER}\n")
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    review_body, questions_body = (b for _, _, b in _bodies(fake, "POST"))
    assert QMARKER not in review_body and review_body.count(MARKER) == 1
    assert MARKER not in questions_body and questions_body.count(QMARKER) == 1


def test_compact_review_verdict_status_carries_the_verdict_and_links_the_review(svc, pr_session, tmp_path):
    body = ("## ❌ Needs QA or changes — ACME-12\n\n4 of 7 criteria met · 6 defects · 5 tests missing\n\n"
            "1 open question(s) → see the questions comment below\n\n### Not met\n| ID | Criterion | Problem |\n")
    _save(svc, pr_session, QUESTIONS[:1], body=body)
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    status = next(json.loads(b) for m, p, b in fake.writes if "/statuses/" in p)
    assert status["state"] == "failure" and status["description"] == "Needs QA or changes"
    assert status["target_url"] == "https://github.com/o/app/pull/7#issuecomment-new"


def test_parse_questions_round_trips():
    assert ci.parse_questions(ci.render_questions(QUESTIONS[:1])) == [{"id": "Q1", "text": "Is the limit 50 or 100?"}]
    assert ci.parse_questions("### Assay — open questions\n✅ All questions answered.\n" + QMARKER) == []


def test_questions_are_named_and_old_comments_still_parse():
    body = ci.render_questions([{"id": "Q3", "text": "Who unpins?"}])
    assert "**Question 3** Who unpins?" in body and "**Q3**" not in body
    assert "#" not in body.split("\n", 1)[1]  # GitHub would autolink "#3" to issue 3
    hashed = "### Assay — open questions\n\n**Question #1** Limit 50 or 100?\n\n**Question 2** Who unpins?\n\n" + QMARKER
    assert ci.parse_questions(hashed) == [{"id": "Q1", "text": "Limit 50 or 100?"}, {"id": "Q2", "text": "Who unpins?"}]
    old ="### Assay — open questions\n\n**Q1** Limit 50 or 100?\n\n**Q2** Who unpins?\n\n" + QMARKER
    assert ci.parse_questions(old) == [{"id": "Q1", "text": "Limit 50 or 100?"}, {"id": "Q2", "text": "Who unpins?"}]


def test_outdated_ignores_the_questions_comment():
    questions = {"id": 9, "user": {"type": "Bot", "login": "github-actions[bot]"},
                 "body": "### Assay — open questions\n\n**Q1** q\n\n" + QMARKER}
    api = Api([questions, review()])
    api.run()
    assert not api.writes("/comments/9")
    assert api.writes("/comments/5")
    only_questions = Api([questions])
    assert only_questions.run()["skipped"] == "no review yet"


# --- answered questions stay in the questions comment, ticked off with a link to the answer ---------------------

ANSWER = "https://github.com/o/app/pull/7#issuecomment-42"
MIXED = [{"id": "Q1", "text": "Is re-pinning allowed?", "status": "answered", "answered_by": "dana",
          "answer_url": ANSWER},
         {"id": "Q2", "text": "Who may unpin?", "status": "open"}]


def test_answered_questions_are_ticked_off_below_the_open_ones():
    body = ci.render_questions(MIXED)
    assert body.startswith(ci.QUESTIONS_HEADING + "\n")
    assert body.index("**Question 2** Who may unpin?") < body.index("Answered:")
    assert f"✅ ~~**Question 1** Is re-pinning allowed?~~ → [answered]({ANSWER}) by @dana" in body
    assert ci.QUESTIONS_CLOSING in body and body.rstrip().endswith(QMARKER)


def test_all_answered_keeps_the_list_and_drops_the_reply_line():
    body = ci.render_questions([MIXED[0]])
    assert body.startswith(ci.QUESTIONS_DONE_HEADING + "\n\n" + ci.QUESTIONS_ALL_ANSWERED)
    assert "~~**Question 1** Is re-pinning allowed?~~" in body
    assert ci.QUESTIONS_CLOSING not in body


def test_answered_line_round_trips_and_open_parse_ignores_it():
    body = ci.render_questions(MIXED)
    assert ci.parse_questions(body) == [{"id": "Q2", "text": "Who may unpin?"}]
    assert ci.parse_answered_questions(body) == [{"id": "Q1", "text": "Is re-pinning allowed?", "status": "answered",
                                                  "answered_by": "dana", "answer_url": ANSWER}]


def test_answered_line_without_safe_link_or_login():
    q = {"id": "Q4", "text": "x ~~y~~ z", "status": "answered", "answered_by": "@e vil<b>", "answer_url": "javascript:x"}
    line = [l for l in ci.render_questions([q]).splitlines() if l.startswith("✅ ~~")][0]
    assert line == "✅ ~~**Question 4** x y z~~ → answered by @evilb"


def test_post_edits_to_all_answered_with_the_ticked_list(svc, pr_session, tmp_path):
    _save(svc, pr_session, [MIXED[0]])
    fake = Fake([[comment(3, "old review\n" + MARKER),
                  comment(4, "### Assay — open questions\n\n**Question 1** Is re-pinning allowed?\n\n" + QMARKER)]])
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    edited = [json.loads(b)["body"] for m, p, b in fake.calls if m == "PATCH" and p.endswith("/comments/4")][0]
    assert ci.QUESTIONS_ALL_ANSWERED in edited and f"[answered]({ANSWER}) by @dana" in edited
    assert result["questions"]["state"] == "answered" and result["questions"]["answered"] == 1


def test_answered_only_with_no_earlier_comment_posts_nothing(svc, pr_session, tmp_path):
    _save(svc, pr_session, [MIXED[0]])
    fake = Fake()
    result = ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    assert result["questions"]["state"] == "none"
    assert not [c for c in fake.calls if c[0] == "POST" and QMARKER in (c[2] or "")]
