"""Bugs: drafts wait for the user; filing, linking and dismissing are their decisions; each bug names its runs and
tests."""
import json

import pytest

from assay import connectors, hooks
from assay.errors import Conflict, Invalid, NotFound
from assay.models import Step
from conftest import pass_step, start_video


@pytest.fixture
def acme(svc):
    svc.create_project("ACME", "Acme Notes", {"tracker": {"type": "youtrack", "base_url": "https://yt.example.test",
                                                           "token_alias": "youtrack"},
                                              "environments": {"staging": "https://staging.example.test"}})
    draft = svc.draft_test("ACME", "Coupon applies", "", [Step("Apply SAVE10", "10% off")])
    run = svc.start_run(draft.key, 1, "staging", kind="trial")
    svc.finish_run(run.id, "No discount", "mismatch")
    other = svc.draft_test("ACME", "Login", "", [Step("Log in", "Home")])
    return {"test": draft.key, "run": str(run.id), "other": other.key}


def test_a_draft_names_its_runs_and_tests(svc, acme):
    bug = svc.draft_bug("ACME", "Coupon gives no discount", "Steps…", {"fields": {"Priority": "Major"}},
                        run_ids=[acme["run"]], test_keys=[acme["other"]])
    assert (bug.key, bug.status, bug.tracker_key) == ("ACME-B1", "draft", None)
    assert bug.run_ids == [acme["run"]] and bug.test_keys == [acme["test"], acme["other"]]  # the run's test joins
    assert svc.draft_bug("ACME", "Second").key == "ACME-B2"
    assert [b.key for b in svc.list_bugs("ACME")] == ["ACME-B2", "ACME-B1"]
    assert [b.key for b in svc.list_bugs("ACME", test_key=acme["test"])] == ["ACME-B1"]
    assert [b.key for b in svc.list_bugs("ACME", run_id=acme["run"])] == ["ACME-B1"]
    assert [b.key for b in svc.list_bugs("ACME", status="filed")] == []
    with pytest.raises(Invalid):
        svc.draft_bug("ACME", "  ")
    with pytest.raises(NotFound):
        svc.draft_bug("ACME", "x", test_keys=["ACME-T99"])


def test_filing_dismissing_and_settled_bugs(svc, acme):
    b1 = svc.draft_bug("ACME", "One")
    updated = svc.update_bug(b1.key, summary="One, clearer", run_ids=[acme["run"]])
    assert updated.summary == "One, clearer" and updated.run_ids == [acme["run"]]
    filed = svc.mark_bug_filed(b1.key, "SHOP-7", "https://yt.example.test/issue/SHOP-7")
    assert (filed.status, filed.tracker_key, filed.decided_by) == ("filed", "SHOP-7", "tester")
    with pytest.raises(Conflict):
        svc.update_bug(b1.key, summary="late")
    with pytest.raises(Conflict):
        svc.mark_bug_filed(b1.key, "SHOP-8")
    b2 = svc.draft_bug("ACME", "Not a bug")
    assert svc.dismiss_bug(b2.key, "works as designed").status == "dismissed"
    with pytest.raises(Conflict):
        svc.dismiss_bug(b2.key)
    by_hand = svc.record_filed_bug("ACME", "SHOP-9", "Filed by hand", run_ids=[acme["run"]])
    assert (by_hand.status, by_hand.tracker_key, by_hand.test_keys) == ("filed", "SHOP-9", [acme["test"]])


