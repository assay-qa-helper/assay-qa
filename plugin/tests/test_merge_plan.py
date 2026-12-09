"""Bundle import, step 2: the plan. Rows are matched by UUID inside the mapped target project only; a UUID that lives
in another project of the target database gets a fresh one, rewritten through every reference in staging."""
from __future__ import annotations

import hashlib
import json
import uuid

import pytest

from assay.bundle import staging
from assay.bundle.backup import backup
from assay.bundle.merge_plan import Plan, PlanRow, build_plan, resolve_mapping
from assay.bundle.restore import restore
from assay.errors import Invalid
from assay.storage import registry


@pytest.fixture
def svc_b(db_b):
    """A Service on server B: the source database the bundles come from."""
    from assay.service import Service

    return Service.for_local_user(db_b, "tester")


@pytest.fixture(autouse=True)
def _no_leftover_schemas(db):
    yield
    with db.connect() as conn:
        for r in conn.execute(r"select nspname from pg_namespace where nspname like 'assay\_import\_%'").fetchall():
            conn.execute(f'drop schema "{r["nspname"]}" cascade')
        conn.commit()


def _pid(db, key):
    with db.connect() as conn:
        return conn.execute("select id from projects where key = %s", (key,)).fetchone()["id"]


def _populate(svc, db, key):
    """A project `key` with a row in every table, plus a refs row whose ends are real rows of the project."""
    from tests.test_registry import _populate as fill
    from tests.test_registry import _row

    svc.create_project(key, key.title(), {})
    pid = _pid(db, key)
    with db.connect() as conn:
        shared = f"shared {key}".encode()
        fill(conn, pid, svc.actor.id, hashlib.sha256(shared).hexdigest(), shared)
        item = conn.execute("select id from knowledge_items where project_id = %s", (pid,)).fetchone()["id"]
        test = conn.execute("select id from tests where project_id = %s", (pid,)).fetchone()["id"]
        _row(conn, "refs", project_id=pid, rel="verifies", created_by=svc.actor.id, from_kind="test", from_id=test,
             to_kind="knowledge", to_id=item)
        conn.commit()
    return pid


def make_bundle(svc_src, tmp_path, key="ACME", name="bundle.assay"):
    """A bundle of one fully populated project `key`, from the source service's database."""
    _populate(svc_src, svc_src.db, key)
    out = tmp_path / name
    backup(svc_src, out, [key], False)
    return out


def _plan(db, file, mapping):
    """Stage `file` in `db` and plan it; returns (plan, the staged rows by table) and leaves nothing behind."""
    with db.connect() as conn:
        st = staging.stage(conn, file)
        before = _public_digest(conn)
        plan = build_plan(conn, st, mapping)
        assert _public_digest(conn) == before, "build_plan wrote to public"
        staged = {t: conn.execute(f'select * from "{st.schema}"."{t}"').fetchall()
                  for t in registry.restore_order() if t not in ("evidence_blobs", "evidence_blob_chunks")}
        conn.rollback()
    return plan, staged


def _public_digest(conn) -> dict:
    return {r["tablename"]: conn.execute(
        f'select md5(coalesce(string_agg(t::text, \'|\' order by t::text), \'\')) d from public."{r["tablename"]}" t'
    ).fetchone()["d"] for r in conn.execute("select tablename from pg_tables where schemaname = 'public'").fetchall()}


def _ids(db, pid) -> set[str]:
    """Every uuid identity of the project's rows in `db` (uuid `id`, or test_area_events.uid)."""
    out: set[str] = set()
    with db.connect() as conn:
        for name, t in registry.TABLES.items():
            if t.scope != "project" or t.key != ("id",):
                continue
            col = "uid" if name == "test_area_events" else "id"
            sql = f"select {col}::text as i from {name} where id in ({t.project_sql})"
            out |= {r["i"] for r in conn.execute(sql, {"pids": [pid]})}
    return out


def _actions(plan: Plan, table: str | None = None) -> set[str]:
    return {r.action for r in plan.rows if table is None or r.table == table}


