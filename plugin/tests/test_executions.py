import pytest

from conftest import attach_proof, pass_step, pass_steps, start_video
from assay.errors import Invalid, NotApproved, NotFound
from assay.models import Step

ENVS = {"environments": {"staging": "https://staging.app.local", "preview": "https://preview.app.local"}}


def mk(svc, project="ACME", title="Owner shares", area=None):
    t = svc.draft_test(project, title, "", [Step("Share", "Shared")], story_ref="ACME-1", area_ref=area)
    return svc.approve_test(t.key, 1)


@pytest.fixture
def acme(svc):
    return svc.create_project("ACME", "Acme Notes", ENVS)


@pytest.fixture
def three(svc, acme):
    return [mk(svc, title=f"Test {i}") for i in (1, 2, 3)]


def _items(e):
    return [(i.test_key, i.version, i.position, i.from_plan) for i in e.items]


def test_start_mixes_tests_sets_plans_dedup_first(svc, three):
    s1 = svc.create_set("ACME", "Cart")
    svc.add_to_set(s1.key, ["ACME-T2", "ACME-T1"])
    p1 = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p1.key, ["ACME-T1", s1.key])
    out = svc.start_execution("ACME", ["ACME-T3", "ACME-P1"], "staging")
    e = out["execution"]
    assert e.key == "ACME-E1"
    assert _items(e) == [("ACME-T3", 1, 1, None), ("ACME-T1", 1, 2, "ACME-P1"), ("ACME-T2", 1, 3, "ACME-P1")]
    assert e.plan_keys == ["ACME-P1"]
    assert (e.title, e.environment, e.status, e.parent_key, e.sub_keys) == (
        "ACME-T3, ACME-P1", "staging", "open", None, [])
    assert all(i.verdict == "not_run" and i.run_ids == [] for i in e.items)
    assert out["skipped"] == []
    assert svc.get_session("ACME-E1").state["flow"] == "execution"
    assert svc.get_execution("ACME-E1") == e


def test_start_skips_drafts_and_retired_with_reason(svc, acme):
    ok = mk(svc)
    draft = svc.draft_test("ACME", "Draft", "", [Step("a", "b")])
    gone = mk(svc, title="Gone")
    svc.retire_test(gone.key, 1)
    out = svc.start_execution("ACME", [ok.key, draft.key, gone.key], "staging", title="Smoke")
    assert [i.test_key for i in out["execution"].items] == [ok.key]
    assert out["execution"].title == "Smoke"
    reasons = {s["test_key"]: s["reason"] for s in out["skipped"]}
    assert set(reasons) == {draft.key, gone.key}
    assert "draft" in reasons[draft.key] and "retired" in reasons[gone.key]


def test_start_pins_latest_approved_when_newer_draft(svc, acme):
    t = mk(svc)
    svc.revise_test(t.key, 1, title="Newer")
    e = svc.start_execution("ACME", [t.key], "staging")["execution"]
    assert e.items[0].version == 1


def test_start_with_unknown_key_creates_nothing(svc, three):
    with pytest.raises(NotFound):
        svc.start_execution("ACME", ["ACME-T1", "ACME-T99"], "staging")
    assert svc.list_executions("ACME") == []


def test_start_refuses_foreign_key_and_unknown_environment(svc, three):
    svc.create_project("OTHR", "Other", ENVS)
    mk(svc, project="OTHR")
    with pytest.raises(Invalid, match="OTHR-T1"):
        svc.start_execution("ACME", ["ACME-T1", "OTHR-T1"], "staging")
    with pytest.raises(NotFound, match="nowhere"):
        svc.start_execution("ACME", ["ACME-T1"], "nowhere")
    with pytest.raises(Invalid):
        svc.start_execution("ACME", ["ACME-X1"], "staging")
    assert svc.list_executions("ACME") == []


def test_start_refuses_archived_set_or_plan(svc, three):
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, ["ACME-T1"])
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, ["ACME-T2"])
    svc.archive_set(s.key)
    svc.archive_plan(p.key)
    with pytest.raises(Invalid, match=s.key):
        svc.start_execution("ACME", [s.key], "staging")
    with pytest.raises(Invalid, match=p.key):
        svc.start_execution("ACME", [p.key], "staging")
    assert svc.list_executions("ACME") == []


def test_archived_set_inside_plan_still_expands(svc, three):
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, ["ACME-T1"])
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, [s.key])
    svc.archive_set(s.key)
    e = svc.start_execution("ACME", [p.key], "staging")["execution"]
    assert [i.test_key for i in e.items] == ["ACME-T1"]


