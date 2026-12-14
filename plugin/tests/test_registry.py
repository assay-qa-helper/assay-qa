import datetime
import hashlib
import itertools
import uuid

from psycopg.types.json import Jsonb

from assay.models import Step
from assay.storage import blobs, registry


def _relations(db):
    with db.connect() as conn:
        tables = {r["tablename"] for r in conn.execute("select tablename from pg_tables where schemaname='public'")}
        views = {r["viewname"] for r in conn.execute("select viewname from pg_views where schemaname='public'")}
    return tables, views


def test_registry_classifies_every_table(db):
    tables, views = _relations(db)
    for t in sorted(tables - set(registry.TABLES) - registry.EXCLUDED):
        raise AssertionError(f"table {t} is not classified in assay/storage/registry.py: a bundle would silently drop it")
    for v in sorted(views - registry.EXCLUDED):
        raise AssertionError(f"view {v} is not listed as excluded in assay/storage/registry.py")
    for name in registry.TABLES:
        assert name in tables, f"registry lists {name}, which does not exist"
    for name in registry.EXCLUDED:
        assert name in tables | views, f"registry excludes {name}, which does not exist"
    assert {n for n, t in registry.TABLES.items() if t.scope == "excluded"} <= registry.EXCLUDED
    assert registry.TABLES["users"].scope == "global"
    assert all(t.project_sql for t in registry.TABLES.values() if t.scope == "project")
    assert all(p in registry.TABLES for t in registry.TABLES.values() for p in t.parents)


def test_registry_project_sql_runs(db):
    with db.connect() as conn:
        for name, t in registry.TABLES.items():
            if t.project_sql is None:
                continue
            rows = conn.execute(t.project_sql, {"pids": [uuid.uuid4()]}).fetchall()
            assert rows == [], name


def test_registry_project_sql_selects_a_projects_rows(svc, project, db):
    """The SQL returns real rows for the project and nothing for another one."""
    svc.create_project("OTHER", "Other", {})
    svc.draft_test("ACME", "T", "", [Step("a", "b", basis="rule")], story_ref="ACME-1")
    with db.connect() as conn:
        mine = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        theirs = conn.execute("select id from projects where key = 'OTHER'").fetchone()["id"]
        for name in ("tests", "test_versions"):
            sql = registry.TABLES[name].project_sql
            assert conn.execute(sql, {"pids": [mine]}).fetchall(), name
            assert not conn.execute(sql, {"pids": [theirs]}).fetchall(), name
        assert [r["id"] for r in conn.execute(registry.TABLES["projects"].project_sql, {"pids": [mine]})] == [mine]


_N = itertools.count(1)
# Project-scoped tables the exact-rows test cannot populate (none: every one is filled below).
NOT_POPULATED: set[str] = set()


def _row(conn, table, **vals):
    """Insert one row, filling every other NOT NULL column that has no default with a unique dummy; returns it."""
    cols = conn.execute("""select column_name, data_type from information_schema.columns
                           where table_schema = 'public' and table_name = %s and is_nullable = 'NO'
                           and column_default is null and column_name <> all(%s)""", (table, list(vals))).fetchall()
    fill = {"text": lambda c: f"{c}-{next(_N)}", "integer": lambda c: next(_N), "bigint": lambda c: next(_N),
            "boolean": lambda c: False, "jsonb": lambda c: Jsonb({}), "ARRAY": lambda c: ["x"],
            "bytea": lambda c: b"x", "timestamp with time zone": lambda c: datetime.datetime.now(datetime.timezone.utc)}
    for c in cols:
        if c["data_type"] not in fill:
            raise AssertionError(f"{table}.{c['column_name']} ({c['data_type']}) needs a value in the test")
        vals[c["column_name"]] = fill[c["data_type"]](c["column_name"])
    names = ", ".join(vals)
    marks = ", ".join(["%s"] * len(vals))
    return conn.execute(f"insert into {table} ({names}) values ({marks}) returning *", list(vals.values())).fetchone()


