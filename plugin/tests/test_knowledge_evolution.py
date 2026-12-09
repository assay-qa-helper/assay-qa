"""Phase 4 schema foundation: migration 0026 (basis, pending, decision, planned), knowledge_current, labels."""
from __future__ import annotations

import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from assay.service.knowledge import knowledge_label
from assay.storage import migrate
from assay.storage.db import Database

MIGRATION = Path(migrate.__file__).parent / "migrations" / "0026_knowledge_evolution.sql"


@pytest.fixture
def old_db(pg_uri, request):
    """A fresh database migrated up to 0025, to seed legacy data before 0026 runs."""
    name = f"assay_kev_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(pg_uri, autocommit=True) as admin:
        admin.execute(f"create database {name}")

    def drop():
        with psycopg.connect(pg_uri, autocommit=True) as admin:
            admin.execute(f"drop database if exists {name} with (force)")

    request.addfinalizer(drop)
    db = Database(make_conninfo(pg_uri, dbname=name))
    assert migrate.apply(db, upto=25) == 25
    return db


class Seed:
    def __init__(self, conn):
        self.conn = conn
        self.uid = conn.execute("insert into users (name, is_local) values ('tester', true) returning id").fetchone()["id"]
        self.pid = conn.execute("insert into projects (key, name, settings) values ('ACME', 'Acme', '{}') returning id"
                                ).fetchone()["id"]

    def source(self, kind, content="The rule is stated here."):
        return self.conn.execute(
            "insert into sources (project_id, kind, title, content, origin, author_id) values (%s,%s,'s',%s,'o',%s) returning id",
            (self.pid, kind, content, self.uid)).fetchone()["id"]

    def item(self):
        return self.conn.execute("insert into knowledge_items (project_id, type) values (%s, 'domain_rule') returning id",
                                 (self.pid,)).fetchone()["id"]

    def rev(self, item, version, status, body="body", cite=None, supersedes=None):
        rid = self.conn.execute(
            """insert into knowledge_revisions (item_id, version, title, body, status, author_id, supersedes)
               values (%s,%s,'Rule',%s,%s,%s,%s) returning id""",
            (item, version, body, status, self.uid, supersedes)).fetchone()["id"]
        if cite:
            self.conn.execute("insert into citations (revision_id, source_id, quote) values (%s,%s,'rule')", (rid, cite))
        return rid


def _rows(conn, item):
    return {r["version"]: r for r in conn.execute("select * from knowledge_revisions where item_id = %s", (item,))}