def test_empty_resolution_invalid(svc, acme):
    s = svc.create_set("ACME", "Empty")
    draft = svc.draft_test("ACME", "Draft", "", [Step("a", "b")])
    with pytest.raises(Invalid):
        svc.start_execution("ACME", [s.key], "staging")
    with pytest.raises(Invalid):
        svc.start_execution("ACME", [draft.key], "staging")
    assert svc.list_executions("ACME") == []


def test_items_frozen_after_set_change_and_revision(svc, three):
    s = svc.create_set("ACME", "Cart")
    svc.add_to_set(s.key, ["ACME-T1"])
    e = svc.start_execution("ACME", [s.key], "staging")["execution"]
    svc.add_to_set(s.key, ["ACME-T2"])
    svc.revise_test("ACME-T1", 1, title="Changed")
    svc.approve_test("ACME-T1", 2)
    got = svc.get_execution(e.key)
    assert _items(got) == [("ACME-T1", 1, 1, None)]


def test_run_requires_gate_open_execution_item_and_pinned_version(svc, three):
    e = svc.start_execution("ACME", ["ACME-T1", "ACME-T2"], "staging")["execution"]
    with pytest.raises(NotApproved, match=f"assay gate approve {e.key} execution"):
        svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    svc.approve_gate(e.key, "execution")
    svc.revise_test("ACME-T1", 1, title="Changed")
    svc.approve_test("ACME-T1", 2)
    with pytest.raises(Invalid, match="v1"):
        svc.start_run("ACME-T1", 2, "staging", execution=e.key)
    with pytest.raises(Invalid, match="not an item"):
        svc.start_run("ACME-T3", 1, "staging", execution=e.key)
    run = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    assert run.execution_key == e.key
    done = svc.finish_execution(e.key)
    assert done.status == "finished" and done.finished_at is not None
    with pytest.raises(Invalid):
        svc.start_run("ACME-T2", 1, "staging", execution=e.key)
    with pytest.raises(Invalid):
        svc.finish_execution(e.key)
    with pytest.raises(NotFound):
        svc.start_run("ACME-T2", 1, "staging", execution="ACME-E99")