def _populate(conn, pid, u, shared_sha, shared_bytes):
    """Fill every project-scoped table for one project; returns {table: set of key tuples} it must select."""
    exp: dict[str, set] = {}

    def add(table, **vals):
        r = _row(conn, table, **vals)
        exp.setdefault(table, set()).add(tuple(str(r[k]) for k in registry.TABLES[table].key))
        return r

    exp["projects"] = {(str(pid),)}
    area = add("areas", project_id=pid)
    add("area_revisions", area_id=area["id"], status="confirmed", action_policy="look", author_id=u)
    session = add("sessions", project_id=pid, subject_kind="story", lifecycle="open", created_by=u, updated_by=u)
    add("session_events", session_id=session["id"], kind="note", actor_id=u)
    agent = add("agent_runs", project_id=pid, session_id=session["id"], status="running", started_by=u)
    src = add("sources", project_id=pid, kind="document", author_id=u, session_id=session["id"])
    item = add("knowledge_items", project_id=pid, type="check", area_id=area["id"])
    rev = add("knowledge_revisions", item_id=item["id"], status="confirmed", author_id=u, agent_run_id=agent["id"])
    add("citations", revision_id=rev["id"], source_id=src["id"])
    q = add("questions", project_id=pid, status="open", author_id=u)
    add("question_links", question_id=q["id"], source_id=src["id"])
    add("question_links", question_id=q["id"], knowledge_item_id=item["id"])
    test = add("tests", project_id=pid, origin="story")
    tv = add("test_versions", test_id=test["id"], status="approved", author_id=u)
    add("test_version_knowledge", test_version_id=tv["id"], knowledge_revision_id=rev["id"])
    for kind, subject in (("test_version", tv["id"]), ("area_action_policy", area["id"]), ("area_review", area["id"])):
        add("approvals", subject_kind=kind, subject_id=subject, approver_id=u)
    expl = add("explorations", project_id=pid, status="active", started_by=u, session_id=session["id"])
    add("gate_approvals", session_id=session["id"], approver_id=u)
    add("gate_approvals", exploration_id=expl["id"], approver_id=u)
    fe = add("frontier_entries", project_id=pid, status="found", area_id=area["id"], exploration_id=expl["id"])
    add("frontier_sources", entry_id=fe["id"], source_id=src["id"])
    tset = add("test_sets", project_id=pid, created_by=u, area_id=area["id"])
    add("test_set_members", set_id=tset["id"], test_id=test["id"], added_by=u)
    plan = add("test_plans", project_id=pid, created_by=u)
    add("test_plan_entries", plan_id=plan["id"], kind="test", ref_id=test["id"], added_by=u)
    add("test_plan_links", plan_id=plan["id"], kind="story")
    ex = add("executions", project_id=pid, status="open", created_by=u)
    add("executions", project_id=pid, status="open", created_by=u, parent_execution_id=ex["id"])
    add("execution_items", execution_id=ex["id"], test_id=test["id"], test_version_id=tv["id"])
    add("execution_plans", execution_id=ex["id"], plan_id=plan["id"])
    add("test_areas", test_id=test["id"], area_id=area["id"], added_by=u)
    add("test_area_events", test_id=test["id"], area_id=area["id"], action="added", actor_id=u)
    add("area_suggestions", project_id=pid, test_id=test["id"], area_id=area["id"], status="open", created_by=u)
    rnd = add("trial_rounds", project_id=pid, exploration_id=expl["id"], status="open", started_by=u)
    add("trial_round_tests", round_id=rnd["id"], test_id=test["id"])
    run = add("runs", test_version_id=tv["id"], method="manual", status="running", kind="official", author_id=u,
              trial_round_id=rnd["id"], session_id=session["id"])
    add("runs", test_version_id=tv["id"], method="manual", status="finished", kind="official", author_id=u,
        replaced_by=run["id"])
    add("run_steps", run_id=run["id"], step=1, status="passed")
    bug = add("bugs", project_id=pid, status="draft", created_by=u)
    add("bug_runs", bug_id=bug["id"], run_id=run["id"])
    add("bug_tests", bug_id=bug["id"], test_id=test["id"])
    add("flag_states", project_id=pid, state="on", basis="declared")
    add("refs", project_id=pid, rel="about", created_by=u, from_id=uuid.uuid4(), to_id=uuid.uuid4())
    lo, hi = sorted((item["id"], uuid.uuid4()))
    add("pair_marks", project_id=pid, subject_kind="knowledge", a_id=lo, b_id=hi, label="possible_duplicate",
        origin="user", created_by=u, session_id=session["id"], agent_run_id=agent["id"])
    link = add("tm_links", project_id=pid, tool="xray-cloud", kind="test", item_id=test["id"], tool_key="X-1")
    add("tm_link_versions", link_id=link["id"], version=1)
    add("test_reviews", project_id=pid, test_id=test["id"], state="reviewed", agent_run_id=agent["id"],
        session_id=session["id"], created_by=u)
    add("test_reviews", project_id=pid, test_id=test["id"], state="skipped", created_by=u)
    an = add("anomalies", project_id=pid, key=f"N-{str(pid)[:8]}", seq=1, category="error", title="t", signature="s",
             created_by=u, area_id=area["id"], exploration_id=expl["id"], session_id=session["id"],
             source_id=src["id"], agent_run_id=agent["id"], bug_id=bug["id"])
    loose = add("evidence", project_id=pid, sha256=shared_sha, size_bytes=len(shared_bytes))
    add("anomaly_evidence", anomaly_id=an["id"], evidence_id=loose["id"])
    add("credentials", project_id=pid, alias="login-" + str(pid)[:8], type="login", fields=["username"], created_by=u)
    imp = add("imports", project_id=pid, applied_by=u)
    add("key_aliases", project_id=pid, kind="test", old_key="OLD-1", new_key="NEW-1", import_id=imp["id"])
    art = add("artifacts", project_id=pid, kind="note", session_id=session["id"])
    av = add("artifact_versions", artifact_id=art["id"], status="draft", author_id=u)
    add("artifact_posts", artifact_version_id=av["id"], posted_by=u)

    # evidence: one blob shared with the other project, one of its own; one row on a run, one loose
    own = f"own bytes {pid}".encode()
    own_sha = hashlib.sha256(own).hexdigest()
    for sha, data in ((shared_sha, shared_bytes), (own_sha, own)):
        blobs.put(conn, sha, data)
        exp.setdefault("evidence_blobs", set()).add((sha,))
        exp.setdefault("evidence_blob_chunks", set()).add((sha, "0"))
    add("evidence", project_id=pid, run_id=run["id"], sha256=shared_sha, size_bytes=len(shared_bytes), step=1)
    add("evidence", project_id=pid, sha256=own_sha, size_bytes=len(own), agent_run_id=agent["id"])
    return exp


