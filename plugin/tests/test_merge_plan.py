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
    """The actions in the plan; `renumber` rows (alias announcements, not bundle rows) are not counted."""
    return {r.action for r in plan.rows if (table is None or r.table == table) and r.action != "renumber"}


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
        if r.action != "renumber":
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

    # project uids name a project across databases (the import_id columns have a foreign key since 0035)
    not_refs = {("projects", "uid"), ("imports", "source_project_uid")}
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


# ---- Task 12: keys, areas, sources ----------------------------------------------------------------------------------


def _mk(svc, key):
    svc.create_project(key, key.title(), {})
    return _pid(svc.db, key)


def _insert(svc, table, **vals):
    from tests.test_registry import _row

    with svc.db.connect() as conn:
        r = _row(conn, table, **vals)
        conn.commit()
    return r


def _bundle(svc, tmp_path, keys):
    out = tmp_path / "b.assay"
    return out, backup(svc, out, keys, False)


def _renumbers(plan, kind):
    return {r.detail["old_key"]: r.detail["new_key"] for r in plan.rows
            if r.action == "renumber" and r.detail["kind"] == kind}


def test_keys_take_target_prefix_and_next_seq(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    for seq in (3, 7):
        _insert(svc_b, "tests", project_id=src, key=f"SHOP-T{seq}", seq=seq, origin="story")
    tgt = _mk(svc, "WEBSHOP")
    _insert(svc, "tests", project_id=tgt, key="WEBSHOP-T57", seq=57, origin="story")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, staged = _plan(db, file, {"SHOP": "WEBSHOP"})
    assert _renumbers(plan, "test") == {"SHOP-T3": "WEBSHOP-T58", "SHOP-T7": "WEBSHOP-T59"}
    assert {r["key"]: r["seq"] for r in staged["tests"]} == {"WEBSHOP-T58": 58, "WEBSHOP-T59": 59}
    ren = [r for r in plan.rows if r.action == "renumber"][0]
    assert ren.table == "key_aliases" and ren.target_id == ren.detail["new_key"]
    created = [r for r in plan.rows if r.table == "tests"]
    assert {r.action for r in created} == {"create"} and {r.detail["seq"] for r in created} == {58, 59}


def test_new_project_key_taken_gets_next(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    _insert(svc_b, "tests", project_id=src, key="SHOP-T1", seq=1, origin="story")
    _mk(svc, "SHOP")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, staged = _plan(db, file, {"SHOP": "new"})
    maps = [r for r in plan.rows if r.table == "projects" and r.action == "map"]
    assert len(maps) == 1 and maps[0].detail == {"old_key": "SHOP", "new_key": "SHOP2", "kind": "project"}
    assert [r.detail["key"] for r in plan.rows if r.table == "projects" and r.action == "create"] == ["SHOP2"]
    assert _renumbers(plan, "test") == {"SHOP-T1": "SHOP2-T1"}
    assert [r["key"] for r in staged["tests"]] == ["SHOP2-T1"]


def _area(svc, pid, key, seq, name, policy="look"):
    a = _insert(svc, "areas", project_id=pid, key=key, seq=seq)
    _insert(svc, "area_revisions", area_id=a["id"], version=1, name=name, status="confirmed", action_policy=policy,
            author_id=svc.actor.id)
    return a


def test_area_folded_by_name_history_omitted(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    a = _area(svc_b, src, "SHOP-A1", 1, "Check  Out")
    for kind in ("area_action_policy", "area_review"):
        _insert(svc_b, "approvals", subject_kind=kind, subject_id=a["id"], approver_id=svc_b.actor.id)
    t = _insert(svc_b, "tests", project_id=src, key="SHOP-T1", seq=1, origin="story")
    _insert(svc_b, "test_areas", test_id=t["id"], area_id=a["id"], added_by=svc_b.actor.id)
    item = _insert(svc_b, "knowledge_items", project_id=src, type="check", area_id=a["id"])
    tgt = _mk(svc, "WEBSHOP")
    ta = _area(svc, tgt, "WEBSHOP-A4", 4, "check out")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, staged = _plan(db, file, {"SHOP": "WEBSHOP"})

    area = [r for r in plan.rows if r.table == "areas"]
    assert len(area) == 1 and area[0].action == "map" and area[0].target_id == str(ta["id"])
    assert plan.id_remap[str(a["id"])] == str(ta["id"])
    revs = [r for r in plan.rows if r.table == "area_revisions"]
    assert [(r.action, r.detail) for r in revs] == [("omitted", {"reason": "area_folded", "policy_differs": False})]
    appr = [r for r in plan.rows if r.table == "approvals"]
    assert len(appr) == 2 and {r.action for r in appr} == {"omitted"}
    assert all(r.detail["reason"] == "area_folded" for r in appr)
    # pointing rows follow
    ta_rows = [r for r in plan.rows if r.table == "test_areas"]
    assert len(ta_rows) == 1 and ta_rows[0].action == "create" and ta_rows[0].target_id.endswith(str(ta["id"]))
    assert {str(r["area_id"]) for r in staged["test_areas"]} == {str(ta["id"])}
    assert {str(r["area_id"]) for r in staged["knowledge_items"]} == {str(ta["id"])}
    assert [r.action for r in plan.rows if r.table == "knowledge_items"] == ["create"]
    assert str(item["id"]) in {r.id for r in plan.rows}
    # a folded area is not renumbered
    assert _renumbers(plan, "area") == {}
    assert [r["key"] for r in staged["areas"]] == ["SHOP-A1"]


def test_area_policy_difference_flagged(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    _area(svc_b, src, "ACME-A1", 1, "Payments", "all")  # key match; policy differs
    _area(svc_b, src, "ACME-A2", 2, "Search", "look")  # name match; policy equal
    _area(svc_b, src, "ACME-A3", 3, "Reports")  # no match: created
    tgt = _mk(svc, "ACME")
    _area(svc, tgt, "ACME-A1", 1, "Billing", "look")
    _area(svc, tgt, "ACME-A5", 5, "SEARCH", "look")
    file, _m = _bundle(svc_b, tmp_path, ["ACME"])
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    folded = {r.detail["source_key"]: r for r in plan.rows if r.table == "areas" and r.action == "map"}
    assert set(folded) == {"ACME-A1", "ACME-A2"}
    assert folded["ACME-A1"].detail["by"] == "key" and folded["ACME-A2"].detail["by"] == "name"
    assert {k: r.detail["policy_differs"] for k, r in folded.items()} == {"ACME-A1": True, "ACME-A2": False}
    assert {r.detail["policy_differs"] for r in plan.rows if r.table == "area_revisions"
            and r.action == "omitted"} == {True, False}
    # the unmatched one is created and takes the next free seq (6)
    assert _renumbers(plan, "area") == {"ACME-A3": "ACME-A6"}


def test_source_same_origin_hash_reused(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    u = svc_b.actor.id
    s1 = _insert(svc_b, "sources", project_id=src, kind="document", author_id=u, origin="doc://a", content="hello")
    s2 = _insert(svc_b, "sources", project_id=src, kind="document", author_id=u, origin="doc://b", content="hello")
    item = _insert(svc_b, "knowledge_items", project_id=src, type="check")
    rev = _insert(svc_b, "knowledge_revisions", item_id=item["id"], status="confirmed", author_id=u)
    _insert(svc_b, "citations", revision_id=rev["id"], source_id=s1["id"], quote="q")
    tgt = _mk(svc, "ACME")
    t1 = _insert(svc, "sources", project_id=tgt, kind="document", author_id=svc.actor.id, origin="doc://a",
                 content="hello")
    _insert(svc, "sources", project_id=tgt, kind="document", author_id=svc.actor.id, origin="doc://b",
            content="different")
    file, _m = _bundle(svc_b, tmp_path, ["ACME"])
    plan, staged = _plan(db, file, {"ACME": "ACME"})
    rows = {r.id: r for r in plan.rows if r.table == "sources"}
    assert rows[str(s1["id"])].action == "already_present" and rows[str(s1["id"])].target_id == str(t1["id"])
    assert rows[str(s2["id"])].action == "create"  # same content, other origin
    assert plan.id_remap[str(s1["id"])] == str(t1["id"])
    cit = [r for r in plan.rows if r.table == "citations"]
    assert len(cit) == 1 and str(t1["id"]) in cit[0].target_id
    assert {str(r["source_id"]) for r in staged["citations"]} == {str(t1["id"])}


def test_omitted_refs_listed(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    other = _mk(svc_b, "OTHER")
    a = _insert(svc_b, "tests", project_id=src, key="ACME-T1", seq=1, origin="story")
    b = _insert(svc_b, "tests", project_id=other, key="OTHER-T1", seq=1, origin="story")
    _insert(svc_b, "refs", project_id=src, rel="relates_to", from_kind="test", from_id=a["id"], to_kind="test",
            to_id=b["id"], created_by=svc_b.actor.id)
    file, manifest = _bundle(svc_b, tmp_path, ["ACME"])
    assert manifest["omitted_refs"] == {"relates_to": 1}
    plan, _ = _plan(db, file, {"ACME": "new"})
    om = [r for r in plan.rows if r.action == "omitted" and r.detail.get("rel")]
    assert len(om) == 1 and om[0].detail == {"rel": "relates_to", "count": 1}
    assert "1" in om[0].summary and "relates_to" in om[0].summary


# ---- review fixes: json id arrays, key aliases, several rows folding onto one -----------------------------------------


def _exploration(svc, pid, area_ids):
    from psycopg.types.json import Jsonb

    return _insert(svc, "explorations", project_id=pid, status="active", started_by=svc.actor.id,
                   area_ids=Jsonb([str(a) for a in area_ids]))


def test_exploration_area_ids_follow_a_folded_area(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    a = _area(svc_b, src, "SHOP-A1", 1, "Checkout")
    _exploration(svc_b, src, [a["id"]])
    tgt = _mk(svc, "WEBSHOP")
    ta = _area(svc, tgt, "WEBSHOP-A4", 4, "checkout")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, staged = _plan(db, file, {"SHOP": "WEBSHOP"})
    assert [r["area_ids"] for r in staged["explorations"]] == [[str(ta["id"])]]


def test_exploration_area_ids_follow_a_fresh_uuid(db, svc, tmp_path):
    src = _mk(svc, "OLD")
    a = _area(svc, src, "OLD-A1", 1, "Checkout")
    _exploration(svc, src, [a["id"]])
    _mk(svc, "TARGET")
    file, _m = _bundle(svc, tmp_path, ["OLD"])
    plan, staged = _plan(db, file, {"OLD": "TARGET"})
    assert [r["area_ids"] for r in staged["explorations"]] == [[plan.id_remap[str(a["id"])]]]


def test_every_jsonb_column_is_classified(db):
    """Guard: a jsonb column may hold ids the remap must rewrite; each one is listed or known to hold none."""
    from assay.bundle import merge_plan

    with db.connect() as conn:
        rows = conn.execute("""select c.table_name t, c.column_name c from information_schema.columns c
            join information_schema.tables x on x.table_schema = c.table_schema and x.table_name = c.table_name
            where c.table_schema = 'public' and c.data_type = 'jsonb' and x.table_type = 'BASE TABLE'""").fetchall()
    unknown = [f"{r['t']}.{r['c']}" for r in rows
               if r["t"] not in registry.EXCLUDED and registry.TABLES[r["t"]].scope == "project"
               and (r["t"], r["c"]) not in merge_plan._JSON_UUID_ARRAYS
               and (r["t"], r["c"]) not in merge_plan._JSON_NO_IDS]
    assert not unknown, f"jsonb columns to classify (ids the import remap must rewrite, or none): {unknown}"
    listed = {(r["t"], r["c"]) for r in rows}
    assert set(merge_plan._JSON_UUID_ARRAYS) | merge_plan._JSON_NO_IDS <= listed, "a listed column is gone"


def _alias(svc, pid, kind, old, new):
    return _insert(svc, "key_aliases", project_id=pid, kind=kind, old_key=old, new_key=new)


def test_bundle_alias_follows_the_renumbered_key(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    _insert(svc_b, "tests", project_id=src, key="SHOP-T3", seq=3, origin="story")
    _alias(svc_b, src, "test", "OLD-T1", "SHOP-T3")
    tgt = _mk(svc, "WEBSHOP")
    _insert(svc, "tests", project_id=tgt, key="WEBSHOP-T57", seq=57, origin="story")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, staged = _plan(db, file, {"SHOP": "WEBSHOP"})
    assert [(r["old_key"], r["new_key"]) for r in staged["key_aliases"]] == [("OLD-T1", "WEBSHOP-T58")]


def test_alias_taken_in_target_is_not_emitted(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    _insert(svc_b, "tests", project_id=src, key="SHOP-T3", seq=3, origin="story")
    tgt = _mk(svc, "WEBSHOP")
    _insert(svc, "tests", project_id=tgt, key="WEBSHOP-T57", seq=57, origin="story")
    _alias(svc, tgt, "test", "SHOP-T3", "WEBSHOP-T9")  # an earlier import already claimed this old key
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, _ = _plan(db, file, {"SHOP": "WEBSHOP"})
    assert _renumbers(plan, "test") == {}
    taken = [r for r in plan.rows if r.action == "omitted" and r.detail.get("reason") == "alias_taken"]
    assert len(taken) == 1 and taken[0].detail["key"] == "SHOP-T3" and taken[0].table == "key_aliases"


def test_alias_taken_by_bundle_alias_wins(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    _insert(svc_b, "tests", project_id=src, key="SHOP-T3", seq=3, origin="story")
    _alias(svc_b, src, "test", "SHOP-T3", "SHOP-T1")  # the bundle already says where SHOP-T3 went
    _mk(svc, "WEBSHOP")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, _ = _plan(db, file, {"SHOP": "WEBSHOP"})
    assert _renumbers(plan, "test") == {}
    assert [r.detail["key"] for r in plan.rows if r.detail.get("reason") == "alias_taken"] == ["SHOP-T3"]


def test_same_prefix_old_key_live_in_target_is_not_aliased(db, svc, svc_b, tmp_path):
    """SHOP into SHOP: the live exact key outranks an alias, so an alias SHOP-T1 -> SHOP-T6 would never be used (every old
    key would silently name the target's item). No alias; an `omitted` row says what the old key now means."""
    src = _mk(svc_b, "SHOP")
    for seq in (1, 2):
        _insert(svc_b, "tests", project_id=src, key=f"SHOP-T{seq}", seq=seq, origin="story")
    tgt = _mk(svc, "SHOP")
    for seq in (1, 2, 3, 4, 5):
        _insert(svc, "tests", project_id=tgt, key=f"SHOP-T{seq}", seq=seq, origin="story")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, _ = _plan(db, file, {"SHOP": "SHOP"})
    assert _renumbers(plan, "test") == {}
    shadowed = sorted((r.detail["old_key"], r.detail["new_key"]) for r in plan.rows
                      if r.action == "omitted" and r.detail.get("reason") == "alias_shadowed")
    assert shadowed == [("SHOP-T1", "SHOP-T6"), ("SHOP-T2", "SHOP-T7")]
    row = next(r for r in plan.rows if r.detail.get("reason") == "alias_shadowed")
    assert row.table == "key_aliases" and row.detail["existing"] == "target" and row.detail["kind"] == "test"
    assert "SHOP-T1 in imported text now means the existing SHOP-T1; the imported item is SHOP-T6" in row.summary


def test_old_key_that_becomes_another_imported_key_is_shadowed(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    for seq in (3, 6):
        _insert(svc_b, "tests", project_id=src, key=f"SHOP-T{seq}", seq=seq, origin="story")
    tgt = _mk(svc, "SHOP")
    for seq in (1, 2, 3, 4, 5):
        _insert(svc, "tests", project_id=tgt, key=f"SHOP-T{seq}", seq=seq, origin="story")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, _ = _plan(db, file, {"SHOP": "SHOP"})
    # SHOP-T3 -> SHOP-T6 (shadowed by the live SHOP-T3); SHOP-T6 -> SHOP-T7 (SHOP-T6 is now the imported first item)
    assert _renumbers(plan, "test") == {}
    got = {r.detail["old_key"]: (r.detail["new_key"], r.detail["existing"]) for r in plan.rows
           if r.detail.get("reason") == "alias_shadowed"}
    assert got == {"SHOP-T3": ("SHOP-T6", "target"), "SHOP-T6": ("SHOP-T7", "imported")}


def test_new_project_keeps_incoming_seqs(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    for seq in (3, 7):
        _insert(svc_b, "tests", project_id=src, key=f"SHOP-T{seq}", seq=seq, origin="story")
    file, _m = _bundle(svc_b, tmp_path, ["SHOP"])
    plan, staged = _plan(db, file, {"SHOP": "new"})
    assert sorted((r["key"], r["seq"]) for r in staged["tests"]) == [("SHOP-T3", 3), ("SHOP-T7", 7)]
    assert _renumbers(plan, "test") == {}


def test_two_sources_folding_onto_one_dedupe_citations(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    u = svc_b.actor.id
    s1 = _insert(svc_b, "sources", project_id=src, kind="document", author_id=u, origin="doc://a", content="hello")
    s2 = _insert(svc_b, "sources", project_id=src, kind="document", author_id=u, origin="doc://a", content="hello")
    item = _insert(svc_b, "knowledge_items", project_id=src, type="check")
    rev = _insert(svc_b, "knowledge_revisions", item_id=item["id"], status="confirmed", author_id=u)
    for s in (s1, s2):
        _insert(svc_b, "citations", revision_id=rev["id"], source_id=s["id"], quote="q")
    tgt = _mk(svc, "ACME")
    t1 = _insert(svc, "sources", project_id=tgt, kind="document", author_id=svc.actor.id, origin="doc://a",
                 content="hello")
    file, _m = _bundle(svc_b, tmp_path, ["ACME"])
    plan, _ = _plan(db, file, {"ACME": "ACME"})
    assert {plan.id_remap[str(s["id"])] for s in (s1, s2)} == {str(t1["id"])}
    assert sorted(r.action for r in plan.rows if r.table == "sources") == ["already_present"] * 2
    cit = [r for r in plan.rows if r.table == "citations"]
    assert sorted(r.action for r in cit) == ["already_present", "create"]
    assert len({r.target_id for r in cit}) == 1


def test_two_areas_folding_onto_one_dedupe_links(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    a1 = _area(svc_b, src, "ACME-A1", 1, "Payments")  # folds by key
    a2 = _area(svc_b, src, "ACME-A2", 2, "billing")  # folds by name onto the same target area
    t = _insert(svc_b, "tests", project_id=src, key="ACME-T1", seq=1, origin="story")
    for a in (a1, a2):
        _insert(svc_b, "test_areas", test_id=t["id"], area_id=a["id"], added_by=svc_b.actor.id)
    tgt = _mk(svc, "ACME")
    ta = _area(svc, tgt, "ACME-A1", 1, "Billing")
    file, _m = _bundle(svc_b, tmp_path, ["ACME"])
    plan, staged = _plan(db, file, {"ACME": "ACME"})
    assert {plan.id_remap[str(a["id"])] for a in (a1, a2)} == {str(ta["id"])}
    links = [r for r in plan.rows if r.table == "test_areas"]
    assert sorted(r.action for r in links) == ["already_present", "create"]
    assert len({r.target_id for r in links}) == 1