def test_run_environment_must_match_execution(svc, three):
    e = svc.start_execution("ACME", ["ACME-T1"], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    with pytest.raises(Invalid, match="local") as err:
        svc.start_run("ACME-T1", 1, "local", execution=e.key)
    assert "staging" in str(err.value)
    assert svc.get_execution(e.key).items[0].run_ids == []
    assert svc.start_run("ACME-T1", 1, "staging", execution=e.key).execution_key == e.key


def test_item_verdict_is_latest_finished_run(svc, three):
    e = svc.start_execution("ACME", ["ACME-T1", "ACME-T2"], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    r1 = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    svc.finish_run(r1.id, "broken", "fail", ["Toast missing"])
    r2 = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    pass_steps(svc, r2.id)
    svc.finish_run(r2.id, "ok", "pass")
    got = svc.get_execution(e.key)
    assert [(i.test_key, i.verdict) for i in got.items] == [("ACME-T1", "pass"), ("ACME-T2", "not_run")]
    assert got.items[0].run_ids == [str(r1.id), str(r2.id)]
    assert (got.items[0].first_verdict, got.items[0].final_verdict, got.items[0].version_changed) == (
        "pass", "pass", None)


def test_running_run_does_not_override_finished_verdict(svc, three):
    e = svc.start_execution("ACME", ["ACME-T1"], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    r1 = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    svc.finish_run(r1.id, "broken", "fail", ["Toast missing"])
    svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    assert svc.get_execution(e.key).items[0].verdict == "fail"


def test_plain_official_run_creates_one_item_execution(svc, three):
    run = svc.start_run("ACME-T1", 1, "local")
    assert run.execution_key == "ACME-E1"
    e = svc.get_execution("ACME-E1")
    assert (e.title, e.status, e.environment) == ("Run of ACME-T1", "open", "local")
    assert [(i.test_key, i.version, i.run_ids) for i in e.items] == [("ACME-T1", 1, [str(run.id)])]
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "pass")
    e = svc.get_execution("ACME-E1")
    assert (e.status, e.items[0].verdict) == ("finished", "pass")
    assert svc.get_run(run.id).execution_key == "ACME-E1"


def test_finishing_run_in_started_execution_leaves_it_open(svc, three):
    e = svc.start_execution("ACME", ["ACME-T1"], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    run = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "pass")
    assert svc.get_execution(e.key).status == "open"


def test_finish_run_closes_only_standalone_execution(svc, three):
    plain = svc.start_run("ACME-T2", 1, "staging")
    assert svc.get_execution(plain.execution_key).standalone is True
    e = svc.start_execution("ACME", ["ACME-T1"], "staging", title="Run of ACME-T1")["execution"]
    assert e.standalone is False
    svc.approve_gate(e.key, "execution")
    run = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "ok", "pass")
    assert svc.get_execution(e.key).status == "open"
    pass_steps(svc, plain.id)
    svc.finish_run(plain.id, "ok", "pass")
    assert svc.get_execution(plain.execution_key).status == "finished"


def test_start_run_refuses_standalone_execution(svc, three):
    plain = svc.start_run("ACME-T1", 1, "staging")
    with pytest.raises(Invalid, match=f"{plain.execution_key} belongs to a single run; start an execution with "
                                      "assay execution start"):
        svc.start_run("ACME-T1", 1, "staging", execution=plain.execution_key)
    assert svc.get_execution(plain.execution_key).items[0].run_ids == [str(plain.id)]


def test_trial_run_has_no_execution(svc, acme):
    draft = svc.draft_test("ACME", "Draft", "", [Step("a", "b")])
    run = svc.start_run(draft.key, 1, "staging", kind="trial")
    assert run.execution_key is None
    assert svc.list_executions("ACME") == []
    e = svc.start_execution("ACME", [mk(svc).key], "staging")["execution"]
    with pytest.raises(Invalid):
        svc.start_run(draft.key, 1, "staging", kind="trial", execution=e.key)


def test_list_executions_filters(svc, three):
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, ["ACME-T1"])
    a = svc.start_execution("ACME", [p.key], "staging")["execution"]
    b = svc.start_execution("ACME", ["ACME-T2"], "staging")["execution"]
    svc.finish_execution(b.key)
    assert {x.key for x in svc.list_executions("ACME")} == {a.key, b.key}
    assert [x.key for x in svc.list_executions("ACME", plan=p.key)] == [a.key]
    assert [x.key for x in svc.list_executions("ACME", status="finished")] == [b.key]
    with pytest.raises(Invalid):
        svc.list_executions("ACME", status="weird")


def test_test_executions_history_newest_first(svc, three):
    e1 = svc.start_execution("ACME", ["ACME-T1"], "staging")["execution"]
    svc.approve_gate(e1.key, "execution")
    r = svc.start_run("ACME-T1", 1, "staging", execution=e1.key)
    svc.finish_run(r.id, "broken", "fail", ["Toast missing"])
    svc.revise_test("ACME-T1", 1, title="Changed")
    svc.approve_test("ACME-T1", 2)
    e2 = svc.start_execution("ACME", ["ACME-T1", "ACME-T2"], "staging")["execution"]
    hist = svc.test_executions("ACME-T1")
    assert [(h["execution"], h["parent"], h["version"], h["verdict"], h["run_ids"]) for h in hist] == [
        (e2.key, None, 2, "not_run", []), (e1.key, None, 1, "fail", [str(r.id)])]
    assert hist[0]["created_at"] >= hist[1]["created_at"]
    assert svc.test_executions("ACME-T3") == []
    with pytest.raises(NotFound):
        svc.test_executions("ACME-T99")


