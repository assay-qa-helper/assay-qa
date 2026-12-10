"""Bundle import, step 3: apply the plan, one transaction per target project; decisions; idempotent re-imports."""
from __future__ import annotations

import json

import psycopg
import pytest

from assay.bundle import importer, merge_apply
from assay.bundle.restore import restore
from assay.errors import Invalid, NotFound
from assay.storage import registry
from tests.test_merge_plan import (_insert, _mk, _no_leftover_schemas, _pid, _plan, _public_digest,  # noqa: F401
                                   make_bundle, svc_b)
from tests.test_merge_plan_knowledge import _file, _item, _pid_of, _question, _rev, _test


def _sha(file):
    from assay.bundle.staging import _file_sha

    return _file_sha(file)


def _decisions(tmp_path, file, decisions, sha=None, name="decisions.json"):
    out = tmp_path / name
    out.write_text(json.dumps({"bundle_sha": sha or _sha(file), "decisions": decisions}), encoding="utf-8")
    return out


def _digest(db):
    with db.connect() as conn:
        return _public_digest(conn)


def _schemas(db):
    with db.connect() as conn:
        return [r["nspname"] for r in conn.execute(
            r"select nspname from pg_namespace where nspname like 'assay\_import\_%'")]


def _counts(db, pid) -> dict[str, int]:
    with db.connect() as conn:
        return {t: conn.execute(f"select count(*) n from ({registry.TABLES[t].project_sql}) s", {"pids": [pid]})
                .fetchone()["n"]
                for t in registry.restore_order() if registry.TABLES[t].scope == "project"
                and t not in ("evidence_blobs", "evidence_blob_chunks")}


def _project(result, src):
    return next(p for p in result["projects"] if p["src"] == src)


def _artifact(db, pid, kind):
    with db.connect() as conn:
        return conn.execute("""select a.key, v.title, v.body_md, v.data from artifacts a
                               join artifact_versions v on v.artifact_id = a.id
                               where a.project_id = %s and a.kind = %s order by a.seq""", (pid, kind)).fetchall()


# ---- apply and counts ------------------------------------------------------------------------------------------------


def test_apply_creates_and_counts_match_plan(db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    with svc_b.db.connect() as conn:
        src_pid = conn.execute("select id from projects where key = 'ACME'").fetchone()["id"]
    source = _counts(svc_b.db, src_pid)

    result = importer.import_bundle(svc, file, {"ACME": "new"}, dry_run=False, decisions_path=None)
    p = _project(result, "ACME")
    assert p["status"] == "applied" and p["dst"] == "ACME"
    pid = _pid(db, "ACME")
    after = _counts(db, pid)
    # every bundled row was created; the import adds its own artifact (one version), its imports row and an alias
    # per renumbered key (the populated rows carry keys that are not ACME-T1, ...)
    assert p["renumbered"]
    own = {"artifacts": 1, "artifact_versions": 1, "imports": 1, "key_aliases": len(p["renumbered"])}
    for t, n in source.items():
        assert after[t] == n + own.get(t, 0), t
        if t != "projects":
            assert p["tables"].get(t, {}).get("create", 0) == n, t
    assert p["counts"]["create"] == sum(source.values())
    with db.connect() as conn:
        imp = conn.execute("select * from imports where project_id = %s", (pid,)).fetchall()
        assert [(r["bundle_sha"], r["applied_by"], r["carried"]) for r in imp if r["bundle_sha"] == _sha(file)] == \
            [(_sha(file), svc.actor.id, False)]
        # the source's own import history came along, marked as carried (history, never "imported here")
        assert [r["carried"] for r in imp if r["bundle_sha"] != _sha(file)] == [True]
        # evidence bytes came from the bundle
        for r in conn.execute("select sha256 from evidence where project_id = %s", (pid,)).fetchall():
            assert conn.execute("select 1 from evidence_blobs where sha256 = %s", (r["sha256"],)).fetchone()
    applied = _artifact(db, pid, "import_applied")
    assert len(applied) == 1 and applied[0]["data"]["bundle_sha"] == _sha(file)
    assert _schemas(db) == []


def test_reimport_is_noop(db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path)
    _mk(svc, "WEBSHOP")
    first = importer.import_bundle(svc, file, {"ACME": "WEBSHOP"}, dry_run=False, decisions_path=None)
    assert _project(first, "ACME")["status"] == "applied"
    before = _digest(db)
    again = importer.import_bundle(svc, file, {"ACME": "WEBSHOP"}, dry_run=False, decisions_path=None)
    p = _project(again, "ACME")
    assert p["status"] == "already_imported" and p["already_imported_at"]
    assert _digest(db) == before

    # mapped to 'new' twice: the second run finds the project the first one created, and creates no other
    other = make_bundle(svc_b, tmp_path, key="BETA", name="beta.assay")
    assert _project(importer.import_bundle(svc, other, {"BETA": "new"}, False, None), "BETA")["status"] == "applied"
    before = _digest(db)
    p = _project(importer.import_bundle(svc, other, {"BETA": "new"}, False, None), "BETA")
    assert p["status"] == "already_imported" and p["dst"] == "BETA"
    assert p["detail"].startswith("mapping BETA=new ignored: already imported into BETA on ")
    assert _digest(db) == before


def _two_projects(svc_b, tmp_path):
    for key in ("ACME", "BETA"):
        _item(svc_b, _mk(svc_b, key), f"{key} rule", f"a rule only {key} has")
    return _file(svc_b, tmp_path, ["ACME", "BETA"], "two.assay")


def test_two_bundle_projects_into_one_target(db, svc, svc_b, tmp_path):
    file = _two_projects(svc_b, tmp_path)
    tgt = _mk(svc, "WEBSHOP")
    result = importer.import_bundle(svc, file, {"ACME": "WEBSHOP", "BETA": "WEBSHOP"}, False, None)
    assert [(p["src"], p["status"], p["dst"]) for p in result["projects"]] == [
        ("ACME", "applied", "WEBSHOP"), ("BETA", "applied", "WEBSHOP")]
    with db.connect() as conn:
        titles = {r["title"] for r in conn.execute(
            "select r.title from knowledge_revisions r join knowledge_items i on i.id = r.item_id "
            "where i.project_id = %s", (tgt,))}
        assert titles == {"ACME rule", "BETA rule"}
        assert conn.execute("select count(*) n from imports where project_id = %s and not carried",
                            (tgt,)).fetchone()["n"] == 2
    before = _digest(db)
    again = importer.import_bundle(svc, file, {"ACME": "WEBSHOP", "BETA": "WEBSHOP"}, False, None)
    assert [p["status"] for p in again["projects"]] == ["already_imported", "already_imported"]
    assert _digest(db) == before


def test_carried_import_history_never_counts_as_imported(db, svc, svc_b, tmp_path):
    """An imports row that arrived with an earlier import (the source's history) never makes a bundle look applied."""
    src = _mk(svc_b, "SHOP")
    _item(svc_b, src, "Coupons", "two coupons per order")
    file = _file(svc_b, tmp_path, ["SHOP"], "shop.assay")
    tgt = _mk(svc, "WEBSHOP")
    with svc_b.db.connect() as conn:
        uid = conn.execute("select uid from projects where key = 'SHOP'").fetchone()["uid"]
    _insert(svc, "imports", bundle_sha=_sha(file), project_id=tgt, source_project_uid=uid, applied_by=svc.actor.id,
            carried=True)
    p = _project(importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, False, None), "SHOP")
    assert p["status"] == "applied"


