"""The table registry: every table in the schema classified, so a bundle can never silently drop one.

Scopes:
- "project":  rows belong to one project; `project_sql` selects the key columns of a project's rows;
- "global":   rows belong to no project (users); a bundle carries only those it references;
- "excluded": never bundled (schema_migrations).

`project_sql` takes one parameter, `%(pids)s`, a uuid[] of project ids. It selects the table's key columns (`key`),
`id` for most tables. `parents` lists the tables that must be restored first: every foreign key to another registry
table, plus the targets of polymorphic references (approvals.subject_id). `restore_order()` sorts by them.

Foreign keys that point back to the same table are self-references (executions.parent_execution_id,
knowledge_items.retired_into, knowledge_revisions.supersedes, runs.replaced_by, sessions.merged_into): they are not in
`parents`, a restore inserts such a table in dependency order itself or defers the constraint. There are no other
cycles.

Adding a table: add it here (the guard test fails until you do), with the SQL that selects its project's rows.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

Scope = Literal["project", "global", "excluded"]
MergePolicy = Literal["append_only", "mutable", "link"]


@dataclass(frozen=True)
class Table:
    scope: Scope
    project_sql: str | None = None
    parents: tuple[str, ...] = ()
    key: tuple[str, ...] = ("id",)
    # How an import treats a row whose key already exists in the target (project-scope tables only):
    # append_only: must be identical, anything else is an error; mutable: may differ, a conflict needing a decision;
    # link: insert if missing. `ignore` lists bookkeeping columns left out of content hashes.
    merge: MergePolicy | None = None
    ignore: tuple[str, ...] = ()
    # append_only tables only: the columns the service updates in place after insert (a status, a decision, a
    # finish). Same key, content columns (compare_columns minus lifecycle) differ -> refuse the import. Content equal
    # but lifecycle differs -> a conflict needing a decision, and `take_incoming` overwrites the lifecycle columns only.
    lifecycle: tuple[str, ...] = ()


_P = "project_id = ANY(%(pids)s)"


def _select(table: str, where: str, key: tuple[str, ...] = ("id",)) -> str:
    return f"SELECT {', '.join(key)} FROM {table} WHERE {where}"


def _direct(table: str, parents: tuple[str, ...] = (), key: tuple[str, ...] = ("id",)) -> Table:
    """A table with its own project_id column."""
    return Table("project", _select(table, _P, key), ("projects", *parents), key)


def _via(table: str, parent: str, fk: str, parent_key: str = "id", *extra_parents: str,
         key: tuple[str, ...] = ("id",)) -> Table:
    """A child table: its rows are those whose `fk` points at a row of `parent` (itself selected by project)."""
    sub = _PROJECT_SQL[parent]
    inner = f"SELECT {parent_key} FROM ({sub}) AS p"
    return Table("project", _select(table, f"{fk} IN ({inner})", key), (parent, *extra_parents), key)


# The SQL that selects each parent's rows, reused by its children. (Parents with a project_id column first.)
_PROJECT_SQL: dict[str, str] = {}


def _reg(name: str, table: Table) -> Table:
    _PROJECT_SQL[name] = table.project_sql  # type: ignore[assignment]
    return table


TABLES: dict[str, Table] = {}


def _add(name: str, table: Table) -> None:
    TABLES[name] = _reg(name, table)


# ---- global and excluded ----------------------------------------------------------------------------------------
_add("users", Table("global"))  # bundled only when a bundled row references the user
_add("schema_migrations", Table("excluded", key=("version",)))  # each database has its own schema history
_add("assay_meta", Table("excluded", key=("key",)))  # per-database facts (db_uid): every database keeps its own

# ---- projects and tables with their own project_id --------------------------------------------------------------
_add("projects", Table("project", "SELECT id FROM projects WHERE id = ANY(%(pids)s)", ("users",)))  # archived_by
_add("sessions", _direct("sessions", ("users",)))  # merged_into is a self-reference
_add("agent_runs", _direct("agent_runs", ("sessions", "users")))
_add("sources", _direct("sources", ("users", "sessions", "agent_runs")))
_add("areas", _direct("areas"))
_add("knowledge_items", _direct("knowledge_items", ("areas", "users")))  # retired_into is a self-reference
_add("questions", _direct("questions", ("users", "knowledge_revisions", "sessions", "agent_runs")))
_add("tests", _direct("tests", ("users",)))
_add("explorations", _direct("explorations", ("users", "sessions")))
_add("frontier_entries", _direct("frontier_entries", ("areas", "explorations")))
_add("test_sets", _direct("test_sets", ("users", "areas")))
_add("test_plans", _direct("test_plans", ("users",)))
_add("executions", _direct("executions", ("users",)))  # parent_execution_id is a self-reference
_add("area_suggestions", _direct("area_suggestions", ("areas", "tests", "users")))
_add("bugs", _direct("bugs", ("users", "sessions", "agent_runs")))
_add("trial_rounds", _direct("trial_rounds", ("explorations", "users")))
_add("refs", _direct("refs", ("users",)))  # polymorphic from/to, but the row itself carries project_id
_add("imports", _direct("imports", ("users",)))  # a bundle applied to a project (0035): re-importing it is a no-op
_add("pair_marks", _direct("pair_marks", ("users", "sessions", "agent_runs", "imports")))  # a_id/b_id: polymorphic
# an Assay item -> its test-management tool key (0036); item_id is polymorphic by kind, so its targets are parents
_add("tm_links", _direct("tm_links", ("tests", "test_sets", "test_plans", "executions", "sources")))
# whether a draft was reviewed (by a test-reviewer run) or its review skipped by the user (0040); rows never change
_add("test_reviews", _direct("test_reviews", ("tests", "agent_runs", "sessions", "users")))
# what the explorer found odd (0041): one open row per cause within an exploration
_add("anomalies", _direct("anomalies", ("areas", "bugs", "explorations", "sessions", "sources", "agent_runs", "users")))
_add("credentials", _direct("credentials", ("users",), ("project_id", "alias")))  # aliases and names, never values
_add("artifacts", _direct("artifacts", ("sessions",)))
_add("key_aliases", _direct("key_aliases", ("imports",)))  # old key -> new key after a merge
_add("flag_states", _direct("flag_states", ("runs", "users")))
_add("evidence", _direct("evidence", ("runs", "agent_runs")))  # project_id since migration 0029; run_id may be null

# ---- children reached through a parent ---------------------------------------------------------------------------
_add("area_revisions", _via("area_revisions", "areas", "area_id", "id", "users"))
_add("knowledge_revisions", _via("knowledge_revisions", "knowledge_items", "item_id", "id",
                                 "users", "sessions", "agent_runs"))  # supersedes is a self-reference
_add("citations", _via("citations", "knowledge_revisions", "revision_id", "id", "sources",
                       key=("revision_id", "source_id", "quote")))  # no primary key: the natural key
_add("question_links", _via("question_links", "questions", "question_id", "id", "sources", "knowledge_items",
                            key=("question_id", "source_id", "knowledge_item_id")))  # no primary key; the two targets
#                                                                                    are alternatives and may be null
_add("test_versions", _via("test_versions", "tests", "test_id", "id", "users", "sessions", "agent_runs"))
_add("test_version_knowledge", _via("test_version_knowledge", "test_versions", "test_version_id", "id",
                                    "knowledge_revisions",
                                    key=("test_version_id", "knowledge_revision_id")))
# runs have no project_id: test_versions -> tests
_add("runs", _via("runs", "test_versions", "test_version_id", "id", "users", "execution_items", "trial_rounds",
                  "sessions", "agent_runs"))  # replaced_by is a self-reference; execution_items hold no run reference
_add("run_steps", _via("run_steps", "runs", "run_id", "id", key=("run_id", "step")))
_add("bug_runs", _via("bug_runs", "bugs", "bug_id", "id", "runs", "users", key=("bug_id", "run_id")))
_add("bug_tests", _via("bug_tests", "bugs", "bug_id", "id", "tests", key=("bug_id", "test_id")))
_add("test_areas", _via("test_areas", "tests", "test_id", "id", "areas", "users", key=("test_id", "area_id")))
_add("test_area_events", _via("test_area_events", "tests", "test_id", "id", "areas", "users"))
_add("test_set_members", _via("test_set_members", "test_sets", "set_id", "id", "tests", "users",
                              key=("set_id", "test_id")))
_add("test_plan_entries", _via("test_plan_entries", "test_plans", "plan_id", "id", "users",
                               key=("plan_id", "kind", "ref_id")))
_add("test_plan_links", _via("test_plan_links", "test_plans", "plan_id", "id", key=("plan_id", "tracker_key")))
_add("execution_items", _via("execution_items", "executions", "execution_id", "id", "tests", "test_versions",
                             "test_plans"))
_add("execution_plans", _via("execution_plans", "executions", "execution_id", "id", "test_plans",
                             key=("execution_id", "plan_id")))
_add("trial_round_tests", _via("trial_round_tests", "trial_rounds", "round_id", "id", "tests",
                               key=("round_id", "test_id")))
_add("frontier_sources", _via("frontier_sources", "frontier_entries", "entry_id", "id", "sources",
                              key=("entry_id", "source_id")))
_add("session_events", _via("session_events", "sessions", "session_id", "id", "users", "agent_runs"))
_add("anomaly_evidence", _via("anomaly_evidence", "anomalies", "anomaly_id", "id", "evidence",
                              key=("anomaly_id", "evidence_id")))
_add("tm_link_versions", _via("tm_link_versions", "tm_links", "link_id", key=("link_id", "version")))
_add("artifact_versions", _via("artifact_versions", "artifacts", "artifact_id", "id", "users", "agent_runs"))
_add("artifact_posts", _via("artifact_posts", "artifact_versions", "artifact_version_id", "id", "users"))

# Polymorphic and doubly-keyed tables.
# approvals.subject_id has no foreign key; the kinds written are 'test_version' (a test_versions id) and
# 'area_action_policy' / 'area_review' (an areas id).
_add("approvals", Table(
    "project",
    "SELECT id FROM approvals WHERE subject_id IN ("
    f"SELECT id FROM test_versions WHERE test_id IN ({_PROJECT_SQL['tests']}) "
    f"UNION SELECT id FROM areas WHERE {_P})",
    ("users", "test_versions", "areas")))
# gate_approvals hang off a session or an exploration (either may be null).
_add("gate_approvals", Table(
    "project",
    f"SELECT id FROM gate_approvals WHERE session_id IN ({_PROJECT_SQL['sessions']}) "
    f"OR exploration_id IN ({_PROJECT_SQL['explorations']})",
    ("sessions", "explorations", "users")))

# ---- evidence bytes: through evidence.sha256; a blob shared by two projects goes into both bundles -------------------
_add("evidence_blobs", Table(
    "project",
    "SELECT sha256 FROM evidence_blobs WHERE sha256 IN (SELECT sha256 FROM evidence WHERE project_id = ANY(%(pids)s))",
    ("evidence",), ("sha256",)))  # no foreign key to evidence, but the bytes are restored with its rows
_add("evidence_blob_chunks", Table(
    "project",
    "SELECT sha256, seq FROM evidence_blob_chunks WHERE sha256 IN "
    "(SELECT sha256 FROM evidence WHERE project_id = ANY(%(pids)s))",
    ("evidence_blobs",), ("sha256", "seq")))

# schema_migrations is a table; the views are derived and rebuilt by the migrations.
EXCLUDED: frozenset[str] = frozenset({"schema_migrations", "assay_meta", "refs_all", "knowledge_current"})


# ---- merge policy and bookkeeping columns, per project table -------------------------------------------------------
# (policy, columns left out of hashes). Classified from the columns and from how the service writes each table:
# an append_only table the service still updates in place (knowledge_revisions, test_versions, runs, run_steps,
# artifact_versions) lists those columns as `lifecycle`, below.
_A, _M, _L = "append_only", "mutable", "link"
_MERGE: dict[str, tuple[MergePolicy, tuple[str, ...]]] = {
    "projects": (_M, ("uid", "settings_version", "archived_at", "archived_by", "archive_note")),
    "sessions": (_M, ("version", "updated_at", "updated_by")),
    "agent_runs": (_M, ("claude_agent_id", "claude_session_id", "bound_at")),
    "sources": (_A, ("tsv",)),
    "areas": (_M, ()),
    "knowledge_items": (_M, ()),
    "questions": (_M, ()),
    "tests": (_M, ()),
    "explorations": (_M, ()),
    "frontier_entries": (_M, ()),
    "test_sets": (_M, ()),
    "test_plans": (_M, ()),
    "executions": (_M, ()),
    "area_suggestions": (_M, ()),
    "bugs": (_M, ()),
    "trial_rounds": (_M, ()),
    "refs": (_L, ()),
    # an import of a bundle into a project: the bundle's data is in the project, so its re-import is a no-op there
    "imports": (_A, ("carried",)),  # carried: set when a bundled row comes in with an import (history)
    "pair_marks": (_M, ("import_id",)),
    "tm_links": (_M, ("updated_at", "synced_at")),
    "tm_link_versions": (_M, ("published_at",)),  # publishing a version again refreshes published_at
    "test_reviews": (_A, ()),
    "anomalies": (_M, ()),
    "anomaly_evidence": (_L, ()),
    "credentials": (_M, ()),
    "artifacts": (_A, ()),
    "key_aliases": (_L, ("import_id",)),
    "flag_states": (_M, ()),
    "evidence": (_A, ("path",)),  # path is where this machine keeps the file; sha256 identifies the bytes
    "area_revisions": (_A, ()),
    "knowledge_revisions": (_A, ("tsv",)),
    "citations": (_A, ()),
    "question_links": (_L, ()),
    "test_versions": (_A, ()),
    "test_version_knowledge": (_L, ()),
    "runs": (_A, ()),
    "run_steps": (_A, ()),
    "bug_runs": (_L, ()),
    "bug_tests": (_L, ()),
    "test_areas": (_L, ()),
    "test_area_events": (_A, ("uid",)),  # uid is a local unique id beside id
    "test_set_members": (_L, ()),
    "test_plan_entries": (_L, ()),
    "test_plan_links": (_L, ()),
    "execution_items": (_M, ()),
    "execution_plans": (_L, ()),
    "trial_round_tests": (_L, ()),
    "frontier_sources": (_L, ()),
    "session_events": (_A, ()),
    "artifact_versions": (_A, ()),
    "artifact_posts": (_A, ()),
    "approvals": (_A, ()),
    "gate_approvals": (_M, ()),
    "evidence_blobs": (_A, ("created_at",)),
    "evidence_blob_chunks": (_A, ()),
}
# Lifecycle columns of append_only tables, from the UPDATE statements in assay/service (file:line):
_LIFECYCLE: dict[str, tuple[str, ...]] = {
    # knowledge.py:372 (confirm), :381 (accept a proposal), :405 (dispute): status, decided_by, decided_at, decision_note
    "knowledge_revisions": ("status", "decided_by", "decided_at", "decision_note"),
    # tests.py:350 (approve) sets status; tests.py:331 (attach to a session) sets session_id and provenance
    "test_versions": ("status", "session_id", "provenance"),
    # artifacts.py:223 and :225 set status (superseded / approved)
    "artifact_versions": ("status",),
    # runs.py:283 video, video_reason; :575 status, actual, verdict, observations, finished_at;
    # :611 voided_at, void_reason, replaced_by
    "runs": ("video", "video_reason", "status", "actual", "verdict", "observations", "finished_at",
             "voided_at", "void_reason", "replaced_by"),
    # runs.py:243 upserts (on conflict do update) every result column and recorded_at. `action` is left out: it is
    # what the step is (content), so a different action under the same (run_id, step) refuses the import; `expected`
    # stays lifecycle.
    "run_steps": ("status", "expected", "actual", "reason", "credential_alias", "data_note", "recorded_at"),
}
for _name, (_policy, _ignore) in _MERGE.items():
    TABLES[_name] = replace(TABLES[_name], merge=_policy, ignore=_ignore, lifecycle=_LIFECYCLE.get(_name, ()))
del _name, _policy, _ignore


def compare_columns(conn, table: str) -> list[str]:
    """The columns of `table` that decide whether two rows are the same: all columns, in table order, minus the
    registry's `ignore` columns and the key columns."""
    t = TABLES[table]
    skip = set(t.ignore) | set(t.key)
    rows = conn.execute("select column_name from information_schema.columns "
                        "where table_schema = 'public' and table_name = %s order by ordinal_position", (table,))
    return [r["column_name"] for r in rows if r["column_name"] not in skip]


def content_columns(conn, table: str) -> list[str]:
    """compare_columns minus the lifecycle columns: what must be identical for the same key on an append_only table."""
    life = set(TABLES[table].lifecycle)
    return [c for c in compare_columns(conn, table) if c not in life]


def lifecycle_columns(table: str) -> list[str]:
    return list(TABLES[table].lifecycle)


def restore_order() -> list[str]:
    """Every bundled table (not excluded) after all of its parents; ties broken by name, so the order is stable."""
    names = sorted(n for n, t in TABLES.items() if t.scope != "excluded")
    done: list[str] = []
    seen: set[str] = set()
    visiting: set[str] = set()

    def visit(n: str) -> None:
        if n in seen:
            return
        if n in visiting:
            raise ValueError(f"table registry has a parent cycle at {n}")
        visiting.add(n)
        for p in sorted(TABLES[n].parents):
            if TABLES[p].scope != "excluded":
                visit(p)
        visiting.discard(n)
        seen.add(n)
        done.append(n)

    for n in names:
        visit(n)
    return done