def test_migration_wraps_existing_official_runs(pg_uri, request):
    import uuid

    import psycopg
    from psycopg.conninfo import make_conninfo

    from assay.service import Service
    from assay.storage import migrate
    from assay.storage.db import Database

    name = f"assay_migration_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"create database {name}")

    def drop():
        with psycopg.connect(pg_uri, autocommit=True) as admin:
            admin.execute(f"drop database if exists {name} with (force)")

    request.addfinalizer(drop)
    db = Database(make_conninfo(pg_uri, dbname=name))
    assert migrate.apply(db, upto=3) == 3
    with db.connect() as conn:
        uid = conn.execute("insert into users (name, is_local) values ('tester', true) returning id").fetchone()["id"]
        versions = {}
        for pkey in ("ACME", "OTHR"):
            pid = conn.execute("insert into projects (key, name, settings) values (%s, %s, %s) returning id",
                               (pkey, pkey, psycopg.types.json.Jsonb(ENVS))).fetchone()["id"]
            tid = conn.execute("insert into tests (project_id, key, seq) values (%s, %s, 1) returning id",
                               (pid, f"{pkey}-T1")).fetchone()["id"]
            versions[pkey] = conn.execute(
                """insert into test_versions (test_id, version, title, steps, status, author_id)
                   values (%s, 1, 'One', '[{"action": "a", "expected": "b"}]', 'approved', %s) returning id""",
                (tid, uid)).fetchone()["id"]
        runs = [("ACME", "official", "pass", "2026-01-01"), ("OTHR", "official", None, "2026-01-02"),
                ("ACME", "trial", "runnable", "2026-01-03"), ("ACME", "official", "fail", "2026-01-04")]
        for pkey, kind, verdict, at in runs:
            conn.execute("""insert into runs (test_version_id, environment, method, author_id, kind, verdict, status,
                                              created_at, finished_at)
                            values (%s, 'staging', 'manual', %s, %s, %s, %s, %s, %s)""",
                         (versions[pkey], uid, kind, verdict, "finished" if verdict else "running", at,
                          at if verdict else None))
    assert migrate.apply(db, upto=4) == 4
    with db.connect() as conn:
        # Made between 0004 and 0005: a plain run's own execution (no session) and a user's execution that
        # happens to carry the same title but has a session.
        acme_id = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        for seq, session in ((3, False), (4, True)):
            eid = conn.execute("""insert into executions (project_id, key, seq, title, environment, created_by)
                                  values (%s, %s, %s, 'Run of ACME-T1', 'staging', %s) returning id""",
                               (acme_id, f"ACME-E{seq}", seq, uid)).fetchone()["id"]
            conn.execute("""insert into execution_items (execution_id, test_id, test_version_id, position)
                            select %s, test_id, id, 1 from test_versions where id = %s""", (eid, versions["ACME"]))
            if session:
                conn.execute("""insert into sessions (project_id, story_key, state, updated_by)
                                values (%s, %s, '{}', %s)""", (acme_id, f"ACME-E{seq}", uid))
    assert migrate.apply(db) >= 5
    svc = Service.for_local_user(db, "tester")
    acme = sorted(svc.list_executions("ACME"), key=lambda e: e.key)
    assert [(e.key, e.status, [i.verdict for i in e.items]) for e in acme[:2]] == [
        ("ACME-E1", "finished", ["pass"]), ("ACME-E2", "finished", ["fail"])]
    assert [(e.key, e.standalone) for e in acme] == [
        ("ACME-E1", True), ("ACME-E2", True), ("ACME-E3", True), ("ACME-E4", False)]
    assert [(e.key, e.standalone) for e in svc.list_executions("OTHR")] == [("OTHR-E1", True)]
    trial = [r for r in svc.list_runs(project="ACME", kind="trial")]
    assert len(trial) == 1 and trial[0].execution_key is None
    nxt = svc.start_execution("ACME", ["ACME-T1"], "staging")["execution"]
    assert nxt.key == "ACME-E5"


def test_cli_execution_flow(run_cli, svc, tmp_path):
    import json

    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Owner shares", "steps": [{"action": "Share", "expected": "Shared"}],
                             "story_ref": "ACME-1"}))
    key = run_cli("test", "draft", "--file", f)["test"]["key"]
    run_cli("test", "approve", key, "--version", 1)
    out = run_cli("execution", "start", key, "--env", "staging", "--title", "Smoke")
    exec_key = out["execution"]["key"]
    assert (exec_key, out["skipped"]) == ("ACME-E1", [])
    run_cli("run", "start", key, "--version", 1, "--env", "staging", "--execution", exec_key, ok=False)
    run_cli("gate", "approve", exec_key, "execution")
    run = run_cli("run", "start", key, "--version", 1, "--env", "staging", "--execution", exec_key)["run"]
    assert run["execution_key"] == exec_key
    actual = tmp_path / "actual.md"
    actual.write_text("Shared")
    attach_proof(svc, run["id"], 1)
    run_cli("run", "step", run["id"], 1, "--status", "passed", "--actual", "the notebook was shared")
    run_cli("run", "finish", run["id"], "--verdict", "pass", "--actual-file", actual)
    shown = run_cli("execution", "show", exec_key)["execution"]
    assert [(i["test_key"], i["verdict"]) for i in shown["items"]] == [(key, "pass")]
    assert [e["key"] for e in run_cli("execution", "list", "--status", "open")["executions"]] == [exec_key]
    assert run_cli("execution", "finish", exec_key)["execution"]["status"] == "finished"
    hist = run_cli("test", "executions", key)["executions"]
    assert [(h["execution"], h["verdict"]) for h in hist] == [(exec_key, "pass")]