def test_registry_project_sql_exact_rows(svc, project, db):
    """Two fully populated projects: every project_sql selects exactly its project's rows, and the union for both."""
    other = svc.create_project("OTHER", "Other", {})
    shared = b"a screenshot both projects hold"
    sha = hashlib.sha256(shared).hexdigest()
    with db.connect() as conn:
        ids = {r["key"]: r["id"] for r in conn.execute("select id, key from projects")}
        a, b = ids["ACME"], ids[other.key]
        exp_a = _populate(conn, a, svc.actor.id, sha, shared)
        exp_b = _populate(conn, b, svc.actor.id, sha, shared)
        # a blob that belongs to no project's evidence is selected for neither
        blobs.put(conn, hashlib.sha256(b"orphan").hexdigest(), b"orphan")

    def selected(conn, table, pids):
        t = registry.TABLES[table]
        return {tuple(str(r[k]) for k in t.key) for r in conn.execute(t.project_sql, {"pids": pids})}

    covered = set(exp_a) | NOT_POPULATED
    assert covered == {n for n, t in registry.TABLES.items() if t.scope == "project"}, \
        "a project-scoped table is neither populated nor listed in NOT_POPULATED"
    with db.connect() as conn:
        for table in sorted(exp_a):
            only_a, only_b = selected(conn, table, [a]), selected(conn, table, [b])
            both = selected(conn, table, [a, b])
            assert only_a == exp_a[table], f"{table}: project A rows"
            assert only_b == exp_b[table], f"{table}: project B rows"
            assert both == exp_a[table] | exp_b[table], f"{table}: union of both projects"
        # the shared blob is in both bundles, an own blob in one
        assert (sha,) in selected(conn, "evidence_blobs", [a]) & selected(conn, "evidence_blobs", [b])
        assert len(selected(conn, "evidence_blobs", [a])) == 2


def test_restore_order_respects_fks(db):
    order = registry.restore_order()
    assert len(order) == len(set(order))
    assert "schema_migrations" not in order and set(order) == {
        n for n, t in registry.TABLES.items() if t.scope != "excluded"}
    pos = {n: i for i, n in enumerate(order)}
    with db.connect() as conn:
        fks = conn.execute("""select c.conrelid::regclass::text as child, c.confrelid::regclass::text as parent
                              from pg_constraint c where c.contype = 'f'
                              and c.connamespace = 'public'::regnamespace""").fetchall()
    assert fks
    with db.connect() as conn:
        selfrefs = {(r["t"], r["col"]) for r in conn.execute("""
            select c.conrelid::regclass::text as t, a.attname as col from pg_constraint c
            join pg_attribute a on a.attrelid = c.conrelid and a.attnum = any(c.conkey)
            where c.contype = 'f' and c.conrelid = c.confrelid and c.connamespace = 'public'::regnamespace""")}
    assert selfrefs == {("executions", "parent_execution_id"), ("knowledge_items", "retired_into"),
                        ("knowledge_revisions", "supersedes"),
                        ("runs", "replaced_by"), ("sessions", "merged_into")}, \
        "a self-referencing foreign key changed: note it in assay/storage/registry.py and handle it in restore"
    for fk in fks:
        child, parent = fk["child"], fk["parent"]
        if child == parent or child not in pos or parent not in pos:
            continue  # self-references are noted in the registry; excluded tables are not restored
        assert pos[parent] < pos[child], f"{parent} must be restored before {child}"
    # the registry's own parents agree with the order
    for name, t in registry.TABLES.items():
        for p in t.parents:
            if name in pos and p in pos:
                assert pos[p] < pos[name], f"{p} must be restored before {name}"


