"""Phase 3.1 acceptance: the dogfooding day replayed through the CLI (executor rails, data issues, voiding, provenance)."""
import json

import pytest
from conftest import PNG_1X1

from assay.models import Step

NO_EVIDENCE = "step 1 cannot pass without evidence seen at this step: attach a screenshot first"
NO_ACTUAL = "a passed step needs --actual describing what you saw, not the expected text"
ONLY_DATA = "the only problems are data issues: finish with --verdict data_issue"


@pytest.fixture
def proj(svc, run_cli):
    p = svc.create_project("ACME", "Acme Notes", {
        "environments": {"staging": "https://staging.app.local"},
        "roles": {"member": {"description": "regular user"}}})
    run_cli("project", "use", "ACME")
    return p


@pytest.fixture
def cli(run_cli, tmp_path):
    """run_cli plus the files the documented commands take."""

    class Cli:
        def __call__(self, *argv, ok=True):
            return run_cli(*argv, ok=ok)

        def file(self, name, text):
            f = tmp_path / name
            f.write_text(text, encoding="utf-8")
            return f

        def shot(self, run, n):
            f = tmp_path / f"step-{n}.png"
            f.write_bytes(PNG_1X1)
            return run_cli("run", "evidence", run, f, "--label", f"step {n}", "--step", n, "--kind", "screenshot")

        def start(self, key):
            run = run_cli("run", "start", key, "--version", 1, "--env", "staging", "--driver", "cli")["run"]["id"]
            run_cli("run", "video", run, "unavailable", "--reason", "staging has no recorder")
            return run

        def finish(self, run, verdict, ok=True):
            return run_cli("run", "finish", run, "--verdict", verdict, "--actual-file",
                           self.file("actual.txt", "what happened"), ok=ok)

    return Cli()


def approved(svc, title, steps=1):
    t = svc.draft_test("ACME", title, "", [Step(f"Do {i}", f"Result {i}") for i in range(1, steps + 1)])
    return svc.approve_test(t.key, 1).key


def test_scripted_pass_without_evidence_is_refused(svc, proj, cli):
    key = approved(svc, "Owner shares", steps=2)
    run = cli.start(key)
    out = cli("run", "step", run, 1, "--status", "passed", "--actual", "all fine", ok=False)
    assert NO_EVIDENCE in json.dumps(out)
    cli.shot(run, 1)
    cli("run", "step", run, 1, "--status", "passed", "--actual", "the share dialog listed one recipient")
    cli.shot(run, 2)
    out = cli("run", "step", run, 2, "--status", "passed", "--actual", "result 2", ok=False)  # the expected text
    assert NO_ACTUAL in json.dumps(out)
    cli("run", "step", run, 2, "--status", "passed", "--actual", "the link was shown and copied")
    assert cli.finish(run, "pass")["run"]["verdict"] == "pass"


def test_data_mismatch_is_substituted_or_ends_as_data_issue(svc, proj, cli):
    substituted, missing = approved(svc, "Share with a member"), approved(svc, "Share with a guest")

    run = cli.start(substituted)
    cli.shot(run, 1)
    step = cli("run", "step", run, 1, "--status", "passed", "--actual", "the dialog listed the recipient",
               "--data-note", "used member2@x.test instead of member1@x.test: member1 is locked")["step"]
    assert step["data_note"].startswith("used member2@x.test instead of member1@x.test")
    cli("kb", "propose", "--project", "ACME", "--type", "test_data", "--title", "Member account that can be shared with",
        "--body-file", cli.file("td.md", "member2@x.test is free to share with on staging"))
    proposed = cli("kb", "list", "--project", "ACME", "--type", "test_data", "--status", "proposed")["knowledge"]
    assert [i["title"] for i in proposed] == ["Member account that can be shared with"]
    assert cli.finish(run, "pass")["run"]["verdict"] == "pass"

    run = cli.start(missing)
    cli.shot(run, 1)
    cli("run", "step", run, 1, "--status", "data_issue",
        "--reason", "no guest account exists; searched kb test_data and the users list", "--actual", "no guest found")
    assert ONLY_DATA in json.dumps(cli.finish(run, "fail", ok=False))
    assert cli.finish(run, "data_issue")["run"]["verdict"] == "data_issue"


def test_wrong_finished_run_is_voided_and_replaced(svc, proj, cli):
    key = approved(svc, "Owner shares")
    wrong = cli.start(key)
    cli.shot(wrong, 1)
    cli("run", "step", wrong, 1, "--status", "passed", "--actual", "looked right at the time")
    cli.finish(wrong, "pass")
    again = cli.start(key)
    cli.shot(again, 1)
    cli("run", "step", again, 1, "--status", "assertion_failed", "--actual", "the link was missing",
        "--reason", "no link")
    cli.finish(again, "fail")
    voided = cli("run", "void", wrong, "--reason", "recorded against the wrong account", "--replaced-by", again)["run"]
    assert voided["void_reason"] == "recorded against the wrong account" and voided["voided_at"]
    runs = {r["id"]: r for r in cli("run", "list", "--test", key)["runs"]}
    assert runs[wrong]["voided_at"] and not runs[again]["voided_at"]


def test_exploration_tests_show_on_its_session_and_export(svc, proj, cli, tmp_path):
    e = svc.start_exploration("ACME", "staging", ["member"], goal="Learn sharing")
    ar = svc.start_agent_run("ACME", "explorer", str(e.id), "survey", e.session, None)
    drafted = cli("test", "draft", "--file", cli.file("t.json", json.dumps({
        "title": "Share list shows recipients",
        "steps": [{"action": "Open the share dialog", "expected": "Shows the recipients", "basis": "observed"}]})),
        "--agent-run", ar.id)["test"]
    shown = cli("test", "show", drafted["key"])["test"]
    assert (shown["origin_session"], shown["provenance"]) == (e.session, "recorded")
    revised = cli("test", "revise", drafted["key"], "--base-version", 1, "--agent-run", ar.id, "--file", cli.file(
        "r.json", json.dumps({"title": "Share list shows every recipient"})))
    assert revised["test"]["key"] == drafted["key"]
    out = tmp_path / "exports"
    res = cli("export", "md", "tests", e.session, "--out", out)
    names = json.dumps(res)
    assert drafted["key"] in names
    text = next(out.rglob(f"{drafted['key']}*.md")).read_text()
    assert e.session in text and "recorded" in text