def test_reset_forgets_area_tests_with_their_execution_items(svc, acme):
    story = mk(svc)
    area = svc.propose_area("ACME", "Checkout")
    t = svc.draft_test("ACME", "Area test", "", [Step("Choose", "Shown", "observed")], area_ref=area.key)
    svc.approve_test(t.key, 1, accept_observed=True)
    s = svc.create_set("ACME", "Mixed")
    svc.add_to_set(s.key, [story.key, t.key])
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, [t.key, story.key])
    _run = svc.start_run(t.key, 1, "staging")
    pass_steps(svc, _run.id)
    svc.finish_run(_run.id, "ok", "pass")
    mixed = svc.start_execution("ACME", [s.key], "staging")["execution"]
    svc.reset_project_exploration("ACME", confirm=True)
    assert [i.test_key for i in svc.get_execution(mixed.key).items] == [story.key]
    assert [e.key for e in svc.list_executions("ACME")] == [mixed.key]
    assert svc.get_set(s.key).test_keys == [story.key]
    assert svc.get_plan(p.key).entries == [{"kind": "test", "key": story.key}]


# ---- sub-executions (reruns) and plan history ----

def record(svc, execution, test_key, verdict, version=1, environment="staging"):
    """Run test_key inside execution and finish it with verdict."""
    run = svc.start_run(test_key, version, environment, execution=execution)
    pass_steps(svc, run.id)
    svc.finish_run(run.id, "seen", verdict, [] if verdict == "pass" else ["Not as expected"])
    return run


def started(svc, keys, **kw):
    e = svc.start_execution("ACME", keys, "staging", **kw)["execution"]
    svc.approve_gate(e.key, "execution")
    return e


def test_rerun_defaults_to_failed_and_blocked(svc, three):
    e1 = started(svc, ["ACME-T1", "ACME-T2", "ACME-T3"])
    record(svc, e1.key, "ACME-T2", "fail")
    record(svc, e1.key, "ACME-T1", "blocked")
    out = svc.rerun_execution(e1.key)
    e2 = out["execution"]
    assert out["skipped"] == []
    assert (e2.key, e2.parent_key, e2.title, e2.environment, e2.status, e2.standalone) == (
        "ACME-E2", e1.key, "Rerun of ACME-E1", "staging", "open", False)
    assert [(i.test_key, i.version, i.position, i.verdict) for i in e2.items] == [
        ("ACME-T1", 1, 1, "not_run"), ("ACME-T2", 1, 2, "not_run")]
    assert svc.get_session(e2.key).state["flow"] == "execution"
    svc.approve_gate(e2.key, "execution")
    record(svc, e2.key, "ACME-T1", "pass")
    record(svc, e2.key, "ACME-T2", "pass")
    e3 = svc.rerun_execution(e1.key, not_run=True, environment="preview", title="E1 rerun on preview")["execution"]
    assert ([i.test_key for i in e3.items], e3.environment, e3.title) == (
        ["ACME-T3"], "preview", "E1 rerun on preview")
    e4 = svc.rerun_execution(e1.key, tests=["ACME-T3", "ACME-T1"])["execution"]
    assert [i.test_key for i in e4.items] == ["ACME-T1", "ACME-T3"]
    with pytest.raises(NotFound):
        svc.rerun_execution(e1.key, environment="nowhere")
    with pytest.raises(NotFound):
        svc.rerun_execution("ACME-E99")


def test_rerun_from_sub_attaches_to_top_level(svc, three):
    e1 = started(svc, ["ACME-T1", "ACME-T2"])
    record(svc, e1.key, "ACME-T1", "fail")
    e2 = svc.rerun_execution(e1.key)["execution"]
    svc.approve_gate(e2.key, "execution")
    record(svc, e2.key, "ACME-T1", "fail")
    e3 = svc.rerun_execution(e2.key)["execution"]
    assert (e3.parent_key, e3.title, [i.test_key for i in e3.items]) == (e1.key, "Rerun of ACME-E1", ["ACME-T1"])
    assert svc.get_execution(e1.key).sub_keys == [e2.key, e3.key]
    assert svc.get_execution(e2.key).sub_keys == []