def test_plan_create_into_new_project(db, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    plan, _ = _plan(db, file, {"ACME": "new"})
    proj = [r for r in plan.rows if r.table == "projects"]
    assert len(proj) == 1 and proj[0].action == "create" and proj[0].detail["key"] == "ACME"
    assert _actions(plan) == {"create"}
    assert plan.id_remap == {}  # nothing in this database shares a UUID with the bundle
    # one plan row per bundled row (blobs and users aside)
    with svc_b.db.connect() as conn:
        for t, n in plan_counts(plan).items():
            assert n == conn.execute(f"select count(*) n from {t}").fetchone()["n"], t
    json.dumps(plan.to_dict())  # serialisable for the preview artifact


def plan_counts(plan: Plan) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in plan.rows:
        out[r.table] = out.get(r.table, 0) + 1
    return out


def test_new_project_takes_next_free_key(db, svc, svc_b, tmp_path):
    svc.create_project("ACME", "Already here", {})
    file = make_bundle(svc_b, tmp_path)
    plan, _ = _plan(db, file, {"ACME": "new"})
    proj = [r for r in plan.rows if r.table == "projects"][0]
    assert proj.detail["key"] == "ACME2"


def test_plan_already_present_on_reimport_scoped_to_target(db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    restore(svc, file)
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    proj = [r for r in plan.rows if r.table == "projects"][0]
    assert proj.action == "map" and proj.target_id == str(_pid(db, "ACME"))
    assert _actions(plan) - {"map"} == {"already_present"}
    assert plan.id_remap == {}

    # the same bundle mapped onto another project of this database: its UUIDs belong to ACME here, so every row is
    # new for OTHER and gets a fresh UUID; ACME is untouched
    svc.create_project("OTHER", "Other", {})
    plan, staged = _plan(db, file, {"ACME": "OTHER"})
    assert _actions(plan) - {"map"} == {"create"}
    acme_ids = _ids(db, _pid(db, "ACME"))
    assert acme_ids <= set(plan.id_remap)
    assert not acme_ids & {str(r["id"]) for r in staged["tests"]}


def test_same_db_merge_gets_fresh_uuids(db, svc, tmp_path):
    old = _populate(svc, db, "OLD")
    svc.create_project("TARGET", "Target", {})
    target = _pid(db, "TARGET")
    out = tmp_path / "old.assay"
    backup(svc, out, ["OLD"], False)
    plan, staged = _plan(db, out, {"OLD": "TARGET"})

    assert [r.action for r in plan.rows if r.table == "projects"] == ["map"]
    assert _actions(plan) - {"map"} == {"create"}
    old_ids = _ids(db, old)
    assert old_ids <= set(plan.id_remap)
    assert plan.id_remap[str(old)] == str(target)
    fresh = {plan.id_remap[i] for i in old_ids}
    assert not fresh & old_ids
    # rows report the bundle's id and the id they will have
    t = [r for r in plan.rows if r.table == "tests"][0]
    assert t.id in old_ids and t.target_id == plan.id_remap[t.id]

    # no staged value anywhere still names an OLD row: FKs, self-references, refs ends, approvals, pair marks
    for table, rows in staged.items():
        if table == "users":
            continue
        for row in rows:
            for col, v in row.items():
                if isinstance(v, uuid.UUID):
                    assert str(v) not in old_ids, f"{table}.{col} still holds an OLD id"
    for pm in staged["pair_marks"]:
        assert pm["a_id"] < pm["b_id"]
    ref = [r for r in staged["refs"] if r["rel"] == "verifies"][0]
    assert str(ref["from_id"]) in fresh and str(ref["to_id"]) in fresh
    assert {r["project_id"] for r in staged["tests"]} == {target}
    sup = [r for r in staged["runs"] if r["replaced_by"]][0]
    assert str(sup["replaced_by"]) in {str(r["id"]) for r in staged["runs"]}


def _reimported(db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    restore(svc, file)
    return file


def test_mutable_difference_is_conflict_with_stable_id(db, svc, svc_b, tmp_path):
    file = _reimported(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        sid = conn.execute("update sessions set state = '{\"changed\": true}' returning id").fetchone()["id"]
        conn.commit()
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    conflicts = [r for r in plan.rows if r.action == "conflict"]
    assert [(r.table, r.id) for r in conflicts] == [("sessions", str(sid))]
    c = conflicts[0]
    assert c.conflict_id == "C-" + hashlib.sha256(f"sessions:{sid}".encode()).hexdigest()[:8]
    assert c.target_id == str(sid) and "state" in c.detail["columns"]
    again, _ = _plan(db, file, {"ACME": "ACME"})
    assert [r.conflict_id for r in again.rows if r.action == "conflict"] == [c.conflict_id]


def test_append_only_lifecycle_difference_is_conflict(db, svc, svc_b, tmp_path):
    file = _reimported(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        rid = conn.execute("update runs set observations = '[\"seen\"]' where replaced_by is null "
                           "returning id").fetchone()["id"]
        conn.commit()
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    conflicts = [r for r in plan.rows if r.action == "conflict"]
    assert [(r.table, r.id) for r in conflicts] == [("runs", str(rid))]
    assert conflicts[0].detail["columns"] == ["observations"]


def test_append_only_difference_refuses(db, svc, svc_b, tmp_path):
    file = _reimported(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        rid = conn.execute("update area_revisions set version = version + 100 returning id").fetchone()["id"]
        conn.commit()
    with pytest.raises(Invalid) as e:
        _plan(db, file, {"ACME": "ACME"})
    assert "area_revisions" in str(e.value) and str(rid) in str(e.value)


def test_run_step_action_is_content(db, svc, svc_b, tmp_path):
    file = _reimported(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        conn.execute("update run_steps set action = 'something else'")
        conn.commit()
    with pytest.raises(Invalid, match="run_steps"):
        _plan(db, file, {"ACME": "ACME"})


def test_bookkeeping_difference_is_not_conflict(db, svc, svc_b, tmp_path):
    file = _reimported(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        conn.execute("update sessions set updated_at = now() + interval '1 day', version = version + 7")
        conn.execute("update knowledge_revisions set body = coalesce(body, '')")  # tsv recomputed, same text
        conn.commit()
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    assert _actions(plan) - {"map"} == {"already_present"}


def test_unmapped_project_refused(db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    with pytest.raises(Invalid, match="ACME"):
        _plan(db, file, {})
    with pytest.raises(Invalid, match="NOPE"):
        _plan(db, file, {"ACME": "NOPE"})  # not a project here, and not 'new'
    with pytest.raises(Invalid, match="ZZZ"):
        _plan(db, file, {"ACME": "new", "ZZZ": "new"})  # not in the bundle


def test_into_project_needs_a_one_project_bundle(db, svc, svc_b, tmp_path):
    _populate(svc_b, svc_b.db, "ONE")
    _populate(svc_b, svc_b.db, "TWO")
    out = tmp_path / "two.assay"
    backup(svc_b, out, ["ONE", "TWO"], False)
    with db.connect() as conn:
        st = staging.stage(conn, out)
        with pytest.raises(Invalid, match="one project"):
            resolve_mapping(st, into_project="ACME")
        assert resolve_mapping(st, maps={"ONE": "new", "TWO": "new"}) == {"ONE": "new", "TWO": "new"}
        conn.rollback()
    file = tmp_path / "one.assay"
    backup(svc_b, file, ["ONE"], False)
    with db.connect() as conn:
        st = staging.stage(conn, file)
        assert resolve_mapping(st, into_project="ACME") == {"ONE": "ACME"}
        conn.rollback()


def test_every_uuid_reference_is_rewritten(db):
    """Guard: a uuid column with no foreign key is a row identity, a polymorphic reference the remap rewrites, or
    one of the known non-references. A new one must be classified here."""
    from assay.bundle import merge_plan

    not_refs = {("key_aliases", "import_id"), ("pair_marks", "import_id"), ("projects", "uid")}
    with db.connect() as conn:
        rows = conn.execute("""
            select c.table_name t, c.column_name c from information_schema.columns c
            join information_schema.tables x on x.table_schema = c.table_schema and x.table_name = c.table_name
            where c.table_schema = 'public' and c.data_type = 'uuid' and x.table_type = 'BASE TABLE'
            and not exists (
              select 1 from pg_constraint k join pg_attribute a on a.attrelid = k.conrelid and a.attnum = any(k.conkey)
              where k.contype = 'f' and k.conrelid = ('public.' || c.table_name)::regclass
                and a.attname = c.column_name)""").fetchall()
    for r in rows:
        t, c = r["t"], r["c"]
        if t in registry.EXCLUDED or registry.TABLES[t].scope != "project":
            continue
        known = ((t, c) in merge_plan._POLYMORPHIC or (t, c) in not_refs
                 or merge_plan._uuid_identity(t) == c or (t == "projects" and c == "id"))
        assert known, f"{t}.{c} is a uuid without a foreign key that the import remap does not classify"


def test_plan_row_shape():
    r = PlanRow(action="create", table="tests", id="x", target_id="x", summary="tests x", conflict_id=None,
                detail={})
    assert r.action == "create"
