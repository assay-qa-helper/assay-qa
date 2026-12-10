"""Pair marks (0033): a flag on a pair of knowledge items or tests for a human to resolve."""
from __future__ import annotations

import pytest

from assay import hooks
from assay.errors import Invalid
from assay.models import RefTarget, Step

RULE = "A notebook title may not be longer than 80 characters and may not be empty when saving a notebook"
QUOTED = "A says 'Title length' and B says 'Title limit'"
SUB = {"agent_id": "a1", "agent_type": "general-purpose"}


def _item(svc, title, body=RULE):
    r = svc.propose_knowledge("ACME", "domain_rule", title, body, [])
    return svc.revise_knowledge(r.item_id, 1, status="confirmed")


def _pair(svc):
    return _item(svc, "Title length"), _item(svc, "Title limit", RULE + " today")


def _record(svc, db, a, b, **kw):
    kw.setdefault("origin", "kb_check")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        return svc._record_pair_mark(conn, pid, "knowledge", a, b, **kw)


def _rows(db):
    with db.connect() as conn:
        return conn.execute("select * from pair_marks order by created_at").fetchall()


def test_one_row_per_pair_in_either_order(svc, db, project):
    a, b = _pair(svc)
    assert _record(svc, db, a.item_id, b.item_id, score=0.9, method="trgm") is True
    assert _record(svc, db, b.item_id, a.item_id) is False
    rows = _rows(db)
    assert len(rows) == 1 and rows[0]["a_id"] < rows[0]["b_id"]
    assert rows[0]["label"] == "possible_duplicate" and rows[0]["status"] == "open"
    assert rows[0]["origin"] == "kb_check" and rows[0]["created_by"] == svc.actor.id


def test_dismissed_pair_not_recorded_again(svc, db, project):
    a, b = _pair(svc)
    _record(svc, db, a.item_id, b.item_id)
    mark = svc.list_pair_marks("ACME")[0]
    svc.dismiss_pair_mark(mark["id"], "not the same rule")
    assert _record(svc, db, a.item_id, b.item_id) is False
    assert svc.list_pair_marks("ACME") == []
    assert [m["status"] for m in svc.list_pair_marks("ACME", status="dismissed")] == ["dismissed"]
    assert len(_rows(db)) == 1


def test_duplicates_ref_suppresses_mark(svc, db, project):
    a, b = _pair(svc)
    svc.add_ref("ACME", RefTarget("knowledge", str(a.item_id)), "duplicates", RefTarget("knowledge", str(b.item_id)))
    assert _record(svc, db, b.item_id, a.item_id) is False
    assert _rows(db) == []


def test_relabel_needs_reason(svc, db, project):
    a, b = _pair(svc)
    _record(svc, db, a.item_id, b.item_id)
    mid = svc.list_pair_marks("ACME")[0]["id"]
    for bad in (None, "", "   "):
        with pytest.raises(Invalid, match="reason"):
            svc.relabel_pair_mark(mid, bad)
    out = svc.relabel_pair_mark(mid, QUOTED)
    assert out["label"] == "possible_contradiction" and out["reason"] == QUOTED
    row = _rows(db)[0]
    assert row["relabelled_by"] == svc.actor.id and row["relabelled_at"] is not None
    assert row["status"] == "open"


def test_relabel_reason_must_quote_both_items(svc, db, project):
    a, b = _pair(svc)
    _record(svc, db, a.item_id, b.item_id)
    mid = svc.list_pair_marks("ACME")[0]["id"]
    bad = [
        "they conflict",                                             # no quotes
        "A says 'Title length'",                                     # one passage
        "A says 'Title length' and B says 'invented words here'",    # not in either item
        "A says 'Title length' and B says 'title limit'",            # case differs
    ]
    for reason in bad:
        with pytest.raises(Invalid, match="quot|verbatim|found"):
            svc.relabel_pair_mark(mid, reason)
    # both passages from the same item only: refused, names the missing side
    with pytest.raises(Invalid, match="both|each"):
        svc.relabel_pair_mark(mid, "A says 'Title length' and again 'Title length'")
    assert svc.show_pair_mark(mid)["label"] == "possible_duplicate"
    # whitespace collapses; double and typographic quotes are accepted
    out = svc.relabel_pair_mark(mid, 'A says \u201cTitle   length\u201d; B says "Title\nlimit"')
    assert out["label"] == "possible_contradiction"