def test_first_and_final_verdicts_on_parent(svc, three):
    e1 = started(svc, ["ACME-T1", "ACME-T2", "ACME-T3"])
    record(svc, e1.key, "ACME-T1", "fail")
    record(svc, e1.key, "ACME-T2", "blocked")
    record(svc, e1.key, "ACME-T3", "pass")
    e2 = svc.rerun_execution(e1.key)["execution"]
    svc.approve_gate(e2.key, "execution")
    record(svc, e2.key, "ACME-T1", "pass")
    record(svc, e2.key, "ACME-T2", "fail")
    e3 = svc.rerun_execution(e1.key)["execution"]
    assert [i.test_key for i in e3.items] == ["ACME-T2"]
    svc.approve_gate(e3.key, "execution")
    record(svc, e3.key, "ACME-T2", "pass")
    got = svc.get_execution(e1.key)
    assert [(i.test_key, i.verdict, i.first_verdict, i.final_verdict) for i in got.items] == [
        ("ACME-T1", "fail", "fail", "pass"), ("ACME-T2", "blocked", "blocked", "pass"),
        ("ACME-T3", "pass", "pass", "pass")]
    assert got.sub_keys == [e2.key, e3.key]
    sub = svc.get_execution(e2.key)
    assert [(i.test_key, i.verdict, i.first_verdict, i.final_verdict) for i in sub.items] == [
        ("ACME-T1", "pass", None, None), ("ACME-T2", "fail", None, None)]
    assert [e.items[0].final_verdict for e in svc.list_executions("ACME") if e.key == e1.key] == ["pass"]


def test_rerun_marks_version_changed(svc, three):
    e1 = started(svc, ["ACME-T1", "ACME-T2"])
    record(svc, e1.key, "ACME-T1", "fail")
    record(svc, e1.key, "ACME-T2", "fail")
    svc.revise_test("ACME-T1", 1, title="Fixed steps")
    svc.approve_test("ACME-T1", 2)
    svc.revise_test("ACME-T2", 1, title="Not approved yet")
    e2 = svc.rerun_execution(e1.key)["execution"]
    assert [(i.test_key, i.version, i.version_changed) for i in e2.items] == [
        ("ACME-T1", 2, {"from": 1, "to": 2}), ("ACME-T2", 1, None)]
    assert svc.get_execution(e2.key).items[0].version_changed == {"from": 1, "to": 2}
    assert svc.get_execution(e1.key).items[0].version == 1
    svc.approve_gate(e2.key, "execution")
    with pytest.raises(Invalid, match="v2"):
        svc.start_run("ACME-T1", 1, "staging", execution=e2.key)
    record(svc, e2.key, "ACME-T1", "pass", version=2)
    assert svc.get_execution(e1.key).items[0].final_verdict == "pass"


def test_rerun_refuses_test_not_in_round(svc, three):
    e1 = started(svc, ["ACME-T1"])
    record(svc, e1.key, "ACME-T1", "fail")
    with pytest.raises(Invalid, match="ACME-T2"):
        svc.rerun_execution(e1.key, tests=["ACME-T1", "ACME-T2"])
    with pytest.raises(Invalid, match="ACME-T99"):
        svc.rerun_execution(e1.key, tests=["ACME-T99"])
    assert [e.key for e in svc.list_executions("ACME")] == [e1.key]


def test_rerun_with_nothing_failed_creates_nothing(svc, three):
    e1 = started(svc, ["ACME-T1", "ACME-T2"])
    record(svc, e1.key, "ACME-T1", "pass")
    with pytest.raises(Invalid, match=f"nothing to rerun in {e1.key}"):
        svc.rerun_execution(e1.key)
    record(svc, e1.key, "ACME-T2", "pass")
    with pytest.raises(Invalid, match=f"nothing to rerun in {e1.key}"):
        svc.rerun_execution(e1.key, not_run=True)
    assert [e.key for e in svc.list_executions("ACME")] == [e1.key]
    with pytest.raises(NotFound):
        svc.get_session("ACME-E2")


def test_rerun_needs_its_own_gate(svc, three):
    e1 = started(svc, ["ACME-T1"])
    record(svc, e1.key, "ACME-T1", "fail")
    e2 = svc.rerun_execution(e1.key, environment="preview")["execution"]
    with pytest.raises(NotApproved, match=f"assay gate approve {e2.key} execution"):
        svc.start_run("ACME-T1", 1, "preview", execution=e2.key)
    svc.approve_gate(e2.key, "execution")
    with pytest.raises(Invalid, match="preview"):
        svc.start_run("ACME-T1", 1, "staging", execution=e2.key)
    assert svc.start_run("ACME-T1", 1, "preview", execution=e2.key).execution_key == e2.key


