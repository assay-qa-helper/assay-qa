"""The PR check's tally line is computed from the saved findings, so every run counts the same way: a criterion is
met when implemented or pre-existing (tested or not), every unmet criterion is a defect, and other defects, test
gaps and risks count while open."""
import json

import httpx

from assay import ci

from test_ci_publish import TOKEN, TITLE, Fake, pr_session, state  # noqa: F401


def crit(n, verdict, status="still open"):
    return {"id": f"AC{n}", "kind": "criterion", "summary": f"criterion {n}", "verdict": verdict, "status": status}


def open_(fid, kind):
    return {"id": fid, "kind": kind, "summary": fid, "status": "still open"}


# RND-915 as both PR checks found it: AC1/AC6 implemented, AC7 pre-existing, AC2-AC5 not met, one other defect.
RND_915 = ([crit(1, "implemented", "fixed"), crit(2, "partial"), crit(3, "differs"), crit(4, "differs"),
            crit(5, "not found"), crit(6, "implemented", "fixed"), crit(7, "pre-existing", "fixed"),
            open_("D5", "defect"), open_("R1", "regression"), open_("Q1", "question")]
           + [open_(f"T{n}", "test") for n in range(1, 8)])


def test_rnd_915_counts_met_criteria_regardless_of_tests():
    assert ci.tally_line(RND_915) == \
        "3 of 7 criteria met · 5 defects (4 criteria not met, 1 other) · 7 tests missing · 1 regression risk"


def test_implemented_criterion_left_open_still_counts_as_met():
    # an older review left "implemented, no test" criteria open; the verdict decides, the test gap is a T finding
    assert ci.tally_line([crit(1, "implemented"), crit(2, "pre-existing"), open_("T1", "test")]) == \
        "all 2 criteria met · 1 test missing"


def test_only_criteria_not_met_or_only_other_defects():
    assert ci.tally_line([crit(1, "differs"), crit(2, "implemented", "fixed")]) == \
        "1 of 2 criteria met · 1 defect (criterion not met)"
    assert ci.tally_line([crit(1, "implemented", "fixed"), open_("D1", "defect"), open_("D2", "defect")]) == \
        "all 1 criteria met · 2 defects"


def test_unclear_and_not_code_visible_are_not_verified_not_defects():
    got = ci.tally_line([crit(1, "unclear (open question: Q1)"), crit(2, "not code-visible"),
                         crit(3, "implemented", "fixed")])
    assert got == "1 of 3 criteria met · 2 criteria not verified"


def test_closed_findings_do_not_count():
    findings = [crit(1, "differs", "fixed"), crit(2, "partial", "resolved by discussion"),
                crit(3, "partial", "moved out of scope by discussion"),
                {**open_("D1", "defect"), "status": "fixed"}, {**open_("T1", "test"), "status": "resolved by discussion"},
                {**open_("R1", "regression"), "status": "disputed"}, open_("F1", "flag"), open_("C1", "root-cause")]
    assert ci.tally_line(findings) == "all 2 criteria met · 1 regression risk · 1 flag gap · 1 root-cause concern"


def test_all_clear_and_nothing_to_count():
    assert ci.tally_line([crit(1, "implemented", "fixed")]) == "all 1 criteria met · no findings"
    assert ci.tally_line([]) is None and ci.tally_line(None) is None and ci.tally_line("junk") is None


def test_apply_tally_replaces_the_line_under_the_headline():
    body = ("## ❌ Needs QA or changes — RND-915\n\n1 of 7 criteria met · 5 defects · 7 tests missing\n\n"
            "1 open question(s) → see the questions comment below\n\n### Defects\n")
    got = ci.apply_tally(body, RND_915)
    assert got.split("\n")[2].startswith("3 of 7 criteria met · 5 defects (4 criteria not met, 1 other)")
    assert got.split("\n")[3:] == body.split("\n")[3:]


def test_apply_tally_inserts_when_the_review_wrote_none():
    body = "## ⚪ Ready with concerns — X-1\n\n1 open question(s) → see the questions comment below\n"
    got = ci.apply_tally(body, [crit(1, "implemented", "fixed"), open_("T1", "test")])
    assert got.split("\n")[:5] == ["## ⚪ Ready with concerns — X-1", "", "all 1 criteria met · 1 test missing", "",
                                   "1 open question(s) → see the questions comment below"]


def test_apply_tally_leaves_body_without_headline_or_counts():
    assert ci.apply_tally("Verdict.\n", RND_915) == "Verdict.\n"
    body = "## ✅ Ready — no QA needed — X-1\n\nall good\n"
    assert ci.apply_tally(body, []) == body


def test_publish_posts_the_computed_tally(svc, pr_session, tmp_path):
    body = "## ❌ Needs QA or changes — RND-915\n\n1 of 7 criteria met · 5 defects\n\n### Defects\n"
    svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title=TITLE, body_md=body,
                      data={"verdict": "Needs QA or changes", "findings": RND_915})
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    posted = json.loads(fake.writes[0][2])["body"]
    assert "3 of 7 criteria met · 5 defects (4 criteria not met, 1 other)" in posted
    assert "1 of 7 criteria met" not in posted
    assert (tmp_path / "pr-check.md").read_text() == posted
    assert (tmp_path / "pr-check-artifact.md").read_text() == body  # the saved version, byte for byte


def test_security_and_performance_risks_are_counted_while_open():
    findings = [crit(1, "implemented", "fixed"), open_("S1", "security"), open_("S2", "security"),
                open_("P1", "performance"), {**open_("P2", "performance"), "status": "fixed"}]
    assert ci.tally_line(findings) == "all 1 criteria met · 2 security risks · 1 performance risk"
