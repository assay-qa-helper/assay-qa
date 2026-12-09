"""Phase 1 final review fixes: knowledge waiting count, ambiguous tracker gates, bindings on cancel/done,
dispatch into closed sessions, MCP clash hint, symlinked evidence folders."""
import pytest

from assay import config, connectors, evidence_sweep, hooks, paths
from assay.errors import Conflict, NotApproved
from assay.models import Citation, Step

POLICY = hooks.load_policy()
JIRA_COMMENT = {"tool_name": "mcp__jira__addCommentToJiraIssue", "tool_input": {"issueIdOrKey": "XY-1", "body": "hi"}}


def _bind(svc, run_id, agent_id="a1", agent_type="assay:explorer"):
    who = {"agent_id": agent_id, "agent_type": agent_type, "session_id": "s1"}
    d = hooks.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": f"assay dispatch bind {run_id}"}, **who},
                           POLICY, lambda: svc)
    assert d.allow, d.message
    return who


# 1. A session is Waiting only while a knowledge item's latest revision is proposed.

def test_session_ongoing_after_its_proposed_knowledge_is_confirmed(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = svc.start_agent_run("ACME", "tech-analyst", "ACME-12", None, s.key, None)
    src = svc.add_source("ACME", "document", "Spec", "Login needs a password", "doc:1")
    rev = svc.propose_knowledge("ACME", "heuristic", "Pw", "Login needs a password",
                                [Citation(src.id, "Login needs a password")], agent_run_id=run.id)
    svc.finish_agent_run(run.id, "done")
    s1 = svc.get_session(s.key)
    assert s1.display_status == "Waiting" and s1.waiting["proposed_knowledge"] == 1
    svc.revise_knowledge(rev.item_id, 1, status="confirmed")
    s2 = svc.get_session(s.key)
    assert s2.display_status == "Ongoing" and s2.waiting["proposed_knowledge"] == 0


# 2. Tracker writes for a subject with sessions in two projects.

@pytest.fixture
def two_projects(svc, project):
    svc.create_project("BETA", "Beta", {})
    svc.open_session("ACME", "XY-1", "A", "analysis")
    svc.open_session("BETA", "XY-1", "A", "analysis")
    svc.approve_gate("XY-1", "tracker_write", project="ACME")


def test_ambiguous_tracker_write_uses_the_active_project(svc, two_projects):
    config.set_value("active_project", "ACME")
    d = hooks.pre_tool_use(JIRA_COMMENT, POLICY, lambda: svc)
    assert d.allow, d.message
    config.set_value("active_project", "BETA")  # BETA's session has no tracker_write approval
    d = hooks.pre_tool_use(JIRA_COMMENT, POLICY, lambda: svc)
    assert not d.allow and "tracker_write" in d.message and "unavailable" not in d.message, d.message


def test_ambiguous_tracker_write_without_active_project_is_denied_with_its_own_message(svc, two_projects):
    d = hooks.pre_tool_use(JIRA_COMMENT, POLICY, lambda: svc)
    assert not d.allow
    assert ("XY-1 has QA sessions in several projects (ACME, BETA); set the active project "
            "(assay project use KEY) so the gate can be checked") in d.message, d.message
    assert "unavailable" not in d.message and "/assay:setup" not in d.message


class FakeTracker:
    def __init__(self):
        self.calls = []

    def add_comment(self, key, text):
        self.calls.append(("comment", key, text))
        return "c-1"

    def add_tag(self, key, tag):
        self.calls.append(("tag", key, tag))


def test_connector_gate_takes_the_project(svc, two_projects):
    fake = FakeTracker()
    assert connectors.post_comment(svc, "XY-1", "hello", fake, "ACME") == "c-1"
    connectors.add_tag(svc, "XY-1", "qa", fake, "ACME")
    with pytest.raises(NotApproved):
        connectors.post_comment(svc, "XY-1", "hello", fake, "BETA")
    assert fake.calls == [("comment", "XY-1", "hello"), ("tag", "XY-1", "qa")]


def test_story_comment_and_tag_cli_pass_the_project(run_cli, svc, two_projects, monkeypatch, tmp_path):
    fake = FakeTracker()
    monkeypatch.setattr(connectors, "for_project", lambda project: fake)
    body = tmp_path / "c.md"
    body.write_text("hello")
    assert run_cli("story", "comment", "XY-1", "--project", "ACME", "--body-file", body)["comment_id"] == "c-1"
    assert run_cli("story", "tag", "XY-1", "qa", "--project", "ACME")["tagged"] == "qa"
    run_cli("story", "comment", "XY-1", "--project", "BETA", "--body-file", body, ok=False)
    config.set_value("active_project", "ACME")  # no --project: the active project
    assert run_cli("story", "comment", "XY-1", "--body-file", body)["comment_id"] == "c-1"
    assert [c[0] for c in fake.calls] == ["comment", "tag", "comment"]


# 3. Cancel and done/abort remove the run's agent bindings.

def test_session_cancel_removes_the_bindings_of_aborted_runs(run_cli, svc, project):
    config.set_value("active_project", "ACME")
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", None, s.key, "cli:x")
    who = _bind(svc, run.id)
    assert hooks.resolve_profile(who) == "explorer"
    out = run_cli("session", "cancel", "ACME-12")
    assert svc.get_agent_run(run.id).status == "aborted"
    assert hooks.resolve_profile(who) == "unbound"
    assert out["aborted_runs"] == [str(run.id)]


def test_close_session_exposes_aborted_run_ids(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", None, s.key, "cli:x")
    aborted = []
    assert svc.close_session(s.key, cancel=True, aborted=aborted).lifecycle == "cancelled"
    assert aborted == [str(run.id)]


def test_dispatch_done_on_an_aborted_run_removes_its_binding(run_cli, svc, project):
    config.set_value("active_project", "ACME")
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", None, s.key, "cli:x")
    who = _bind(svc, run.id)
    svc.finish_agent_run(run.id, "aborted")
    assert hooks.resolve_profile(who) == "explorer"
    out = run_cli("dispatch", "done", run.id)
    assert out["agent_run"]["status"] == "aborted"
    assert "already aborted" in out["note"]
    assert hooks.resolve_profile(who) == "unbound"
    out = run_cli("dispatch", "abort", run.id)  # abort on a finished run: also no error
    assert "already aborted" in out["note"]


# 4. dispatch start refuses a closed or cancelled session.

@pytest.mark.parametrize("verb,lifecycle", [("close", "closed"), ("cancel", "cancelled")])
def test_dispatch_start_refuses_a_finished_session(run_cli, svc, project, verb, lifecycle):
    config.set_value("active_project", "ACME")
    run_cli("session", "init", "ACME-12", "--flow", "A", "--mode", "analysis")
    run_cli("session", verb, "ACME-12")
    out = run_cli("dispatch", "start", "explorer", "ACME-12", ok=False)
    how = ("reopen it with: assay session init ACME-12 --flow" if lifecycle == "closed"
           else "start a new one with: assay session init ACME-12 --new")  # a story's closed session is reopened
    assert out["error"]["message"].startswith(f"ACME-12's newest session ACME-W1 is {lifecycle}; {how}")
    assert svc.list_agent_runs("ACME", None) == []
    pr = run_cli("dispatch", "start", "tech-analyst", "PR-7", "--mode", "pr", "--param", "change=7")
    assert pr["agent_run_id"]


# 6. The MCP browser clash says how to recover from a crashed agent.

def test_mcp_clash_message_tells_how_to_abort_a_crashed_agent(svc, project):
    a = svc.start_agent_run("ACME", "explorer", "ACME-12", None, None, "mcp")
    b = svc.start_agent_run("ACME", "explorer", "ACME-13", None, None, "mcp")
    svc.bind_agent_run(a.id, "agent-a", "s1")
    with pytest.raises(Conflict) as exc:
        svc.bind_agent_run(b.id, "agent-b", "s1")
    assert exc.value.message.startswith("another browser agent uses the MCP browser in this Claude session; "
                                        "use the cli driver")
    assert exc.value.message.endswith("; if that agent crashed, abort its run: assay dispatch status, "
                                      "then assay dispatch abort <id>")


# 7. The evidence sweep skips a run folder that is a symlink.

def test_sweep_skips_symlinked_run_folders(svc, project, tmp_path, monkeypatch):
    import uuid

    t = svc.draft_test("ACME", "Owner shares", "", [Step("Share", "Shared")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not evidence")
    paths.tmp_dir().mkdir(parents=True, exist_ok=True)
    (paths.tmp_dir() / str(run.id)).symlink_to(outside, target_is_directory=True)
    (paths.tmp_dir() / str(uuid.uuid4())).symlink_to(outside, target_is_directory=True)
    hashed = []
    real = evidence_sweep._sha256
    monkeypatch.setattr(evidence_sweep, "_sha256", lambda f: hashed.append(f) or real(f))
    out = evidence_sweep.sweep(svc)
    assert out == {"runs": [], "unknown_folders": []}
    assert hashed == []