def test_plan_standing_uses_final_verdict_of_latest_round(svc, three):
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, ["ACME-T1", "ACME-T2"])
    assert svc.plan_standing(p.key) == [{"test_key": "ACME-T1", "verdict": "not_run", "execution": None},
                                        {"test_key": "ACME-T2", "verdict": "not_run", "execution": None}]
    e1 = started(svc, [p.key])
    record(svc, e1.key, "ACME-T1", "fail")
    record(svc, e1.key, "ACME-T2", "pass")
    e2 = svc.rerun_execution(e1.key)["execution"]
    svc.approve_gate(e2.key, "execution")
    record(svc, e2.key, "ACME-T1", "pass")
    svc.remove_from_plan(p.key, ["ACME-T1"])
    e3 = started(svc, [p.key])  # round 2: T2 only
    record(svc, e3.key, "ACME-T2", "fail")
    started(svc, ["ACME-T1"])  # not a round of the plan
    svc.add_to_plan(p.key, ["ACME-T1", "ACME-T3"])
    assert svc.plan_standing(p.key) == [
        {"test_key": "ACME-T2", "verdict": "fail", "execution": e3.key},
        {"test_key": "ACME-T1", "verdict": "pass", "execution": e1.key},
        {"test_key": "ACME-T3", "verdict": "not_run", "execution": None}]
    with pytest.raises(NotFound):
        svc.plan_standing("ACME-P99")


def test_unrun_rerun_keeps_final_verdict(svc, three):
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, ["ACME-T1", "ACME-T2"])
    e1 = started(svc, [p.key])
    record(svc, e1.key, "ACME-T1", "fail")
    record(svc, e1.key, "ACME-T2", "pass")
    e2 = svc.rerun_execution(e1.key)["execution"]  # created, never run
    assert [(i.test_key, i.final_verdict) for i in svc.get_execution(e1.key).items] == [
        ("ACME-T1", "fail"), ("ACME-T2", "pass")]
    assert svc.plan_standing(p.key)[0] == {"test_key": "ACME-T1", "verdict": "fail", "execution": e1.key}
    with pytest.raises(Invalid, match=f"nothing to rerun in {e1.key}"):
        svc.rerun_execution(e2.key, not_run=True)
    e3 = svc.rerun_execution(e1.key)["execution"]
    assert [i.test_key for i in e3.items] == ["ACME-T1"]
    svc.approve_gate(e3.key, "execution")
    record(svc, e3.key, "ACME-T1", "pass")
    assert svc.get_execution(e1.key).items[0].final_verdict == "pass"
    with pytest.raises(Invalid, match=f"nothing to rerun in {e1.key}"):
        svc.rerun_execution(e3.key)


def test_plan_standing_counts_only_items_from_the_plan(svc, three):
    p1 = svc.create_plan("ACME", "First")
    svc.add_to_plan(p1.key, ["ACME-T1"])
    p2 = svc.create_plan("ACME", "Second")
    svc.add_to_plan(p2.key, ["ACME-T1", "ACME-T2"])
    e1 = started(svc, [p2.key])
    record(svc, e1.key, "ACME-T1", "fail")
    e2 = started(svc, [p1.key, p2.key])  # T1 comes from P1 here
    record(svc, e2.key, "ACME-T1", "pass")
    record(svc, e2.key, "ACME-T2", "blocked")
    assert svc.plan_standing(p2.key) == [{"test_key": "ACME-T1", "verdict": "fail", "execution": e1.key},
                                         {"test_key": "ACME-T2", "verdict": "blocked", "execution": e2.key}]
    assert svc.plan_standing(p1.key) == [{"test_key": "ACME-T1", "verdict": "pass", "execution": e2.key}]


def test_plan_history_rounds_newest_first(svc, three):
    p = svc.create_plan("ACME", "Release")
    svc.add_to_plan(p.key, ["ACME-T1", "ACME-T2"])
    assert svc.plan_history(p.key) == []
    e1 = started(svc, ["ACME-T3", p.key])
    record(svc, e1.key, "ACME-T1", "fail")
    record(svc, e1.key, "ACME-T2", "pass")
    e2 = svc.rerun_execution(e1.key)["execution"]
    svc.approve_gate(e2.key, "execution")
    record(svc, e2.key, "ACME-T1", "pass")
    started(svc, ["ACME-T1"])  # not a round of the plan
    e4 = started(svc, [p.key])
    hist = svc.plan_history(p.key)
    assert [(h["execution"], h["items"]) for h in hist] == [
        (e4.key, [{"test_key": "ACME-T1", "first_verdict": "not_run", "final_verdict": "not_run"},
                  {"test_key": "ACME-T2", "first_verdict": "not_run", "final_verdict": "not_run"}]),
        (e1.key, [{"test_key": "ACME-T1", "first_verdict": "fail", "final_verdict": "pass"},
                  {"test_key": "ACME-T2", "first_verdict": "pass", "final_verdict": "pass"}])]
    assert hist[0]["created_at"] >= hist[1]["created_at"]