def test_backfill_basis(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        a, b, c = s.item(), s.item(), s.item()
        s.rev(a, 1, "confirmed")
        s.rev(b, 1, "proposed", cite=s.source("observation"))
        s.rev(c, 1, "proposed", cite=s.source("document"))
    migrate.apply(old_db)
    with old_db.connect() as conn:
        assert _rows(conn, a)[1]["basis"] == "documented"
        assert _rows(conn, b)[1]["basis"] == "observed"
        assert _rows(conn, c)[1]["basis"] == "inferred"


def test_backfill_pending_after_confirmed(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        s.rev(item, 2, "proposed", body="new", supersedes=v1)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert rows[2]["pending"] is True and rows[1]["pending"] is False
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [1]


def test_backfill_dispute_stays_current(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="same")
        s.rev(item, 2, "disputed", body="same", supersedes=v1)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert rows[2]["pending"] is False
        assert rows[2]["basis"] == "documented"  # the basis of the revision it supersedes
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [2]


def test_current_query_old_vs_new(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        s.rev(item, 2, "proposed", body="new", supersedes=v1)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        old = conn.execute("select distinct on (item_id) * from knowledge_revisions where item_id = %s "
                           "order by item_id, version desc", (item,)).fetchone()
        new = conn.execute("select * from knowledge_current where item_id = %s", (item,)).fetchone()
        assert (old["version"], new["version"]) == (2, 1)


def test_migration_reruns(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        s.rev(item, 2, "proposed", body="new", supersedes=v1)
    migrate.apply(old_db)
    sql = MIGRATION.read_text()
    with old_db.connect() as conn:
        before = conn.execute("select * from knowledge_revisions order by item_id, version").fetchall()
        conn.execute(sql)
        conn.execute(sql)
        assert conn.execute("select * from knowledge_revisions order by item_id, version").fetchall() == before


def test_artifact_kind_check_accepts_kb_check(old_db):
    migrate.apply(old_db)
    with old_db.connect() as conn:
        s = Seed(conn)
        conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s, 'kb_check', 'ACME-D1', 1)", (s.pid,))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s, 'bogus', 'ACME-D2', 2)", (s.pid,))


@pytest.mark.parametrize("status,basis,unresolved,planned_for,pending,label", [
    ("confirmed", "documented", True, None, False, "Unresolved"),
    ("confirmed", "documented", False, None, False, "Confirmed"),
    ("disputed", "inferred", False, None, False, "Disputed"),
    ("proposed", "inferred", False, None, False, "Assumption"),
    ("proposed", "observed", False, None, False, "Observation"),
    ("proposed", "documented", False, None, False, "Proposed"),
    ("proposed", "answered", False, None, False, "Proposed"),
    ("proposed", "inferred", False, "ACME-7", True, "Planned for ACME-7"),
    ("confirmed", "documented", False, "ACME-7", True, "Approved, planned for ACME-7"),
])
def test_knowledge_label(status, basis, unresolved, planned_for, pending, label):
    assert knowledge_label(status, basis, unresolved, planned_for=planned_for, pending=pending) == label


def test_planned_requires_pending(db):
    with db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, planned_for)
                            values (%s, 1, 't', 'b', 'proposed', %s, 'ACME-7')""", (item, s.uid))


def test_planned_flag_requires_planned_for(db):
    with db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("""insert into knowledge_revisions (item_id, version, title, body, status, author_id, pending, planned_flag)
                            values (%s, 1, 't', 'b', 'proposed', %s, true, 'new_flow')""", (item, s.uid))


def test_revision_carries_new_fields(db, svc, project):
    item = svc.propose_knowledge("ACME", "domain_rule", "Rule", "body", [])
    with db.connect() as conn:
        conn.execute("""update knowledge_revisions set basis = 'observed', decision_note = 'ok', decided_at = now(),
                        decided_by = author_id, planned_for = 'ACME-7', planned_when = 'flag x', planned_flag = 'x',
                        planned_removal = true, pending = true where item_id = %s""", (item.item_id,))
    rev = svc.knowledge_history(item.item_id)[0]
    assert (rev.basis, rev.pending, rev.decided_by, rev.decision_note) == ("observed", True, "tester", "ok")
    assert (rev.planned_for, rev.planned_when, rev.planned_flag, rev.planned_removal) == ("ACME-7", "flag x", "x", True)
    assert rev.decided_at is not None and rev.decision == "accepted"
    assert rev.session_key is None and rev.agent is None and rev.supersedes_version is None


# ---------------------------------------------------------------- Task 2: the revision state machine
from assay.errors import Conflict, Invalid  # noqa: E402
from assay.models import Citation  # noqa: E402


def _src(svc, kind="observation", text="Menu shows a New notebook button"):
    return svc.add_source("ACME", kind, "Notebooks page", text, "https://app.local/notebooks")


def _rule(svc, status="confirmed", cite=True, **kw):
    """An item at v2 (confirmed unless told otherwise)."""
    src = _src(svc)
    r1 = svc.propose_knowledge("ACME", "domain_rule", "Rule", "body", [Citation(src.id, "New notebook")] if cite else [], **kw)
    if status == "confirmed":
        return svc.revise_knowledge(r1.item_id, 1, status="confirmed")
    return r1


def _agent_run(svc):
    svc.open_session("ACME", "ACME-1", "A", "analysis")
    return svc.start_agent_run("ACME", "explorer", "ACME-1", None, "ACME-1", None)


def test_agent_revision_of_confirmed_rule_is_pending(svc, project):
    v2 = _rule(svc)
    run = _agent_run(svc)
    v3 = svc.revise_knowledge(v2.item_id, 2, body="new body", agent_run_id=run.id)
    assert (v3.version, v3.pending, v3.status) == (3, True, "proposed")
    assert [(k.version, k.pending) for k in svc.list_knowledge("ACME")] == [(2, False)]
    props = svc.open_proposals(v2.item_id)
    assert [p.version for p in props] == [3] and props[0].supersedes_version == 2


def test_main_revision_of_confirmed_rule_is_pending_too(svc, project):
    v2 = _rule(svc)
    v3 = svc.revise_knowledge(v2.item_id, 2, body="new body")
    assert v3.pending and v3.status == "proposed"
    assert svc.list_knowledge("ACME")[0].version == 2


def test_ui_confirmed_edit_applies_directly(svc, project):
    v2 = _rule(svc)
    v3 = svc.revise_knowledge(v2.item_id, 2, body="x", status="confirmed")
    assert not v3.pending and v3.status == "confirmed" and v3.decided_by == "tester" and v3.decided_at
    assert svc.list_knowledge("ACME")[0].version == 3


def _pending_v3(svc):
    v2 = _rule(svc)
    return v2, svc.revise_knowledge(v2.item_id, 2, body="new body")


def test_accept_supersedes_both(svc, project):
    v2, v3 = _pending_v3(svc)
    v4 = svc.accept_proposal(v2.item_id, 3, note="ok")
    assert (v4.version, v4.status, v4.pending, v4.body) == (4, "confirmed", False, "new body")
    assert svc.list_knowledge("ACME")[0].version == 4
    h = {r.version: r for r in svc.knowledge_history(v2.item_id)}
    assert h[3].decided_by == "tester" and h[3].decided_at and h[3].decision_note == "ok" and h[3].decision == "accepted"
    assert h[4].supersedes_version == 3
    assert svc.open_proposals(v2.item_id) == []


def test_reject_marks_disputed_with_reason(svc, project):
    v2, v3 = _pending_v3(svc)
    with pytest.raises(Invalid):
        svc.reject_proposal(v2.item_id, 3, reason="  ")
    r = svc.reject_proposal(v2.item_id, 3, reason="doc says otherwise")
    assert (r.status, r.decision, r.decision_note) == ("disputed", "rejected", "doc says otherwise")
    assert svc.list_knowledge("ACME")[0].version == 2
    assert svc.open_proposals(v2.item_id) == []


def test_second_proposal_goes_stale(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="one")
    svc.revise_knowledge(v2.item_id, 2, body="two")
    svc.accept_proposal(v2.item_id, 3)
    with pytest.raises(Conflict) as e:
        svc.accept_proposal(v2.item_id, 4)
    assert "based on v2" in str(e.value) and "current is v5" in str(e.value)
    assert svc.reject_proposal(v2.item_id, 4, reason="superseded").status == "disputed"


def test_accept_or_reject_non_pending_invalid(svc, project):
    v2, v3 = _pending_v3(svc)
    with pytest.raises(Invalid):
        svc.accept_proposal(v2.item_id, 2)
    with pytest.raises(Invalid):
        svc.reject_proposal(v2.item_id, 2, reason="x")
    svc.accept_proposal(v2.item_id, 3)
    with pytest.raises(Invalid):  # already decided
        svc.accept_proposal(v2.item_id, 3)
    with pytest.raises(Invalid):
        svc.reject_proposal(v2.item_id, 3, reason="x")


def test_basis_derived_from_citations(svc, project):
    def basis_for(kind, **kw):
        cites = []
        if kind:
            s = _src(svc, kind, text="The rule is stated here.")
            cites = [Citation(s.id, "rule is stated")]
        return svc.propose_knowledge("ACME", "domain_rule", "R", "b", cites, **kw).basis
    assert basis_for("interview_answer") == "answered"
    assert basis_for("document") == "documented"
    assert basis_for("observation") == "observed"
    assert basis_for(None) == "inferred"
    assert basis_for("document", basis="inferred") == "inferred"
    with pytest.raises(Invalid):  # a basis may not claim more than the citations support
        basis_for("observation", basis="documented")
    with pytest.raises(Invalid):
        basis_for(None, basis="guess")


def test_propose_with_session_and_derived_from(svc, project):
    sess = svc.open_session("ACME", "ACME-7", "A", "analysis")
    art, _ = svc.save_artifact("ACME", session=sess.key, kind="analysis", title="A", body_md="x")
    rev = svc.propose_knowledge("ACME", "domain_rule", "R", "b", [], session=sess.key, derived_from=[f"artifact:{art.key}"])
    assert rev.session_key == sess.key
    refs = svc.refs_from("knowledge", rev.item_id)
    assert [(r["rel"], r["to_kind"]) for r in refs] == [("derived_from", "artifact")]
    r2 = svc.revise_knowledge(rev.item_id, 1, body="c", session=sess.key, derived_from=[f"artifact:{art.key}"])
    assert r2.session_key == sess.key


def test_cli_accept_reject_proposals(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    body = tmp_path / "b.md"
    body.write_text("one", encoding="utf-8")
    rev = run_cli("kb", "propose", "--project", "ACME", "--type", "domain_rule", "--title", "R",
                  "--body-file", body, "--basis", "inferred")["revision"]
    assert rev["basis"] == "inferred"
    run_cli("kb", "propose", "--project", "ACME", "--type", "domain_rule", "--title", "R2",
            "--body-file", body, "--basis", "documented", ok=False)  # nothing cited backs "documented"
    item = rev["item_id"]
    run_cli("kb", "confirm", item, "--base-version", 1)
    body.write_text("two", encoding="utf-8")
    run_cli("kb", "revise", item, "--base-version", 2, "--body-file", body)
    body.write_text("three", encoding="utf-8")
    run_cli("kb", "revise", item, "--base-version", 2, "--body-file", body)
    props = run_cli("kb", "proposals", item)["proposals"]
    assert [p["version"] for p in props] == [3, 4]
    acc = run_cli("kb", "accept", item, "--version", 3, "--note", "ok")["revision"]
    assert acc["version"] == 5 and acc["status"] == "confirmed"
    run_cli("kb", "reject", item, "--version", 4, "--reason", "stale")
    assert run_cli("kb", "proposals", item)["proposals"] == []
    run_cli("kb", "accept", item, "--version", 4, ok=False)


def test_planned_lifecycle(svc, project):
    v2 = _rule(svc)
    v3 = svc.revise_knowledge(v2.item_id, 2, body="planned body", planned_for="ACME-12", planned_when="flag x",
                              planned_flag="new_ui")
    assert v3.pending and v3.planned_for == "ACME-12" and v3.planned_flag == "new_ui" and v3.planned_when == "flag x"
    assert svc.list_knowledge("ACME")[0].version == 2
    with pytest.raises(Invalid) as e:
        svc.accept_proposal(v2.item_id, 3)
    assert "planned for ACME-12" in str(e.value)
    a = svc.accept_proposal(v2.item_id, 3, planned=True)
    assert a.version == 3 and a.status == "confirmed" and a.pending and a.decided_at
    assert svc.list_knowledge("ACME")[0].version == 2
    act = svc.activate_planned(v2.item_id, 3, note="shipped")
    assert (act.version, act.status, act.pending, act.body) == (4, "confirmed", False, "planned body")
    assert svc.list_knowledge("ACME")[0].version == 4


def test_planned_flag_needs_planned_for(svc, project):
    v2 = _rule(svc)
    with pytest.raises(Invalid):
        svc.revise_knowledge(v2.item_id, 2, body="x", planned_flag="f")


def test_planned_revision_pending_even_when_current_not_confirmed(svc, project):
    v1 = _rule(svc, status="proposed")
    v2 = svc.revise_knowledge(v1.item_id, 1, body="x", planned_for="ACME-12")
    assert v2.pending
    assert svc.list_knowledge("ACME")[0].version == 1


def test_planned_removal_activates_as_disputed(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, planned_for="ACME-12", planned_removal=True)
    svc.accept_proposal(v2.item_id, 3, planned=True)
    act = svc.activate_planned(v2.item_id, 3)
    assert act.status == "disputed" and not act.pending and act.decision_note == "retired by ACME-12"


def test_two_planned_changes_one_goes_stale(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="a", planned_for="ACME-12")
    svc.revise_knowledge(v2.item_id, 2, body="b", planned_for="ACME-13")
    svc.accept_proposal(v2.item_id, 3, planned=True)
    svc.accept_proposal(v2.item_id, 4, planned=True)
    svc.activate_planned(v2.item_id, 3)
    with pytest.raises(Conflict):
        svc.activate_planned(v2.item_id, 4)


def test_activate_unapproved_planned_invalid(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="a", planned_for="ACME-12")
    with pytest.raises(Invalid):
        svc.activate_planned(v2.item_id, 3)
    v4 = svc.revise_knowledge(v2.item_id, 2, body="b")
    with pytest.raises(Invalid):  # pending but not planned
        svc.activate_planned(v2.item_id, v4.version)


# ---------------------------------------------------------------- Task 3: current knowledge everywhere
from assay.ui import queries  # noqa: E402


def test_pending_proposal_invisible_as_current(svc, project):
    area = svc.propose_area("ACME", "Notebooks")
    v2 = _rule(svc, area=area.key)
    run = _agent_run(svc)
    v3 = svc.revise_knowledge(v2.item_id, 2, body="zorblax body", agent_run_id=run.id)
    assert v3.pending
    assert [k.version for k in svc.list_knowledge("ACME", status="confirmed")] == [2]
    assert svc.list_knowledge("ACME", status="proposed") == []
    kinds = {h.kind for h in svc.search("ACME", "body")}
    assert "knowledge" in kinds
    assert not [h for h in svc.search("ACME", "zorblax") if h.kind == "knowledge"]
    listed = queries.knowledge_list(svc, "ACME")
    assert [k["version"] for k in listed["knowledge"]] == [2]
    assert listed["counts"]["confirmed"] == 1 and listed["counts"]["proposed"] == 0
    assert queries.knowledge_detail(svc, str(v2.item_id))["item"]["version"] == 2
    assert svc.get_session("ACME-1").waiting["proposed_knowledge"] == 1
    props = queries.session_page(svc, "ACME-1")["proposals"]
    assert [(p["version"], p["pending"]) for p in props] == [(3, True)]
    # the area review reads current: nothing proposed, nothing blocked
    r = svc.review_area(area.key)
    assert r["knowledge"] == {} and r["blocked"] == []
    svc.reject_proposal(v2.item_id, 3, reason="no")
    assert svc.get_session("ACME-1").waiting["proposed_knowledge"] == 0
    assert queries.session_page(svc, "ACME-1")["proposals"] == []


def _planned(svc, story="ACME-12"):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="planned body", planned_for=story)
    svc.accept_proposal(v2.item_id, 3, planned=True)
    return v2


def test_planned_overlay_only_in_story_session(svc, project):
    v2 = _planned(svc)
    assert [(k.version, k.body) for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [(3, "planned body")]
    assert [k.version for k in svc.list_knowledge("ACME")] == [2]
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-13")] == [2]
    assert [k.version for k in svc.list_knowledge("ACME", status="confirmed", for_story="ACME-12")] == [3]
    # a planned revision that is not approved yet, or was activated, is not overlaid
    svc.activate_planned(v2.item_id, 3)
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [4]


def test_planned_overlay_goes_stale_when_current_moves(svc, project):
    v2 = _planned(svc)
    svc.revise_knowledge(v2.item_id, 2, body="other", status="confirmed")  # v4 current; planned v3 is stale
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [4]


def test_unapproved_planned_not_overlaid(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="planned body", planned_for="ACME-12")
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [2]


def test_review_context_uses_overlay_in_story_session(svc, project):
    area = svc.propose_area("ACME", "Notebooks")
    r1 = svc.propose_knowledge("ACME", "domain_rule", "Rule", "body", [], area=area.key)  # current v1, proposed
    svc.revise_knowledge(r1.item_id, 1, body="planned body", planned_for="ACME-12")
    svc.accept_proposal(r1.item_id, 2, planned=True)
    s12 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    s13 = svc.open_session("ACME", "ACME-13", "A", "analysis")
    # in ACME-12 the approved planned rule is what the reviewer sees: confirmed, nothing waiting
    assert svc.review_area(area.key, session=s12.key)["knowledge"] == {}
    # the revision it displays instead of v1 is the planned v2, confirmed
    shown = svc.list_knowledge("ACME", area=area.key, for_story=svc.get_session(s12.key).subject_ref)
    assert [(k.version, k.status, k.body) for k in shown] == [(2, "confirmed", "planned body")]
    assert [(k.version, k.status) for k in svc.list_knowledge("ACME", area=area.key,
                                                              for_story=svc.get_session(s13.key).subject_ref)] == [(1, "proposed")]
    seen = svc.review_area(area.key, session=s13.key)["knowledge"]
    assert [i["version"] for i in seen["domain_rule"]] == [1]
    assert [i["version"] for i in svc.review_area(area.key)["knowledge"]["domain_rule"]] == [1]


def test_bulk_confirm_with_a_pending_revision_beside_the_proposed(svc, project):
    area = svc.propose_area("ACME", "Notebooks")
    r1 = svc.propose_knowledge("ACME", "domain_rule", "Rule", "body", [], area=area.key)
    svc.revise_knowledge(r1.item_id, 1, body="later", planned_for="ACME-12")  # pending v2
    out = svc.confirm_area_review(area.key, 1)
    assert out["confirmed"] == [str(r1.item_id)]
    assert [k.version for k in svc.list_knowledge("ACME")] == [3]


def test_cli_kb_list_for_story(run_cli, svc, project):
    _planned(svc)
    assert [k["version"] for k in run_cli("kb", "list", "--project", "ACME", "--for-story", "ACME-12")["knowledge"]] == [3]
    assert [k["version"] for k in run_cli("kb", "list", "--project", "ACME")["knowledge"]] == [2]


# ---------------------------------------------------------------- Fix round 1
def test_ref_preview_current_ignores_pending(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="later")  # pending v3
    p = queries.ref_preview(svc, "knowledge", v2.item_id, version=2)
    assert (p["current_version"], p["newer_exists"]) == (2, False)
    assert queries.ref_preview(svc, "knowledge", v2.item_id)["version"] == 2


def test_planned_removal_drops_item_from_story_view(svc, project):
    area = svc.propose_area("ACME", "Notebooks")
    v2 = _rule(svc, area=area.key)
    svc.revise_knowledge(v2.item_id, 2, planned_for="ACME-12", planned_removal=True)
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [2]  # not approved yet
    svc.accept_proposal(v2.item_id, 3, planned=True)
    assert svc.list_knowledge("ACME", for_story="ACME-12") == []
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-13")] == [2]
    assert [k.version for k in svc.list_knowledge("ACME")] == [2]
    s12 = svc.open_session("ACME", "ACME-12", "A", "analysis")
    svc.review_area(area.key, session=s12.key)  # the overlay applies there too, without error


def test_session_proposals_carry_pending_and_based_on(svc, project):
    v2 = _rule(svc)
    run = _agent_run(svc)
    svc.revise_knowledge(v2.item_id, 2, body="new", agent_run_id=run.id)
    (p,) = queries.session_page(svc, "ACME-1")["proposals"]
    assert p["pending"] is True and p["based_on_version"] == 2 and p["base_version"] is None


def test_basis_change_on_confirmed_rule_is_pending(svc, project):
    v2 = _rule(svc)
    assert v2.basis == "observed"
    v3 = svc.revise_knowledge(v2.item_id, 2, basis="inferred")
    assert v3.pending and v3.status == "proposed" and v3.basis == "inferred"
    assert [k.version for k in svc.list_knowledge("ACME")] == [2]


def test_area_only_revision_does_not_stale_a_proposal(svc, project):
    area = svc.propose_area("ACME", "Notebooks")
    v2, v3 = _pending_v3(svc)
    v4 = svc.revise_knowledge(v2.item_id, 2, area=area.key)
    assert not v4.pending and v4.version == 4
    out = svc.accept_proposal(v2.item_id, 3)
    assert (out.version, out.body, out.status) == (5, "new body", "confirmed")


def test_content_change_stales_a_proposal(svc, project):
    v2, v3 = _pending_v3(svc)
    svc.revise_knowledge(v2.item_id, 2, body="user edit", status="confirmed")
    with pytest.raises(Conflict):
        svc.accept_proposal(v2.item_id, 3)


def test_planned_overlay_survives_area_only_revision(svc, project):
    area = svc.propose_area("ACME", "Notebooks")
    v2 = _planned(svc)
    svc.revise_knowledge(v2.item_id, 2, area=area.key)  # v4, same content
    assert [(k.version, k.body) for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [(3, "planned body")]
    assert svc.activate_planned(v2.item_id, 3).body == "planned body"


def test_reject_withdraws_approved_planned(svc, project):
    v2 = _planned(svc)
    with pytest.raises(Invalid):
        svc.reject_proposal(v2.item_id, 3, reason=" ")
    r = svc.reject_proposal(v2.item_id, 3, reason="story dropped")
    assert (r.status, r.decision) == ("disputed", "rejected")
    assert r.decision_note.startswith("approved as planned by tester at ")
    assert r.decision_note.endswith("; withdrawn by tester: story dropped")
    assert [k.version for k in svc.list_knowledge("ACME", for_story="ACME-12")] == [2]
    with pytest.raises(Invalid):
        svc.activate_planned(v2.item_id, 3)
    with pytest.raises(Invalid):  # a decided plain proposal still cannot be rejected again
        svc.reject_proposal(v2.item_id, 3, reason="again")


def test_activated_planned_cannot_be_withdrawn_or_reactivated(svc, project):
    v2 = _planned(svc)
    svc.activate_planned(v2.item_id, 3)
    with pytest.raises(Invalid):
        svc.reject_proposal(v2.item_id, 3, reason="late")
    with pytest.raises(Invalid):
        svc.activate_planned(v2.item_id, 3)


def test_backfill_proposed_before_a_later_confirmed_is_not_pending(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        v2 = s.rev(item, 2, "proposed", body="mid", supersedes=v1)
        s.rev(item, 3, "confirmed", body="new", supersedes=v2)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert [rows[v]["pending"] for v in (1, 2, 3)] == [False, False, False]
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [3]


def test_backfill_two_proposed_after_confirmed_are_both_pending(old_db):
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="old")
        v2 = s.rev(item, 2, "proposed", body="one", supersedes=v1)
        s.rev(item, 3, "proposed", body="two", supersedes=v2)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert [rows[v]["pending"] for v in (1, 2, 3)] == [False, True, True]
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [1]


# ---------------------------------------------------------------- final review fixes

def test_revision_of_disputed_rule_is_pending(svc, project):
    v2 = _rule(svc)
    v3 = svc.revise_knowledge(v2.item_id, 2, status="disputed")
    run = _agent_run(svc)
    v4 = svc.revise_knowledge(v2.item_id, 3, body="agent says otherwise", agent_run_id=run.id)
    assert (v4.pending, v4.status) == (True, "proposed")
    assert [(k.version, k.status) for k in svc.list_knowledge("ACME")] == [(3, "disputed")]
    v5 = svc.accept_proposal(v2.item_id, 4)
    assert [(k.version, k.status, k.body) for k in svc.list_knowledge("ACME")] == [
        (5, "confirmed", "agent says otherwise")]
    assert v3.status == "disputed" and v5.version == 5


def test_ui_confirmed_edit_of_disputed_rule_applies_directly(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, status="disputed")
    v4 = svc.revise_knowledge(v2.item_id, 3, body="user wording", status="confirmed")
    assert not v4.pending and svc.list_knowledge("ACME")[0].version == 4


def test_explicit_basis_needs_supporting_citation(svc, project):
    doc = _src(svc, "document", text="The rule is stated here.")
    ans = _src(svc, "interview_answer", text="The expert said so.")
    with pytest.raises(Invalid, match="interview answer"):
        svc.propose_knowledge("ACME", "domain_rule", "R", "b", [Citation(doc.id, "rule is stated")], basis="answered")
    with pytest.raises(Invalid, match="observation"):
        svc.propose_knowledge("ACME", "domain_rule", "R", "b", [], basis="observed")
    assert svc.propose_knowledge("ACME", "domain_rule", "R", "b", [], basis="inferred").basis == "inferred"
    r = svc.propose_knowledge("ACME", "domain_rule", "R", "b", [Citation(ans.id, "expert said")], basis="answered")
    with pytest.raises(Invalid, match="document"):  # revise checks it against the citations it keeps
        svc.revise_knowledge(r.item_id, 1, basis="documented")
    assert svc.revise_knowledge(r.item_id, 1, basis="documented",
                                citations=[Citation(doc.id, "rule is stated")]).basis == "documented"


def test_withdrawn_planned_keeps_who_approved_it(svc, project):
    v2 = _rule(svc)
    svc.revise_knowledge(v2.item_id, 2, body="planned body", planned_for="ACME-12")
    svc.accept_proposal(v2.item_id, 3, note="go", planned=True)
    svc.reject_proposal(v2.item_id, 3, reason="story dropped")
    h = {r.version: r for r in svc.knowledge_history(v2.item_id)}
    assert "approved as planned by tester at " in h[3].decision_note
    assert ": go; withdrawn by tester: story dropped" in h[3].decision_note


def test_confirm_many_locks_items_in_id_order(svc, project, monkeypatch):
    a, b = _rule(svc), _rule(svc)
    svc.revise_knowledge(a.item_id, 2, body="a2")
    svc.revise_knowledge(b.item_id, 2, body="b2")
    calls = []
    real = type(svc)._lock_items

    def spy(self, conn, ids):
        locked = real(self, conn, ids)
        calls.append(locked)
        return locked
    monkeypatch.setattr(type(svc), "_lock_items", spy)
    pairs = sorted([(str(a.item_id), 3), (str(b.item_id), 3)], reverse=True)
    svc.confirm_many("ACME", pairs)
    assert calls == [sorted([a.item_id, b.item_id])]


def test_backfill_restated_confirmed_then_edit(old_db):
    """v1 confirmed, v2 proposed with the same text (a status-only change), v3 proposed with new text: v3 is a legacy
    content change after the confirmed rule, so it waits (pending); v2 changed nothing and stays current, so v3 is
    based on the current revision and can be accepted."""
    with old_db.connect() as conn:
        s = Seed(conn)
        item = s.item()
        v1 = s.rev(item, 1, "confirmed", body="same")
        v2 = s.rev(item, 2, "proposed", body="same", supersedes=v1)
        s.rev(item, 3, "proposed", body="new", supersedes=v2)
    migrate.apply(old_db)
    with old_db.connect() as conn:
        rows = _rows(conn, item)
        assert [rows[v]["pending"] for v in (1, 2, 3)] == [False, False, True]
        assert [r["version"] for r in conn.execute("select * from knowledge_current where item_id = %s", (item,))] == [2]
        before = conn.execute("select * from knowledge_revisions order by item_id, version").fetchall()
        conn.execute(MIGRATION.read_text())
        assert conn.execute("select * from knowledge_revisions order by item_id, version").fetchall() == before