def test_cli_draft_create_link_and_list(run_cli, svc, acme, tmp_path, monkeypatch):
    created = []

    class FakeTracker:
        def create_issue(self, project, summary, description, fields=None, links=(), attachments=()):
            created.append((project, summary, fields, list(links)))
            return f"SHOP-{len(created)}"

    monkeypatch.setattr(connectors, "for_project", lambda project: FakeTracker())
    run_cli("project", "use", "ACME")
    f = tmp_path / "bug.json"
    f.write_text(json.dumps({"summary": "Coupon gives no discount", "description": "Steps…",
                             "fields": {"Priority": "Major"}, "links": [{"type": "relates to", "key": "ACME-12"}],
                             "runs": [acme["run"]]}))
    bug = run_cli("bug", "draft", "--file", str(f))["bug"]
    assert (bug["key"], bug["status"], bug["run_ids"], bug["test_keys"]) == ("ACME-B1", "draft", [acme["run"]],
                                                                             [acme["test"]])
    out = run_cli("bug", "create", "ACME-B1")
    assert out["key"] == "SHOP-1" and out["bug"]["status"] == "filed"
    assert out["bug"]["tracker_url"] == "https://yt.example.test/issue/SHOP-1"
    assert created == [("ACME", "Coupon gives no discount", {"Priority": "Major"}, [("relates to", "ACME-12")])]
    out = run_cli("bug", "create", "--file", str(f))  # a file, as before: filed and kept too
    assert out["key"] == "SHOP-2" and out["bug"]["key"] == "ACME-B2" and out["bug"]["run_ids"] == [acme["run"]]
    linked = run_cli("bug", "link", "--tracker-key", "SHOP-77", "--summary", "Seen by hand", "--test", acme["other"])
    assert linked["bug"]["tracker_key"] == "SHOP-77" and linked["bug"]["test_keys"] == [acme["other"]]
    draft2 = run_cli("bug", "draft", "--file", str(f))["bug"]["key"]
    assert run_cli("bug", "link", draft2, "--tracker-key", "SHOP-80")["bug"]["status"] == "filed"
    assert [b["key"] for b in run_cli("bug", "list", "--status", "filed")["bugs"]] == [
        "ACME-B4", "ACME-B3", "ACME-B2", "ACME-B1"]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"summary": "x", "colour": "red"}))
    assert run_cli("bug", "draft", "--file", str(bad), ok=False)["error"]["code"] == "invalid"
    assert run_cli("bug", "create", "ACME-B1", ok=False)["error"]["code"] == "invalid"  # already filed


def test_only_the_main_session_files_links_or_dismisses(svc):
    policy = hooks.load_policy()
    rules = hooks.effective_rules(policy, "explorer")
    import re

    def denied(cmd):
        return any(re.search(p, cmd) for p in rules["deny_bash"])

    for cmd in ("assay bug create ACME-B1", "assay bug link ACME-B1 --tracker-key X", "assay bug dismiss ACME-B1"):
        assert denied(cmd), cmd
    assert not denied("assay bug draft --file b.json") and not denied("assay bug list")


def test_import_keeps_bugs_filed_before_assay_kept_them(svc, acme, run_cli):
    """Bug triage fetched each new issue as a source; one that says "Found by <test>" becomes a filed bug with that
    test and its last mismatched or failed run. Running it again adds nothing."""
    content = ("# SHOP-7: Coupon gives no discount\n\nStatus: To Do\nURL: https://yt.example.test/issue/SHOP-7\n\n"
               f"## Description\n\nSteps…\n\nFound by {acme['test']} (trial).")
    svc.add_source("ACME", "issue_snapshot", "SHOP-7: Coupon gives no discount", content,
                   "https://yt.example.test/issue/SHOP-7")
    svc.add_source("ACME", "issue_snapshot", "ACME-12: Share a notebook", "# ACME-12\n\nA story.", "https://x/ACME-12")
    run_cli("project", "use", "ACME")
    dry = run_cli("bug", "import", "--dry-run")
    assert dry["dry_run"] and [(b["tracker_key"], b["tests"], b["runs"]) for b in dry["bugs"]] == [
        ("SHOP-7", [acme["test"]], [acme["run"]])]
    assert svc.list_bugs("ACME") == []
    out = run_cli("bug", "import")["bugs"]
    assert [(b["key"], b["tracker_key"]) for b in out] == [("ACME-B1", "SHOP-7")]
    bug = svc.get_bug("ACME-B1")
    assert (bug.status, bug.summary, bug.tracker_url, bug.run_ids, bug.test_keys) == (
        "filed", "Coupon gives no discount", "https://yt.example.test/issue/SHOP-7", [acme["run"]], [acme["test"]])
    assert run_cli("bug", "import")["bugs"] == []