# ---- decisions -------------------------------------------------------------------------------------------------------


def _conflicted(db, svc, svc_b, tmp_path):
    """ACME restored into the target, then a session and a run changed there: two conflicts on re-import."""
    file = make_bundle(svc_b, tmp_path)
    restore(svc, file)
    with db.connect() as conn:
        sid = conn.execute("update sessions set state = '{\"changed\": true}' returning id").fetchone()["id"]
        rid = conn.execute("update runs set observations = '[\"seen here\"]' where replaced_by is null "
                           "returning id").fetchone()["id"]
        conn.commit()
    preview = importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=True, decisions_path=None)
    conflicts = {c["table"]: c["id"] for c in _project(preview, "ACME")["conflicts"]}
    assert set(conflicts) == {"sessions", "runs"}
    return file, str(sid), str(rid), conflicts


def test_missing_decision_refuses_real_import(db, svc, svc_b, tmp_path):
    file, _sid, _rid, conflicts = _conflicted(db, svc, svc_b, tmp_path)
    before = _digest(db)
    with pytest.raises(Invalid, match="decision") as e:
        importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=False, decisions_path=None)
    assert conflicts["sessions"] in str(e.value) and conflicts["runs"] in str(e.value)
    partial = _decisions(tmp_path, file, {conflicts["sessions"]: "keep_target"})
    with pytest.raises(Invalid, match="decision") as e:
        importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=False, decisions_path=partial)
    assert conflicts["runs"] in str(e.value) and conflicts["sessions"] not in str(e.value)
    assert _digest(db) == before
    assert _schemas(db) == []


def test_partial_decisions_ok_for_dry_run(db, svc, svc_b, tmp_path):
    file, _sid, _rid, conflicts = _conflicted(db, svc, svc_b, tmp_path)
    partial = _decisions(tmp_path, file, {conflicts["sessions"]: "take_incoming"})
    result = importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=True, decisions_path=partial)
    p = _project(result, "ACME")
    assert p["status"] == "preview"
    assert p["open_conflicts"] == [conflicts["runs"]]
    decided = {c["id"]: c["decision"] for c in p["conflicts"]}
    assert decided == {conflicts["sessions"]: "take_incoming", conflicts["runs"]: None}
    previews = _artifact(db, _pid(db, "ACME"), "import_preview")
    assert len(previews) == 2  # one per dry run
    assert result["preview_artifacts"] == [previews[-1]["key"]]
    assert previews[-1]["data"]["open_conflicts"] == [conflicts["runs"]]