def test_cli_rerun_and_plan_history(run_cli, tmp_path):
    import json

    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("project", "set", "ACME", "environments.staging", "https://staging.app.local", "--base-version", 1)
    keys = []
    for title in ("One", "Two"):
        f = tmp_path / f"{title}.json"
        f.write_text(json.dumps({"title": title, "steps": [{"action": "Share", "expected": "Shared"}],
                                 "story_ref": "ACME-1"}))
        keys.append(run_cli("test", "draft", "--file", f)["test"]["key"])
        run_cli("test", "approve", keys[-1], "--version", 1)
    plan = run_cli("plan", "create", "--name", "Release")["plan"]["key"]
    run_cli("plan", "add", plan, *keys)
    e1 = run_cli("execution", "start", plan, "--env", "staging")["execution"]["key"]
    run_cli("gate", "approve", e1, "execution")
    actual = tmp_path / "actual.md"
    actual.write_text("Not shared")
    run = run_cli("run", "start", keys[0], "--version", 1, "--env", "staging", "--execution", e1)["run"]
    run_cli("run", "finish", run["id"], "--verdict", "fail", "--actual-file", actual, "--observation", "No toast")
    assert [i["test_key"] for i in run_cli("execution", "rerun", e1, "--not-run")["execution"]["items"]] == [keys[1]]
    out = run_cli("execution", "rerun", e1, "--title", "Build 412")
    assert (out["execution"]["parent_key"], out["execution"]["title"], out["skipped"]) == (e1, "Build 412", [])
    assert [i["test_key"] for i in out["execution"]["items"]] == [keys[0]]
    tests = run_cli("execution", "rerun", e1, "--tests", keys[1], keys[0], "--env", "staging")["execution"]
    assert [i["test_key"] for i in tests["items"]] == keys
    run_cli("execution", "rerun", e1, "--tests", "ACME-T99", ok=False)
    shown = run_cli("plan", "show", plan)
    assert shown["standing"] == [{"test_key": keys[0], "verdict": "fail", "execution": e1},
                                 {"test_key": keys[1], "verdict": "not_run", "execution": e1}]
    hist = run_cli("plan", "history", plan)["history"]
    assert [(h["execution"], [(i["test_key"], i["first_verdict"]) for i in h["items"]]) for h in hist] == [
        (e1, [(keys[0], "fail"), (keys[1], "not_run")])]


def test_data_issue_not_a_failure_in_execution_and_coverage(svc, acme):
    t = mk(svc)
    run = svc.start_run(t.key, 1, "staging")
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "data_issue", "", "no suitable account")
    svc.finish_run(run.id, "x", "data_issue")
    item = svc.get_execution(run.execution_key).items[0]
    assert item.verdict == "data_issue"
    from assay.ui import queries
    assert queries.search_tests(svc, "ACME")["items"][0]["last"] is None  # coverage counts it as not run
    voided = svc.start_run(t.key, 1, "staging")
    pass_steps(svc, voided.id)
    svc.finish_run(voided.id, "x", "pass")
    assert queries.search_tests(svc, "ACME")["items"][0]["last"]["verdict"] == "pass"
    svc.void_run(voided.id, "wrong data")
    assert queries.search_tests(svc, "ACME")["items"][0]["last"] is None


def test_rerun_default_includes_data_issue_items(svc, three):
    e1 = started(svc, ["ACME-T1", "ACME-T2", "ACME-T3"])
    record(svc, e1.key, "ACME-T3", "pass")
    run = svc.start_run("ACME-T1", 1, "staging", execution=e1.key)
    start_video(svc, run.id)
    svc.record_step(run.id, 1, "data_issue", "", "no suitable account")
    svc.finish_run(run.id, "x", "data_issue")
    e2 = svc.rerun_execution(e1.key)["execution"]
    assert [i.test_key for i in e2.items] == ["ACME-T1"]