def test_a_partly_created_issue_is_kept_and_never_filed_twice(run_cli, svc, acme, monkeypatch):
    """The tracker made the issue but an attachment or link failed: the bug is filed with that key, the failed steps
    are reported (and kept in its note), and a second `bug create` is refused instead of making a duplicate."""
    from assay.errors import PartiallyCreated

    calls = []

    class HalfTracker:
        def create_issue(self, project, summary, description, fields=None, links=(), attachments=()):
            calls.append(summary)
            raise PartiallyCreated("SHOP-5", ["attaching shot.png failed (HTTP 500)"])

    monkeypatch.setattr(connectors, "for_project", lambda project: HalfTracker())
    run_cli("project", "use", "ACME")
    svc.draft_bug("ACME", "Coupon gives no discount", "Steps…")
    out = run_cli("bug", "create", "ACME-B1")
    assert out["key"] == "SHOP-5" and out["incomplete"] == ["attaching shot.png failed (HTTP 500)"]
    bug = svc.get_bug("ACME-B1")
    assert (bug.status, bug.tracker_key) == ("filed", "SHOP-5") and "attaching shot.png failed" in bug.note
    assert run_cli("bug", "create", "ACME-B1", ok=False)["error"]["code"] == "invalid"
    assert calls == ["Coupon gives no discount"]  # the tracker was asked once


def test_update_clears_what_the_file_empties_and_keeps_what_it_leaves_out(run_cli, svc, acme, tmp_path):
    run_cli("project", "use", "ACME")
    first = tmp_path / "d.json"
    first.write_text(json.dumps({"summary": "S", "description": "D", "attachments": ["old.log"],
                                 "links": [{"type": "relates to", "key": "ACME-1"}], "fields": {"Priority": "Major"},
                                 "project": "SHOP"}))
    run_cli("bug", "draft", "--file", str(first))
    upd = tmp_path / "u.json"
    upd.write_text(json.dumps({"attachments": [], "fields": {}, "project": None}))
    fields = run_cli("bug", "update", "ACME-B1", "--file", str(upd))["bug"]["fields"]
    assert fields == {"links": [{"type": "relates to", "key": "ACME-1"}]}  # cleared three, kept links
    upd.write_text(json.dumps({"summary": "S2"}))
    assert run_cli("bug", "update", "ACME-B1", "--file", str(upd))["bug"]["fields"] == fields


def _page_html(svc, acme, tmp_path):
    f = tmp_path / "page.html"
    f.write_text("<p>hi</p>")
    return svc.add_evidence(acme["run"], f, "page", kind="page_html", after_run=True)


def test_bug_create_refuses_page_html_attachment(run_cli, svc, acme, tmp_path, monkeypatch):
    ev = _page_html(svc, acme, tmp_path)
    monkeypatch.setattr(connectors, "for_project", lambda project: pytest.fail("must not reach the tracker"))
    run_cli("project", "use", "ACME")
    f = tmp_path / "bug.json"
    f.write_text(json.dumps({"summary": "S", "description": "D", "attachments": [ev.path]}))
    out = run_cli("bug", "create", "--file", str(f), ok=False)
    assert out["error"]["code"] == "invalid" and "page HTML stays in Assay" in out["error"]["message"]
    assert run_cli("bug", "draft", "--file", str(f), ok=False)["error"]["code"] == "invalid"


def test_bug_create_refuses_tmp_html_attachment(run_cli, svc, acme, tmp_path, monkeypatch):
    from assay import paths
    paths.tmp_dir().mkdir(parents=True, exist_ok=True)
    page = paths.tmp_dir() / "dump.html"
    page.write_text("<p>x</p>")
    monkeypatch.setattr(connectors, "for_project", lambda project: pytest.fail("must not reach the tracker"))
    run_cli("project", "use", "ACME")
    f = tmp_path / "bug.json"
    f.write_text(json.dumps({"summary": "S", "description": "D", "attachments": [str(page)]}))
    out = run_cli("bug", "create", "--file", str(f), ok=False)
    assert out["error"]["code"] == "invalid" and "page HTML stays in Assay" in out["error"]["message"]