def test_decisions_wrong_sha_or_unknown_id_refused(db, svc, svc_b, tmp_path):
    file, _sid, _rid, conflicts = _conflicted(db, svc, svc_b, tmp_path)
    wrong = _decisions(tmp_path, file, {conflicts["sessions"]: "keep_target"}, sha="0" * 64, name="w.json")
    for dry in (True, False):
        with pytest.raises(Invalid, match="bundle_sha"):
            importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=dry, decisions_path=wrong)
    unknown = _decisions(tmp_path, file, {conflicts["sessions"]: "keep_target", conflicts["runs"]: "keep_target",
                                          "C-deadbeef": "keep_target"}, name="u.json")
    for dry in (True, False):
        with pytest.raises(Invalid, match="C-deadbeef"):
            importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=dry, decisions_path=unknown)
    bad = _decisions(tmp_path, file, {conflicts["sessions"]: "merge"}, name="b.json")
    with pytest.raises(Invalid, match="keep_target"):
        merge_apply.load_decisions(bad, _sha(file))
    assert _schemas(db) == []


def test_take_incoming_overwrites_mutable_and_artifact_records_old(db, svc, svc_b, tmp_path):
    file, sid, rid, conflicts = _conflicted(db, svc, svc_b, tmp_path)
    with svc_b.db.connect() as conn:
        src_state = conn.execute("select state from sessions where id = %s", (sid,)).fetchone()["state"]
        src_obs = conn.execute("select observations from runs where id = %s", (rid,)).fetchone()["observations"]
    dec = _decisions(tmp_path, file, {conflicts["sessions"]: "take_incoming", conflicts["runs"]: "take_incoming"})
    result = importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=False, decisions_path=dec)
    assert _project(result, "ACME")["status"] == "applied"
    with db.connect() as conn:
        assert conn.execute("select state from sessions where id = %s", (sid,)).fetchone()["state"] == src_state
        # append_only with lifecycle: only the lifecycle columns are overwritten
        assert conn.execute("select observations from runs where id = %s", (rid,)).fetchone()["observations"] == src_obs
    data = _artifact(db, _pid(db, "ACME"), "import_applied")[0]["data"]
    old = {o["conflict_id"]: o for o in data["overwritten"]}
    assert old[conflicts["sessions"]]["old"]["state"] == {"changed": True}
    assert old[conflicts["sessions"]]["new"]["state"] == src_state
    assert old[conflicts["runs"]]["old"]["observations"] == ["seen here"]
    run_cols = old[conflicts["runs"]]["columns"]
    assert "observations" in run_cols and "test_version_id" not in run_cols


def test_keep_target_leaves_row(db, svc, svc_b, tmp_path):
    file, sid, rid, conflicts = _conflicted(db, svc, svc_b, tmp_path)
    with db.connect() as conn:
        session = conn.execute("select * from sessions where id = %s", (sid,)).fetchone()
        run = conn.execute("select * from runs where id = %s", (rid,)).fetchone()
    dec = _decisions(tmp_path, file, {conflicts["sessions"]: "keep_target", conflicts["runs"]: "keep_target"})
    result = importer.import_bundle(svc, file, {"ACME": "ACME"}, dry_run=False, decisions_path=dec)
    assert _project(result, "ACME")["status"] == "applied"
    with db.connect() as conn:
        assert conn.execute("select * from sessions where id = %s", (sid,)).fetchone() == session
        assert conn.execute("select * from runs where id = %s", (rid,)).fetchone() == run
    data = _artifact(db, _pid(db, "ACME"), "import_applied")[0]["data"]
    assert data["overwritten"] == []
    assert data["decisions"] == {conflicts["sessions"]: "keep_target", conflicts["runs"]: "keep_target"}


# ---- aliases and marks -----------------------------------------------------------------------------------------------


def test_aliases_written_and_resolve(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    for seq, title in ((1, "Pay by card"), (2, "Refund an order"), (3, "Change the delivery address")):
        _test(svc_b, src, f"SHOP-T{seq}", seq, title, [(f"step of {title}", "done")])
    _insert(svc_b, "artifacts", project_id=src, kind="note", key="SHOP-D1", seq=1)
    tgt = _mk(svc, "WEBSHOP")
    _test(svc, tgt, "WEBSHOP-T1", 1, "Log in with a password", [("enter the password", "logged in")])
    _insert(svc, "artifacts", project_id=tgt, kind="note", key="WEBSHOP-D1", seq=1)

    file = _file(svc_b, tmp_path, ["SHOP"], "shop.assay")
    result = importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, dry_run=False, decisions_path=None)
    p = _project(result, "SHOP")
    assert {(r["kind"], r["old_key"], r["new_key"]) for r in p["renumbered"]} == {
        ("test", "SHOP-T1", "WEBSHOP-T2"), ("test", "SHOP-T2", "WEBSHOP-T3"), ("test", "SHOP-T3", "WEBSHOP-T4"),
        ("artifact", "SHOP-D1", "WEBSHOP-D2")}
    assert svc.get_test("SHOP-T3").key == "WEBSHOP-T4"
    with db.connect() as conn:
        imp = conn.execute("select id from imports where project_id = %s", (tgt,)).fetchone()["id"]
        aliases = conn.execute("select kind, old_key, new_key, import_id from key_aliases where project_id = %s",
                               (tgt,)).fetchall()
    assert {(a["kind"], a["old_key"], a["new_key"]) for a in aliases} == {
        ("test", "SHOP-T1", "WEBSHOP-T2"), ("test", "SHOP-T2", "WEBSHOP-T3"), ("test", "SHOP-T3", "WEBSHOP-T4"),
        ("artifact", "SHOP-D1", "WEBSHOP-D2")}
    assert {a["import_id"] for a in aliases} == {imp}
    # the import's own artifact comes after the imported ones
    assert [a["key"] for a in _artifact(db, tgt, "import_applied")] == ["WEBSHOP-D3"]