def test_relabel_quotes_tests_title_and_steps(svc, db, project):
    t1 = svc.draft_test("ACME", "Pay one", "", [Step("Press the pay button", "Order is paid")], story_ref="ACME-1")
    t2 = svc.draft_test("ACME", "Pay two", "", [Step("Press the pay button", "Order stays open")], story_ref="ACME-1")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        ids = {r["key"]: r["id"] for r in conn.execute("select id, key from tests")}
        svc._record_pair_mark(conn, pid, "test", ids[t1.key], ids[t2.key], origin="user")
    mid = svc.list_pair_marks("ACME", kind="test")[0]["id"]
    with pytest.raises(Invalid, match="both|each"):
        svc.relabel_pair_mark(mid, "'Order is paid' and 'Pay one'")
    out = svc.relabel_pair_mark(mid, "'Order is paid' versus 'Order stays open'")
    assert out["label"] == "possible_contradiction"


def test_relabel_records_agent_run(svc, db, project):
    a, b = _pair(svc)
    _record(svc, db, a.item_id, b.item_id)
    mid = svc.list_pair_marks("ACME")[0]["id"]
    sess = svc.open_session("ACME", "ACME-12", "A", "analysis")
    agent = svc.start_agent_run("ACME", "explorer", "ACME-12", "story", sess.key, None)
    svc.relabel_pair_mark(mid, QUOTED, agent_run_id=str(agent.id))
    row = _rows(db)[0]
    assert row["agent_run_id"] == agent.id
    with db.connect() as conn:
        assert row["session_id"] == conn.execute("select id from sessions where key = %s", (sess.key,)).fetchone()["id"]


def test_dismiss_close_only_open(svc, db, project):
    a, b = _pair(svc)
    c = _item(svc, "Title cap", RULE + " always")
    _record(svc, db, a.item_id, b.item_id)
    _record(svc, db, a.item_id, c.item_id)
    m1, m2 = (m["id"] for m in svc.list_pair_marks("ACME"))
    assert svc.dismiss_pair_mark(m1, "different")["status"] == "dismissed"
    assert svc.close_pair_mark(m2, "fixed by hand")["status"] == "closed"
    for fn in (svc.dismiss_pair_mark, svc.close_pair_mark):
        for m in (m1, m2):
            with pytest.raises(Invalid, match="not open"):
                fn(m, "again")
    with pytest.raises(Invalid, match="note"):
        svc.dismiss_pair_mark(m1, " ")
    done = svc.show_pair_mark(m2)
    assert done["decision_note"] == "fixed by hand" and done["a_title"] and done["b_title"]


def test_add_validates_and_records_user_mark(svc, db, project):
    a, b = _pair(svc)
    out = svc.add_pair_mark("ACME", "knowledge", str(b.item_id), str(a.item_id), "looks the same")
    assert out["origin"] == "user" and out["reason"] == "looks the same" and out["label"] == "possible_duplicate"
    assert {out["a_title"], out["b_title"]} == {"Title length", "Title limit"}
    with pytest.raises(Invalid, match="already"):
        svc.add_pair_mark("ACME", "knowledge", str(a.item_id), str(b.item_id), "again")
    with pytest.raises(Invalid, match="itself"):
        svc.add_pair_mark("ACME", "knowledge", str(a.item_id), str(a.item_id), "x")


def test_retire_closes_open_marks(svc, db, project):
    a, b = _pair(svc)
    c = _item(svc, "Title cap", RULE + " always")
    _record(svc, db, a.item_id, b.item_id)
    _record(svc, db, a.item_id, c.item_id)
    _record(svc, db, b.item_id, c.item_id)
    out = svc.retire_knowledge(a.item_id, str(b.item_id), "same rule")
    assert out["closed_marks"] == 2
    closed = svc.list_pair_marks("ACME", status="closed")
    assert len(closed) == 2 and all(m["decision_note"] == "item retired" for m in closed)
    assert len(svc.list_pair_marks("ACME")) == 1


