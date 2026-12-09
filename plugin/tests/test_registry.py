import uuid

from assay.models import Step
from assay.storage import registry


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