def _renumbered_source(svc, svc_b, tmp_path):
    """SHOP-T1 imported into WEBSHOP, where it became WEBSHOP-T2."""
    src = _mk(svc_b, "SHOP")
    t = _test(svc_b, src, "SHOP-T1", 1, "Pay by card", [("pay", "paid")])
    tgt = _mk(svc, "WEBSHOP")
    _test(svc, tgt, "WEBSHOP-T1", 1, "Log in with a password", [("enter the password", "logged in")])
    first = importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "first.assay"), {"SHOP": "WEBSHOP"},
                                   False, None)
    assert _project(first, "SHOP")["renumbered"] == [{"kind": "test", "old_key": "SHOP-T1", "new_key": "WEBSHOP-T2"}]
    return src, tgt, t


def test_later_bundle_renumbered_rows_already_present(db, svc, svc_b, tmp_path):
    src, _tgt, t = _renumbered_source(svc, svc_b, tmp_path)
    item, _ = _item(svc_b, src, "Returns", "returns are accepted for thirty days after delivery")
    file = _file(svc_b, tmp_path, ["SHOP"], "second.assay")
    p = _project(importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, True, None), "SHOP")
    assert p["conflicts"] == [] and p["renumbered"] == []
    assert p["tables"]["tests"] == {"already_present": 1}
    assert p["tables"]["knowledge_items"] == {"create": 1}
    applied = _project(importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, False, None), "SHOP")
    assert applied["aliases_written"] == 0
    with db.connect() as conn:
        assert conn.execute("select count(*) n from key_aliases").fetchone()["n"] == 1
        assert conn.execute("select key from tests where id = %s", (t,)).fetchone()["key"] == "WEBSHOP-T2"


def test_take_incoming_never_rewrites_keys(db, svc, svc_b, tmp_path):
    """A conflict on a renumbered row: taking the incoming row must not give the target row the source's key back."""
    _src, tgt, t = _renumbered_source(svc, svc_b, tmp_path)
    with svc_b.db.connect() as conn:
        conn.execute("update tests set origin = 'exploration' where id = %s", (t,))
        conn.commit()
    file = _file(svc_b, tmp_path, ["SHOP"], "second.assay")
    conflicts = _project(importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, True, None), "SHOP")["conflicts"]
    assert [(c["table"], c["row"], c["columns"]) for c in conflicts] == [("tests", t, ["origin"])]
    dec = _decisions(tmp_path, file, {conflicts[0]["id"]: "take_incoming"})
    importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, False, dec)
    with db.connect() as conn:
        row = conn.execute("select key, seq, project_id from tests where id = %s", (t,)).fetchone()
    assert (row["key"], row["seq"], row["project_id"]) == ("WEBSHOP-T2", 2, tgt)


def _reworded(svc, svc_b):
    tgt = _mk(svc, "ACME")
    t_item, _ = _item(svc, tgt, "Checkout email", "checkout requires a verified email address before payment")
    src = _mk(svc_b, "SHOP")
    a, _ = _item(svc_b, src, "Checkout email", "before payment checkout requires the verified email address")
    return tgt, src, t_item, a


def test_marks_written_with_import_origin(db, svc, svc_b, tmp_path):
    tgt, _src, t_item, a = _reworded(svc, svc_b)
    result = importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "shop.assay"), {"SHOP": "ACME"},
                                    dry_run=False, decisions_path=None)
    assert _project(result, "SHOP")["marks"] == 1
    with db.connect() as conn:
        imp = conn.execute("select id from imports where project_id = %s", (tgt,)).fetchone()["id"]
        marks = conn.execute("select * from pair_marks").fetchall()
    assert len(marks) == 1
    m = marks[0]
    assert {str(m["a_id"]), str(m["b_id"])} == {t_item, a}
    assert (m["origin"], m["import_id"], m["project_id"], m["status"], m["created_by"]) == (
        "import", imp, tgt, "open", svc.actor.id)


def test_dismissed_mark_not_recreated_on_reimport_of_new_bundle(db, svc, svc_b, tmp_path):
    tgt, src, t_item, a = _reworded(svc, svc_b)
    importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "first.assay"), {"SHOP": "ACME"}, False, None)
    mark = svc.list_pair_marks("ACME")[0]
    svc.dismiss_pair_mark(mark["id"], "not the same rule")
    # the source moves on: a later bundle, another sha, still carrying the item that was marked
    _item(svc_b, src, "Returns", "returns are accepted for thirty days after delivery")
    result = importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "second.assay"), {"SHOP": "ACME"},
                                    False, None)
    assert _project(result, "SHOP")["status"] == "applied"
    with db.connect() as conn:
        rows = conn.execute("select status from pair_marks where a_id = %s and b_id = %s",
                            tuple(sorted((t_item, a)))).fetchall()
    assert [r["status"] for r in rows] == ["dismissed"]