def test_bug_create_refuses_kind_null_html_evidence(run_cli, svc, acme, tmp_path, monkeypatch):
    """Evidence stored before kinds existed (kind NULL, text/html) is page HTML too."""
    ev = _page_html(svc, acme, tmp_path)
    with svc.db.connect() as conn:
        conn.execute("update evidence set kind = null where id = %s", (ev.id,))
    monkeypatch.setattr(connectors, "for_project", lambda project: pytest.fail("must not reach the tracker"))
    run_cli("project", "use", "ACME")
    f = tmp_path / "bug.json"
    f.write_text(json.dumps({"summary": "S", "description": "D", "attachments": [ev.path]}))
    out = run_cli("bug", "create", "--file", str(f), ok=False)
    assert out["error"]["code"] == "invalid" and "page HTML stays in Assay" in out["error"]["message"]


# ---- bugs linked to a run by hand ----

@pytest.fixture
def passed(svc, acme):
    svc.approve_test(acme["other"], 1)
    run = svc.start_run(acme["other"], 1, "staging")
    pass_step(svc, run.id, 1, "Home shown")
    svc.finish_run(run.id, "Home shown", "pass")
    return str(run.id)


def test_link_two_bugs_to_passed_run_keeps_verdict(svc, acme, passed):
    first = svc.link_run_bugs(passed, ["https://yt.example.test/issue/WEB-7/some-title", "WEB-8"], step=1,
                              note="seen after login", lookup=lambda k: f"Summary of {k}")
    assert [(r["bug"], r["created"], r["already_linked"]) for r in first] == [
        ("ACME-B1", True, False), ("ACME-B2", True, False)]
    run = svc.get_run(passed)
    assert (run.verdict, run.status, run.kind) == ("pass", "finished", "official")
    got = svc.run_bugs(passed)
    assert [(b["tracker_key"], b["summary"], b["status"], b["step"], b["note"], b["manual"]) for b in got] == [
        ("WEB-7", "Summary of WEB-7", "filed", 1, "seen after login", True),
        ("WEB-8", "Summary of WEB-8", "filed", 1, "seen after login", True)]
    assert got[0]["tracker_url"] == "https://yt.example.test/issue/WEB-7"
    assert [b.key for b in svc.list_bugs("ACME", run_id=passed)] == ["ACME-B2", "ACME-B1"]
    assert svc.get_bug("ACME-B1").test_keys == [acme["other"]]
    again = svc.link_run_bugs(passed, ["WEB-7"], lookup=lambda k: "unused")
    assert [(r["bug"], r["created"], r["already_linked"]) for r in again] == [("ACME-B1", False, True)]
    assert len(svc.list_bugs("ACME")) == 2 and len(svc.run_bugs(passed)) == 2
    assert svc.get_run(passed).verdict == "pass"


def test_link_by_assay_key_and_existing_tracker_key(svc, acme, passed):
    draft = svc.draft_bug("ACME", "A draft")
    filed = svc.record_filed_bug("ACME", "WEB-9", "Already kept")
    got = svc.link_run_bugs(passed, [draft.key, "WEB-9"])
    assert [(r["bug"], r["created"]) for r in got] == [(draft.key, False), (filed.key, False)]
    with pytest.raises(NotFound):
        svc.link_run_bugs(passed, ["ACME-B99"])


def test_one_bad_link_refuses_the_whole_call(svc, acme, passed):
    with pytest.raises(Invalid, match="not a tracker link or key: 'hello'"):
        svc.link_run_bugs(passed, ["WEB-1", "hello", "WEB-2"], lookup=lambda k: k)
    assert svc.list_bugs("ACME") == [] and svc.run_bugs(passed) == []
    with pytest.raises(Invalid, match="step must be between 1 and 1"):
        svc.link_run_bugs(passed, ["WEB-1"], step=2)
    assert svc.list_bugs("ACME") == []


