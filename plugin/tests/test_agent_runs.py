import stat

import pytest

from assay import agent_bindings, paths
from assay.errors import Conflict, Invalid


def _start(svc, browser=None, item="ACME-12", agent="explorer"):
    return svc.start_agent_run("ACME", agent, item, None, None, browser)


def test_two_same_agent_runs_same_item(svc, project):
    a, b = _start(svc), _start(svc)
    assert a.id != b.id and a.status == b.status == "running"
    assert len(svc.find_running("explorer", "ACME-12")) == 2
    assert len(svc.list_agent_runs("ACME")) == 2


def test_bind_then_conflict(svc, project):
    run = _start(svc)
    bound = svc.bind_agent_run(run.id, "agent-1", "s1")
    assert bound.claude_agent_id == "agent-1"
    assert svc.bind_agent_run(run.id, "agent-1", "s1").claude_agent_id == "agent-1"  # idempotent
    with pytest.raises(Conflict):
        svc.bind_agent_run(run.id, "agent-2", "s1")


def test_bind_needs_a_running_run(svc, project):
    run = _start(svc)
    svc.finish_agent_run(run.id, "done")
    with pytest.raises(Invalid):
        svc.bind_agent_run(run.id, "agent-1", None)


def test_mcp_browser_one_per_claude_session(svc, project):
    a, b = _start(svc, "mcp"), _start(svc, "mcp")
    svc.bind_agent_run(a.id, "agent-a", "s1")
    with pytest.raises(Conflict, match="use the cli driver"):
        svc.bind_agent_run(b.id, "agent-b", "s1")
    assert svc.bind_agent_run(b.id, "agent-b", "s2").claude_agent_id == "agent-b"
    c = _start(svc, "cli:assay-x")
    assert svc.bind_agent_run(c.id, "agent-c", "s1").claude_agent_id == "agent-c"


def test_unbound_run_never_blocks(svc, project, db):
    run = _start(svc)
    with db.connect() as conn:
        conn.execute("update agent_runs set started_at = now() - interval '7 hours' where id = %s", (run.id,))
    assert svc.get_agent_run(run.id).stale is True
    assert _start(svc).stale is False
    assert svc.finish_agent_run(run.id, "aborted").status == "aborted"
    assert [r.id for r in svc.list_agent_runs("ACME")] != [run.id]


def test_finish_rejects_bad_status(svc, project):
    with pytest.raises(Invalid):
        svc.finish_agent_run(_start(svc).id, "running")


def test_start_with_session_shows_key(svc, project):
    s = svc.open_session("ACME", "ACME-12", "A", "analysis")
    run = svc.start_agent_run("ACME", "explorer", "ACME-12", "story", s.key, None)
    assert run.session_key == s.key and run.project_key == "ACME" and run.host


def test_bindings_file_roundtrip_and_perms():
    data = {"agent_run_id": "r1", "agent": "explorer", "item": "ACME-12", "mode": None, "project": "ACME"}
    agent_bindings.write("claude-xyz", data)
    assert agent_bindings.read("claude-xyz") == data
    f = next(paths.agent_bindings_dir().glob("*.json"))
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert agent_bindings.read("other") is None
    assert agent_bindings.remove_for_run("r1") == 1
    assert agent_bindings.read("claude-xyz") is None


def test_bindings_write_is_atomic(monkeypatch):
    import os

    data = {"agent_run_id": "r1", "agent": "explorer", "item": "ACME-12", "mode": None, "project": "ACME"}
    agent_bindings.write("claude-xyz", data)
    d = paths.agent_bindings_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700

    def broken(src, dst):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", broken)
        with pytest.raises(OSError):
            agent_bindings.write("claude-xyz", {**data, "agent": "test-executor"})
    assert agent_bindings.read("claude-xyz") == data  # never half-written, never lost
    assert [f.name for f in d.iterdir()] == [next(d.glob("*.json")).name]  # no temp file left behind