# ---- archive, interruption, dry run ----------------------------------------------------------------------------------


def test_import_into_archived_project_refused(db, svc, svc_b, tmp_path):
    file = make_bundle(svc_b, tmp_path, key="SHOP")
    _mk(svc, "WEBSHOP")
    svc.archive_project("WEBSHOP", "frozen for audit")
    before = _digest(db)
    msg = "project WEBSHOP is archived (frozen for audit); unarchive it with: assay project unarchive WEBSHOP"
    for dry in (False, True):
        with pytest.raises(Invalid) as e:
            importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, dry_run=dry, decisions_path=None)
        assert str(e.value) == msg
    assert _digest(db) == before


def test_interrupted_between_projects(db, svc, svc_b, tmp_path, monkeypatch):
    for key in ("ACME", "BETA"):
        _item(svc_b, _mk(svc_b, key), f"{key} rule", f"a rule only {key} has")
    file = _file(svc_b, tmp_path, ["ACME", "BETA"], "two.assay")
    real = merge_apply.apply_plan

    def boom(*args, **kwargs):
        if kwargs["project"] == "BETA":
            raise RuntimeError("the connection dropped")
        return real(*args, **kwargs)

    monkeypatch.setattr(merge_apply, "apply_plan", boom)
    with pytest.raises(RuntimeError):
        importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, dry_run=False, decisions_path=None)
    with db.connect() as conn:
        keys = [r["key"] for r in conn.execute("select key from projects order by key")]
        imported = conn.execute("select p.key from imports i join projects p on p.id = i.project_id").fetchall()
    assert keys == ["ACME"] and [r["key"] for r in imported] == ["ACME"]
    assert _schemas(db) == []

    monkeypatch.setattr(merge_apply, "apply_plan", real)
    result = importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, dry_run=False, decisions_path=None)
    assert [(p["src"], p["status"]) for p in result["projects"]] == [("ACME", "already_imported"), ("BETA", "applied")]
    with db.connect() as conn:
        assert [r["key"] for r in conn.execute("select key from projects order by key")] == ["ACME", "BETA"]
        assert conn.execute("select count(*) n from knowledge_items").fetchone()["n"] == 2
    assert _schemas(db) == []


def test_refusal_in_a_later_project_reports_the_committed_ones(db, svc, svc_b, tmp_path, monkeypatch):
    file = _two_projects(svc_b, tmp_path)
    real = merge_apply.apply_plan

    def refuse(*args, **kwargs):
        if kwargs["project"] == "BETA":
            raise Invalid("a planned row is not staged")
        return real(*args, **kwargs)

    monkeypatch.setattr(merge_apply, "apply_plan", refuse)
    with pytest.raises(Invalid) as e:
        importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    msg = str(e.value)
    assert "a planned row is not staged" in msg and "nothing was imported into BETA" in msg
    assert "projects imported before it stay imported: ACME -> ACME" in msg
    assert [(p["src"], p["status"]) for p in e.value.result["projects"]] == [("ACME", "applied")]


@pytest.mark.parametrize("make", [lambda: NotFound("project gone"), lambda: psycopg.OperationalError("connection lost"),
                                  lambda: RuntimeError("boom")])
def test_any_failure_in_a_later_project_keeps_the_committed_list(db, svc, svc_b, tmp_path, monkeypatch, make):
    file = _two_projects(svc_b, tmp_path)
    real = merge_apply.apply_plan

    def fail(*args, **kwargs):
        if kwargs["project"] == "BETA":
            raise make()
        return real(*args, **kwargs)

    monkeypatch.setattr(merge_apply, "apply_plan", fail)
    expected = type(make())
    with pytest.raises(expected) as e:
        importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    assert type(e.value) is expected  # the original type
    assert [(p["src"], p["status"]) for p in e.value.result["projects"]] == [("ACME", "applied")]
    if expected is NotFound:
        assert "project gone" in str(e.value) and "projects imported before it stay imported: ACME -> ACME" in str(e.value)


def test_bundle_changed_mid_run_refused(db, svc, svc_b, tmp_path, monkeypatch):
    from dataclasses import replace

    from assay.bundle import staging

    file = _two_projects(svc_b, tmp_path)
    real, calls = staging.stage, []

    def changed(conn, f):
        st = real(conn, f)
        calls.append(1)
        return replace(st, bundle_sha="f" * 64) if len(calls) > 1 else st  # the preflight saw the original

    monkeypatch.setattr(staging, "stage", changed)
    with pytest.raises(Invalid, match="changed"):
        importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    with db.connect() as conn:
        assert conn.execute("select count(*) n from projects").fetchone()["n"] == 0
    assert _schemas(db) == []


def _cross_project_bundle(svc_b):
    """ACME and BETA on the source; a ref in ACME points at BETA's rule (carried: both ends are in the bundle)."""
    a, b = _mk(svc_b, "ACME"), _mk(svc_b, "BETA")
    a_item, _ = _item(svc_b, a, "ACME rule", "a rule only ACME has")
    b_item, _ = _item(svc_b, b, "BETA rule", "a rule only BETA has")
    _insert(svc_b, "refs", project_id=a, rel="about", from_kind="knowledge", from_id=a_item, to_kind="knowledge",
            to_id=b_item, created_by=svc_b.actor.id)
    return a, b, a_item, b_item