def test_every_project_table_has_merge_policy():
    for name, t in registry.TABLES.items():
        if t.scope == "project":
            assert t.merge in ("append_only", "mutable", "link"), f"{name} has no merge policy"
        else:
            assert t.merge is None, f"{name} is not project-scoped and needs no merge policy"


def test_ignore_columns_exist(db):
    with db.connect() as conn:
        for name, t in registry.TABLES.items():
            cols = {r["column_name"] for r in conn.execute(
                "select column_name from information_schema.columns where table_schema='public' and table_name=%s",
                (name,))}
            for c in t.ignore:
                assert c in cols, f"{name}.ignore lists {c}, which is not a column"


def test_compare_columns_leave_out_key_and_bookkeeping(db):
    with db.connect() as conn:
        sessions = registry.compare_columns(conn, "sessions")
        assert "id" not in sessions and "updated_at" not in sessions and "updated_by" not in sessions
        assert "story_key" in sessions and "state" in sessions
        # a composite key: neither key column is compared
        assert registry.compare_columns(conn, "bug_runs") == ["step", "note", "manual", "linked_by", "linked_at"]
        assert "tsv" not in registry.compare_columns(conn, "knowledge_revisions")
        assert "tsv" not in registry.compare_columns(conn, "sources")


def test_lifecycle_columns_are_real_and_only_on_append_only(db):
    with db.connect() as conn:
        for name, t in registry.TABLES.items():
            cols = {r["column_name"] for r in conn.execute(
                "select column_name from information_schema.columns where table_schema='public' and table_name=%s",
                (name,))}
            for c in t.lifecycle:
                assert c in cols, f"{name}.lifecycle lists {c}, which is not a column"
                assert c not in t.ignore, f"{name}.{c} is both lifecycle and ignored"
                assert c not in t.key, f"{name}.{c} is a key column"
            if t.lifecycle:
                assert t.merge == "append_only", f"{name} has lifecycle columns but is {t.merge}"
        assert set(registry.lifecycle_columns("runs")) >= {"status", "verdict", "voided_at", "replaced_by"}
        # a step's action is what the step is, not how it went: content; its expected result stays lifecycle
        assert "action" in registry.content_columns(conn, "run_steps")
        assert "expected" in registry.lifecycle_columns("run_steps")
        content = registry.content_columns(conn, "knowledge_revisions")
        assert "body" in content and "title" in content and "status" not in content and "decided_at" not in content
        assert registry.content_columns(conn, "sources") == registry.compare_columns(conn, "sources")


def _update_texts(source: str, table: str) -> list[str]:
    """The SET clauses of every UPDATE of `table` (and every ON CONFLICT ... DO UPDATE of an insert into it) in `source`."""
    import re

    out = []
    for m in re.finditer(rf"(?is)\bupdate\s+(?:public\.)?{table}\b(.*?)(?:\bwhere\b|\"\"\"|\breturning\b)", source):
        out.append(m.group(1))
    for m in re.finditer(rf"(?is)\binsert\s+into\s+(?:public\.)?{table}\b.*?\bon\s+conflict\b(.*?)(?:\"\"\"|\breturning\b|;)",
                         source):
        out.append(m.group(1))
    return out


def test_every_lifecycle_column_is_written_by_some_service_statement():
    """Guard: a lifecycle column (the part of an append-only row an import compares as 'how it went') that no UPDATE or
    upsert in the service ever sets is dead weight, or the registry names the wrong column."""
    import re
    from pathlib import Path

    import assay.service

    source = "\n".join(p.read_text() for p in sorted(Path(assay.service.__file__).parent.rglob("*.py")))
    missing = []
    for name, t in registry.TABLES.items():
        texts = _update_texts(source, name) if t.lifecycle else []
        assert texts or not t.lifecycle, f"{name} has lifecycle columns but no UPDATE of it was found in the service"
        for c in t.lifecycle:
            if not any(re.search(rf"\b{c}\b", x) for x in texts):
                missing.append(f"{name}.{c}")
    assert not missing, f"lifecycle columns that no service UPDATE or upsert sets: {missing}"