def test_item_read_shows_open_marks(svc, db, project):
    a, b = _pair(svc)
    _record(svc, db, a.item_id, b.item_id, score=0.8)
    mid = svc.list_pair_marks("ACME")[0]["id"]
    svc.relabel_pair_mark(mid, QUOTED)
    [ra] = [r for r in svc.list_knowledge("ACME") if r.item_id == a.item_id]
    assert ra.open_marks == [{"id": mid, "label": "possible_contradiction", "other": str(b.item_id),
                              "reason": QUOTED}]
    assert ra.to_dict()["open_marks"][0]["other"] == str(b.item_id)
    assert svc.knowledge_history(b.item_id)[-1].open_marks[0]["other"] == str(a.item_id)
    svc.dismiss_pair_mark(mid, "fine")
    assert [r for r in svc.list_knowledge("ACME") if r.item_id == a.item_id][0].open_marks == []

    t1 = svc.draft_test("ACME", "Pay one", "", [Step("Pay", "Paid")], story_ref="ACME-1")
    t2 = svc.draft_test("ACME", "Pay two", "", [Step("Pay", "Paid")], story_ref="ACME-1")
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        ids = {r["key"]: r["id"] for r in conn.execute("select id, key from tests")}
        assert svc._record_pair_mark(conn, pid, "test", ids[t1.key], ids[t2.key], origin="user")
    got = svc.get_test(t1.key)
    assert [m["other"] for m in got.open_marks] == [str(ids[t2.key])]
    assert svc.list_pair_marks("ACME", kind="test")[0]["a_title"] in ("Pay one", "Pay two")
    assert svc.list_pair_marks("ACME", kind="knowledge") == []


def test_gates_deny_mark_dismiss_close(project):
    policy = hooks.load_policy()

    def decide(cmd):
        return hooks.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": cmd}, **SUB}, policy, lambda: None)

    for cmd in ("assay mark dismiss M1 --note x", "assay mark close M1 --note x", "assay mark add knowledge A B --note x"):
        assert not decide(cmd).allow, cmd
    for cmd in ("assay mark relabel M1 --contradiction --reason x", "assay mark list", "assay mark show M1"):
        assert decide(cmd).allow, cmd


def test_cli_roundtrip(svc, db, project, run_cli):
    a, b = _pair(svc)
    _record(svc, db, a.item_id, b.item_id)
    listed = run_cli("mark", "list", "--project", "ACME")["marks"]
    assert len(listed) == 1
    mid = listed[0]["id"]
    assert run_cli("mark", "show", mid)["mark"]["id"] == mid
    out = run_cli("mark", "relabel", mid, "--contradiction", "--reason", QUOTED)
    assert out["mark"]["label"] == "possible_contradiction"
    assert run_cli("mark", "list", "--project", "ACME", "--label", "possible_duplicate")["marks"] == []
    assert run_cli("mark", "dismiss", mid, "--note", "fine")["mark"]["status"] == "dismissed"
    assert run_cli("mark", "list", "--project", "ACME", "--status", "dismissed")["marks"][0]["id"] == mid
    c = _item(svc, "Title cap", RULE + " always")
    added = run_cli("mark", "add", "knowledge", str(a.item_id), str(c.item_id), "--project", "ACME", "--note", "alike")
    assert added["mark"]["origin"] == "user"


# ---------------------------------------------------------------- 6.0 fix wave

def test_contradiction_mark_without_reason_is_refused_by_the_database(svc, db, project):
    import psycopg

    a, b = _pair(svc)
    lo, hi = sorted((a.item_id, b.item_id))
    with db.connect() as conn:
        pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
        uid = conn.execute("select id from users limit 1").fetchone()["id"]
        for reason in (None, "  "):
            with pytest.raises(psycopg.errors.CheckViolation):
                with conn.transaction():
                    conn.execute("""insert into pair_marks (project_id, subject_kind, a_id, b_id, label, reason, origin,
                                    created_by) values (%s, 'knowledge', %s, %s, 'possible_contradiction', %s, 'user', %s)""",
                                 (pid, lo, hi, reason, uid))


def test_no_mark_on_a_retired_knowledge_item(svc, db, project):
    a, b = _pair(svc)
    svc.retire_knowledge(b.item_id, None, "obsolete")
    assert _record(svc, db, a.item_id, b.item_id) is False
    assert _rows(db) == []
    with pytest.raises(Invalid, match="retired"):
        svc.add_pair_mark("ACME", "knowledge", str(a.item_id), str(b.item_id), "look alike")