def test_cross_project_ref_follows_the_fresh_id(db, svc, svc_b, tmp_path):
    """A later bundle of ACME and BETA mapped to new projects, after the first went into WEBSHOP: BETA's rule exists
    here (in WEBSHOP), so it comes in with a fresh id; ACME's ref must point at that new row, not at WEBSHOP's."""
    _a, b, a_item, b_item = _cross_project_bundle(svc_b)
    _mk(svc, "WEBSHOP")
    first = _file(svc_b, tmp_path, ["ACME", "BETA"], "first.assay")
    importer.import_bundle(svc, first, {"ACME": "WEBSHOP", "BETA": "WEBSHOP"}, False, None)
    _item(svc_b, b, "BETA later", "a later rule")
    second = _file(svc_b, tmp_path, ["ACME", "BETA"], "second.assay")
    result = importer.import_bundle(svc, second, {"ACME": "new", "BETA": "new"}, False, None)
    assert [p["status"] for p in result["projects"]] == ["applied", "applied"]
    with db.connect() as conn:
        beta_rule = conn.execute("""select i.id::text as id from knowledge_items i
                                    join knowledge_current c on c.item_id = i.id
                                    where i.project_id = %s and c.title = 'BETA rule'""",
                                 (_pid(db, "BETA"),)).fetchone()["id"]
        acme_rule = conn.execute("""select i.id::text as id from knowledge_items i
                                    join knowledge_current c on c.item_id = i.id
                                    where i.project_id = %s and c.title = 'ACME rule'""",
                                 (_pid(db, "ACME"),)).fetchone()["id"]
        refs = conn.execute("select from_id::text as f, to_id::text as t from refs where project_id = %s",
                            (_pid(db, "ACME"),)).fetchall()
    assert beta_rule != b_item and acme_rule != a_item
    assert [(r["f"], r["t"]) for r in refs] == [(acme_rule, beta_rule)]


def test_import_artifacts_keep_counts_and_capped_rows(db, svc, svc_b, tmp_path, monkeypatch):
    """Per-table counts by action always; full rows only for conflict, mark, renumber, omitted and append, each list cut
    at the cap with the number left out."""
    monkeypatch.setattr(merge_apply, "ROW_CAP", 2)
    src = _mk(svc_b, "ACME")
    for seq in (1, 2, 3):
        _insert(svc_b, "tests", project_id=src, key=f"ACME-T{seq}", seq=seq, origin="story")
    web = _mk(svc, "WEBSHOP")
    file = _file(svc_b, tmp_path, ["ACME"], "acme.assay")
    dry = importer.import_bundle(svc, file, {"ACME": "WEBSHOP"}, True, None)
    done = importer.import_bundle(svc, file, {"ACME": "WEBSHOP"}, False, None)
    assert dry["projects"][0]["tables"]["tests"] == {"create": 3}
    for kind in ("import_preview", "import_applied"):
        data = _artifact(db, web, kind)[0]["data"]
        assert data["tables"]["tests"] == {"create": 3} and "create" not in data["rows"]
        assert [r["detail"]["old_key"] for r in data["rows"]["renumber"]] == ["ACME-T1", "ACME-T2"]
        assert data["rows_more"] == {"renumber": 1}
    assert done["projects"][0]["aliases_written"] == 3  # the cap trims the record, not the import


def test_preview_ids_are_the_applied_ids(db, svc, svc_b, tmp_path):
    """Fresh ids are deterministic: the preview's planned ids are the ids the import writes."""
    _item(svc_b, _mk(svc_b, "ACME"), "Coupons", "two coupons per order")
    file = _file(svc_b, tmp_path, ["ACME"], "acme.assay")
    restore(svc, file)  # its rows exist here, in ACME: into WEBSHOP they get fresh ids
    web = _mk(svc, "WEBSHOP")
    plan, _staged = _plan(db, file, {"ACME": "WEBSHOP"})
    planned = {r.target_id for r in plan.rows if r.table == "knowledge_items" and r.action == "create"}
    importer.import_bundle(svc, file, {"ACME": "WEBSHOP"}, False, None)
    with db.connect() as conn:
        written = {r["id"] for r in conn.execute("select id::text as id from knowledge_items where project_id = %s",
                                                 (web,))}
    assert planned and planned == written


def test_cross_project_foreign_key_applies_the_referenced_project_first(db, svc, svc_b, tmp_path):
    """A test set in ACME holding a test of BETA (written outside the service, which refuses it): BETA goes in
    first, and the member points at BETA's imported test."""
    a, b = _mk(svc_b, "ACME"), _mk(svc_b, "BETA")
    t = _test(svc_b, b, "BETA-T1", 1, "Pay by card", [("pay", "paid")])
    s = _insert(svc_b, "test_sets", project_id=a, key="ACME-S1", seq=1, created_by=svc_b.actor.id)
    _insert(svc_b, "test_set_members", set_id=s["id"], test_id=t, added_by=svc_b.actor.id)
    file = _file(svc_b, tmp_path, ["ACME", "BETA"], "two.assay")
    restore(svc, file)  # both exist here already: into new projects every row gets a fresh id
    svc.archive_project("ACME", "old")
    svc.archive_project("BETA", "old")
    result = importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    assert [(p["src"], p["status"], p["dst"]) for p in result["projects"]] == [
        ("BETA", "applied", "BETA2"), ("ACME", "applied", "ACME2")]
    with db.connect() as conn:
        member = conn.execute("""select m.test_id from test_set_members m join test_sets s on s.id = m.set_id
                                 where s.project_id = %s""", (_pid(db, "ACME2"),)).fetchone()
        test = conn.execute("select id from tests where project_id = %s", (_pid(db, "BETA2"),)).fetchone()
    assert member["test_id"] == test["id"] and str(test["id"]) != t