def test_duplicate_in_one_call_links_once(svc, acme, passed):
    got = svc.link_run_bugs(passed, ["WEB-5", "https://x.atlassian.net/browse/WEB-5", "WEB-5"], lookup=lambda k: k)
    assert [(r["bug"], r["created"]) for r in got] == [("ACME-B1", True)]
    assert len(svc.list_bugs("ACME")) == 1 and len(svc.run_bugs(passed)) == 1


@pytest.mark.parametrize("text,expected", [
    ("https://x.atlassian.net/browse/WEB-12", ("tracker", "WEB-12")),
    ("https://yt.example/issue/WEB-7/some-title", ("tracker", "WEB-7")),
    ("  WEB-3 ", ("tracker", "WEB-3")),
    ("ACME-B3", ("assay", "ACME-B3")),
])
def test_link_parsing(text, expected):
    from assay.service.bugs import parse_bug_link

    assert parse_bug_link(text) == expected


@pytest.mark.parametrize("text", ["hello", "", "https://x.example/other/WEB-1", "web-1"])
def test_link_parsing_refuses(text):
    from assay.service.bugs import parse_bug_link

    with pytest.raises(Invalid, match="not a tracker link or key"):
        parse_bug_link(text)


def test_lookup_failure_falls_back_to_key(svc, acme, passed):
    def boom(key):
        raise RuntimeError("tracker down")

    svc.link_run_bugs(passed, ["WEB-1"], lookup=boom)
    svc.link_run_bugs(passed, ["WEB-2"], lookup=lambda k: None)
    svc.link_run_bugs(passed, ["WEB-3"])
    assert [b["summary"] for b in svc.run_bugs(passed)] == ["WEB-1", "WEB-2", "WEB-3"]


def test_remove_keeps_bug_tests(svc, acme, passed):
    svc.link_run_bugs(passed, ["WEB-1", "WEB-2"])
    assert svc.unlink_run_bug(passed, "WEB-1") is True
    assert svc.unlink_run_bug(passed, "ACME-B2") is True
    assert svc.unlink_run_bug(passed, "WEB-1") is False
    assert svc.run_bugs(passed) == []
    assert svc.get_bug("ACME-B1").test_keys == [acme["other"]] and svc.get_bug("ACME-B1").run_ids == []


def test_run_bugs_cli(run_cli, svc, acme, passed):
    out = run_cli("run", "bugs", passed, "add", "WEB-1", "https://x.atlassian.net/browse/WEB-2", "--step", "1",
                  "--note", "n")
    assert [r["created"] for r in out["results"]] == [True, True]
    assert [(b["tracker_key"], b["step"], b["note"]) for b in run_cli("run", "bugs", passed, "list")["bugs"]] == [
        ("WEB-1", 1, "n"), ("WEB-2", 1, "n")]
    assert run_cli("run", "bugs", passed, "remove", "WEB-1")["removed"] is True
    run_cli("run", "bugs", passed, "add", "nonsense", ok=False)
    assert [b["tracker_key"] for b in run_cli("run", "bugs", passed, "list")["bugs"]] == ["WEB-2"]


def test_a_key_filed_while_the_tracker_is_read_is_reused(svc, acme, passed):
    """Two people paste the same new key: the second one's write finds the bug the first filed, not a duplicate."""
    def lookup(key):
        svc.record_filed_bug("ACME", key, "Filed by someone else")  # lands between the read and the write
        return "Summary"

    got = svc.link_run_bugs(passed, ["WEB-5"], lookup=lookup)
    assert [(r["bug"], r["created"]) for r in got] == [("ACME-B1", False)]
    assert len(svc.list_bugs("ACME")) == 1 and len(svc.run_bugs(passed)) == 1
