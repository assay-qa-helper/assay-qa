import pytest

from assay.errors import Invalid, NotApproved, NotFound
from assay.models import Step

ENVS = {"environments": {"staging": "https://staging.app.local"}}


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
    svc.finish_run(r2.id, "ok", "pass")
    got = svc.get_execution(e.key)
    assert [(i.test_key, i.verdict) for i in got.items] == [("ACME-T1", "pass"), ("ACME-T2", "not_run")]
    assert got.items[0].run_ids == [str(r1.id), str(r2.id)]
    assert (got.items[0].first_verdict, got.items[0].final_verdict, got.items[0].version_changed) == (None, None, None)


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
    svc.finish_run(run.id, "ok", "pass")
    e = svc.get_execution("ACME-E1")
    assert (e.status, e.items[0].verdict) == ("finished", "pass")
    assert svc.get_run(run.id).execution_key == "ACME-E1"


def test_finishing_run_in_started_execution_leaves_it_open(svc, three):
    e = svc.start_execution("ACME", ["ACME-T1"], "staging")["execution"]
    svc.approve_gate(e.key, "execution")
    run = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    svc.finish_run(run.id, "ok", "pass")
    assert svc.get_execution(e.key).status == "open"


def test_finish_run_closes_only_standalone_execution(svc, three):
    plain = svc.start_run("ACME-T2", 1, "staging")
    assert svc.get_execution(plain.execution_key).standalone is True
    e = svc.start_execution("ACME", ["ACME-T1"], "staging", title="Run of ACME-T1")["execution"]
    assert e.standalone is False
    svc.approve_gate(e.key, "execution")
    run = svc.start_run("ACME-T1", 1, "staging", execution=e.key)
    svc.finish_run(run.id, "ok", "pass")
    assert svc.get_execution(e.key).status == "open"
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


def test_cli_execution_flow(run_cli, tmp_path):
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
    svc.finish_run(svc.start_run(t.key, 1, "staging").id, "ok", "pass")
    mixed = svc.start_execution("ACME", [s.key], "staging")["execution"]
    svc.reset_project_exploration("ACME", confirm=True)
    assert [i.test_key for i in svc.get_execution(mixed.key).items] == [story.key]
    assert [e.key for e in svc.list_executions("ACME")] == [mixed.key]
    assert svc.get_set(s.key).test_keys == [story.key]
    assert svc.get_plan(p.key).entries == [{"kind": "test", "key": story.key}]