def test_cross_project_foreign_key_cycle_refused(db, svc, svc_b, tmp_path):
    a, b = _mk(svc_b, "ACME"), _mk(svc_b, "BETA")
    ta = _test(svc_b, a, "ACME-T1", 1, "Pay by card", [("pay", "paid")])
    tb = _test(svc_b, b, "BETA-T1", 1, "Refund", [("refund", "refunded")])
    for pid, key, test in ((a, "ACME-S1", tb), (b, "BETA-S1", ta)):
        s = _insert(svc_b, "test_sets", project_id=pid, key=key, seq=1, created_by=svc_b.actor.id)
        _insert(svc_b, "test_set_members", set_id=s["id"], test_id=test, added_by=svc_b.actor.id)
    file = _file(svc_b, tmp_path, ["ACME", "BETA"], "two.assay")
    before = _digest(db)
    with pytest.raises(Invalid, match="point at each other"):
        importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    assert _digest(db) == before


def test_concurrent_import_skipped_inside_the_transaction(db, svc, svc_b, tmp_path, monkeypatch):
    """Another run imported ACME between this run's check and its transaction: ACME is reported as already
    imported (into the project it went to) and BETA still goes in."""
    file = _two_projects(svc_b, tmp_path)
    importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    with db.connect() as conn:  # undo BETA only, as if the other run had imported just ACME
        beta = conn.execute("select id from projects where key = 'BETA'").fetchone()["id"]
        conn.execute("set local assay.bypass_guards = 'on'")
        conn.execute("delete from artifact_versions where artifact_id in (select id from artifacts "
                     "where project_id = %s)", (beta,))
        for t in ("artifacts", "imports", "knowledge_revisions", "knowledge_items", "projects"):
            col = "id" if t == "projects" else "project_id"
            if t == "knowledge_revisions":
                conn.execute("delete from knowledge_revisions where item_id in (select id from knowledge_items "
                             "where project_id = %s)", (beta,))
            else:
                conn.execute(f"delete from {t} where {col} = %s", (beta,))
    real, seen = importer._already_imported, []

    def late(conn, sha, project, dst):
        seen.append(project["key"])
        return None if len(seen) <= 2 else real(conn, sha, project, dst)  # the first check misses ACME

    monkeypatch.setattr(importer, "_already_imported", late)
    result = importer.import_bundle(svc, file, {"ACME": "new", "BETA": "new"}, False, None)
    assert [(p["src"], p["status"], p["dst"]) for p in result["projects"]] == [
        ("ACME", "already_imported", "ACME"), ("BETA", "applied", "BETA")]
    with db.connect() as conn:
        assert [r["key"] for r in conn.execute("select key from projects order by key")] == ["ACME", "BETA"]


def test_dry_run_changes_nothing_but_the_preview(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "SHOP")
    with svc_b.db.connect() as conn:
        rita = conn.execute("insert into users (name, email, is_local) values ('Rita', 'rita@example.com', false) "
                            "returning id").fetchone()["id"]
        conn.commit()
    item = _insert(svc_b, "knowledge_items", project_id=src, type="check")
    _insert(svc_b, "knowledge_revisions", item_id=item["id"], version=1, title="Rita's rule", body="b",
            status="confirmed", author_id=rita)
    tgt = _mk(svc, "WEBSHOP")
    file = _file(svc_b, tmp_path, ["SHOP"], "shop.assay")
    before = _digest(db)
    result = importer.import_bundle(svc, file, {"SHOP": "WEBSHOP"}, dry_run=True, decisions_path=None)
    after = _digest(db)
    assert {t for t in before if before[t] != after[t]} == {"artifacts", "artifact_versions"}
    previews = _artifact(db, tgt, "import_preview")
    assert [a["key"] for a in previews] == result["preview_artifacts"] == ["WEBSHOP-D1"]
    assert previews[0]["data"]["counts"]["create"] >= 2
    # a dry run into a new project saves no preview: the project does not exist
    again = importer.import_bundle(svc, file, {"SHOP": "new"}, dry_run=True, decisions_path=None)
    assert again["preview_artifacts"] == [] and _project(again, "SHOP")["status"] == "preview"
    assert _schemas(db) == []


# ---- knowledge chains at apply ---------------------------------------------------------------------------------------


def _shared(db, svc, svc_b, tmp_path):
    src = _mk(svc_b, "ACME")
    item, r1 = _item(svc_b, src, "Coupons stack", "Two coupons can be combined on one order.")
    restore(svc, _file(svc_b, tmp_path, ["ACME"], "first.assay"))
    return item, r1


def _current(db, item):
    with db.connect() as conn:
        return conn.execute("select * from knowledge_current where item_id = %s", (item,)).fetchone()


def test_fast_forward_appended_and_current(db, svc, svc_b, tmp_path):
    item, r1 = _shared(db, svc, svc_b, tmp_path)
    r2 = _rev(svc_b, item, 2, "Coupons stack", "At most two coupons per order.", supersedes=r1)
    _rev(svc_b, item, 3, "Coupons stack", "At most two coupons, never on sale items.", supersedes=r2)
    importer.import_bundle(svc, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"}, False, None)
    cur = _current(db, item)
    assert (cur["version"], cur["body"], cur["status"]) == (3, "At most two coupons, never on sale items.", "confirmed")


def test_diverged_confirmed_intermediate_never_current(db, svc, svc_b, tmp_path):
    item, r1 = _shared(db, svc, svc_b, tmp_path)
    t2 = _rev(svc, item, 2, "Coupons stack", "Target: one coupon per order.", supersedes=r1)
    s2 = _rev(svc_b, item, 2, "Coupons stack", "Source: two coupons per order.", supersedes=r1)  # confirmed
    s3 = _rev(svc_b, item, 3, "Coupons stack", "Source: three coupons per order.", supersedes=s2)
    q = _question(svc_b, _pid_of(svc_b, "ACME"), s2)
    importer.import_bundle(svc, _file(svc_b, tmp_path, ["ACME"], "second.assay"), {"ACME": "ACME"}, False, None)

    cur = _current(db, item)
    assert (str(cur["id"]), cur["body"], cur["status"]) == (t2, "Target: one coupon per order.", "confirmed")
    with db.connect() as conn:
        head = conn.execute("select * from knowledge_revisions where id = %s", (s3,)).fetchone()
        assert (head["version"], str(head["supersedes"]), head["status"], head["pending"]) == (3, t2, "proposed", True)
        assert head["body"] == "Source: three coupons per order."
        assert not conn.execute("select 1 from knowledge_revisions where id = %s", (s2,)).fetchone()
        # a question resolved by the left-out intermediate points at the incoming head
        assert str(conn.execute("select resolved_revision_id from questions where id = %s",
                                (q,)).fetchone()["resolved_revision_id"]) == s3
    data = _artifact(db, _pid(db, "ACME"), "import_applied")[0]["data"]
    skipped = [s for r in data["rows"]["append"] if r["detail"].get("as_pending") for s in r["detail"]["skipped"]]
    assert [(s["id"], s["body"]) for s in skipped] == [(s2, "Source: two coupons per order.")]


def test_reimport_after_an_area_was_folded_is_a_no_op(db, svc, svc_b, tmp_path):
    """An incoming area folded onto a target area is not in the target; rows that point at it (a test's area event,
    which is append-only) must still compare equal to what the first import wrote, or a later bundle is refused."""
    from assay.models import Step

    svc_b.create_project("SHOP", "Shop", {})
    area = svc_b.create_area("SHOP", "Check  Out")
    svc_b.draft_test("SHOP", "Pay", "", [Step("pay", "paid")], area_ref=area.key, story_ref="S-1")
    svc.create_project("WEBSHOP", "Web shop", {})
    target_area = svc.create_area("WEBSHOP", "check out")
    first = importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "first.assay"), {"SHOP": "WEBSHOP"}, False, None)
    assert _project(first, "SHOP")["status"] == "applied"
    svc_b.draft_test("SHOP", "Refund", "", [Step("refund", "refunded")], area_ref=area.key, story_ref="S-1")
    later = importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "later.assay"), {"SHOP": "WEBSHOP"}, False, None)
    p = _project(later, "SHOP")
    assert p["status"] == "applied" and p["tables"]["tests"] == {"already_present": 1, "create": 1}
    assert [t.key for t in svc.list_tests("WEBSHOP", area=target_area.key)] == ["WEBSHOP-T1", "WEBSHOP-T2"]
    again = importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "again.assay"), {"SHOP": "WEBSHOP"}, False, None)
    assert "create" not in _project(again, "SHOP")["counts"]


def test_row_pointing_at_a_folded_area_with_another_changed_column_is_still_refused(db, svc, svc_b, tmp_path):
    """The provisional refusal is only lifted when the folded area explains the difference."""
    from assay.models import Step

    svc_b.create_project("SHOP", "Shop", {})
    area = svc_b.create_area("SHOP", "Check  Out")
    svc_b.draft_test("SHOP", "Pay", "", [Step("pay", "paid")], area_ref=area.key, story_ref="S-1")
    svc.create_project("WEBSHOP", "Web shop", {})
    svc.create_area("WEBSHOP", "check out")
    importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "first.assay"), {"SHOP": "WEBSHOP"}, False, None)
    with db.connect() as conn:
        conn.execute("update test_area_events set action = 'removed'")  # another content column now differs
    with pytest.raises(Invalid, match="refusing the import.*test_area_events.*action"):
        importer.import_bundle(svc, _file(svc_b, tmp_path, ["SHOP"], "again.assay"), {"SHOP": "WEBSHOP"}, False, None)
