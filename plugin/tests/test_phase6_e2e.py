"""Phase 6.1 acceptance: two people each ran Assay on their own local database; a shared database now exists and each
imports their own project into it with `assay import --from previous --map SRC=DST`.

Three independent databases, no shared UUIDs: the shared one is server A (the `db` fixture, the target); the two
people's own databases are created inside server B (`CREATE DATABASE`) and dropped afterwards. Every step goes through
the CLI, the service or the UI API as a person would use them."""
from __future__ import annotations

import datetime
import json
import re

import psycopg
import pytest

from assay import config, dbswitch
from assay.bundle.backup import backup
from assay.errors import Invalid
from assay.models import Step
from assay.service import Service
from assay.storage.db import Database
from assay.ui import api
from tests.test_hooks import SUB, bash, decide

def _today() -> str:
    """Today as the code under test sees it: read when asserted, never at import (a suite that starts before
    midnight and reaches these tests after it would compare against yesterday)."""
    return datetime.date.today().isoformat()

# ---- the fixtures: what each person knows -----------------------------------------------------------------------------

# Identical in both databases (same area).
COUPON = ("Coupon limit", "A coupon can be used once per order and expires after thirty days from the day it was issued")
# The same rule in other words (same area).
CANCEL_ONE = ("Order cancellation", "A customer can cancel an order until it has been shipped. After it has been "
              "shipped only support can cancel the order")
CANCEL_TWO = ("Order cancellation", "A customer may cancel an order before it has been shipped; once it has been "
              "shipped only support can cancel the order")
# Contradictory: the same rule with another number.
DELIVERY_ONE = ("Free delivery", "Delivery is free for orders above fifty euros and costs four euros below that amount")
DELIVERY_TWO = ("Free delivery", "Delivery is free for orders above thirty euros and costs four euros below that amount")
# The same rule written down in different areas (Checkout here, Accounts there).
PASSWORD = ("Password policy", "A password must contain at least eight characters, one digit and one letter, "
            "and may not equal the email address")
# Looks alike across areas (lexeme similarity about 0.63), between the same-area bar (0.6) and the cross-area bar
# (0.75): not marked, as the same pair in one area would be.
REFUND_ONE = ("Refund window", "Refunds are accepted within fourteen days of delivery when the item is unused")
REFUND_TWO = ("Refund window", "Refunds are accepted within thirty days of delivery, even when the item was used")
ONLY_ONE = ("Gift wrap", "Gift wrapping costs three euros per item and is offered in two colours")
ONLY_TWO = ("Parcel tracking", "A tracking link is sent by email when the parcel leaves the warehouse")


def _rule(svc, project, spec, area=None):
    title, body = spec
    rev = svc.propose_knowledge(project, "domain_rule", title, body, [], area=area)
    return str(svc.revise_knowledge(rev.item_id, 1, status="confirmed").item_id)


def _test(svc, project, title, steps, area=None):
    return svc.draft_test(project, title, "", [Step(a, e) for a, e in steps], area_ref=area, story_ref="STORY-1").key


def _person_one(svc):
    """SHOP: two tests and six rules; areas Checkout (SHOP-A1)."""
    svc.create_project("SHOP", "Shop", {})
    checkout = svc.create_area("SHOP", "Checkout").key
    out = {"area": checkout}
    for name, spec in (("coupon", COUPON), ("cancel", CANCEL_ONE), ("delivery", DELIVERY_ONE),
                       ("password", PASSWORD), ("refund", REFUND_ONE), ("only", ONLY_ONE)):
        out[name] = _rule(svc, "SHOP", spec, checkout)
    out["pay"] = _test(svc, "SHOP", "Pay by card", [("Add a book to the basket", "The basket shows one item"),
                                                    ("Pay with a valid card", "The order is confirmed")], checkout)
    out["coupon_test"] = _test(svc, "SHOP", "Apply a coupon", [("Enter a coupon code", "The total drops by ten percent")],
                               checkout)
    svc.open_session("SHOP", "SHOP-1", "A", "analysis")
    return out


def _person_two(svc):
    """WEB (their name for the same shop): three tests and six rules; areas Checkout (WEB-A1) and Accounts (WEB-A2)."""
    svc.create_project("WEB", "Shop", {})
    checkout = svc.create_area("WEB", "Checkout").key
    accounts = svc.create_area("WEB", "Accounts").key
    out = {"area": checkout, "accounts": accounts}
    for name, spec, area in (("coupon", COUPON, checkout), ("cancel", CANCEL_TWO, checkout),
                             ("delivery", DELIVERY_TWO, checkout), ("password", PASSWORD, accounts),
                             ("refund", REFUND_TWO, accounts), ("only", ONLY_TWO, checkout)):
        out[name] = _rule(svc, "WEB", spec, area)
    out["pay"] = _test(svc, "WEB", "Pay by card", [("Add a book to the basket", "The basket shows one item"),
                                                   ("Pay with a valid card", "The order is confirmed")], checkout)
    out["reset"] = _test(svc, "WEB", "Reset a password", [("Open the reset link", "A new password can be chosen")],
                         accounts)
    out["history"] = _test(svc, "WEB", "View order history", [("Open the account page", "Past orders are listed")],
                           accounts)
    svc.open_session("WEB", "WEB-1", "A", "analysis")
    return out


# ---- the three databases ----------------------------------------------------------------------------------------------


def _uri(server_uri: str, name: str) -> str:
    return re.sub(r"^(postgresql://[^/]*)/[^?]*", rf"\1/{name}", server_uri, count=1)


@pytest.fixture
def people(pg_uri_b):
    """The two people's own databases, created inside server B and dropped afterwards."""
    names = ("assay_accept_one", "assay_accept_two")
    with psycopg.connect(pg_uri_b, autocommit=True) as admin:
        for n in names:
            admin.execute(f"drop database if exists {n} with (force)")
            admin.execute(f"create database {n}")
    dbs = [Database.open({"database_url": _uri(pg_uri_b, n)}) for n in names]
    yield dbs
    with psycopg.connect(pg_uri_b, autocommit=True) as admin:
        for n in names:
            admin.execute(f"drop database if exists {n} with (force)")


@pytest.fixture
def world(people, db, svc, run_cli):
    """Alice (database one, project SHOP) and Bob (database two, project WEB); the shared database is `db`/`svc`."""
    one, two = people
    alice, bob = Service.for_local_user(one, "alice"), Service.for_local_user(two, "bob")
    w = {"a": db, "svc": svc, "one": one, "two": two, "alice": alice, "bob": bob,
         "ids1": _person_one(alice), "ids2": _person_two(bob), "run": run_cli}
    return w


def _switch(world, own_db, tmp_path=None):
    """A person with their own database as the current one runs `assay db use remote --url <shared>`."""
    config.set_value("database_url", own_db.uri)
    return dbswitch.use("remote", url=world["a"].uri)


def _marks(svc, project="SHOP", **kw):
    return svc.list_pair_marks(project, **kw)


def _titles(mark):
    return (mark["a_title"], mark["b_title"])


# ---- the acceptance ---------------------------------------------------------------------------------------------------


def test_two_people_import_into_a_shared_database(world, tmp_path):
    svc, run, alice, bob = world["svc"], world["run"], world["alice"], world["bob"]
    one, two = world["one"], world["two"]
    ids1, ids2 = world["ids1"], world["ids2"]

    # each person keeps a bundle of their project from before the cut-over
    file1, file2 = tmp_path / "one.assay", tmp_path / "two.assay"
    backup(alice, file1, ["SHOP"], False)
    backup(bob, file2, ["WEB"], False)

    # ---- Alice switches and reads the report; nothing is copied -------------------------------------------------------
    config.set_value("active_project", "SHOP")
    report = _switch(world, one)
    assert report["projects"]["here"] == [] and [p["key"] for p in report["projects"]["left"]] == ["SHOP"]
    assert report["projects"]["left"][0]["tests"] == 2 and report["projects"]["left"][0]["knowledge"] == 6
    assert report["active_project_missing"] is True
    assert report["suggestions"] == ["assay import --from previous --map SHOP=new --dry-run"]
    assert svc.list_projects(include_archived=True) == []
    # a project-scoped command in the empty shared database says what to do
    refused = run("test", "list", ok=False)
    assert refused["error"]["message"] == ("active project SHOP does not exist in this database; "
                                           "choose one with: assay project use KEY")

    # ---- Alice: preview, then import into a new project --------------------------------------------------------------
    preview = run("import", "--from", "previous", "--map", "SHOP=new", "--dry-run")
    p = preview["projects"][0]
    assert p["status"] == "preview" and p["counts"]["create"] > 0 and p["marks"] == 0 and p["conflicts"] == []
    assert svc.list_projects(include_archived=True) == [] and _archived(one, "SHOP") is None
    # an agent may preview but never import
    assert decide(bash("assay import --from previous --map SHOP=new --dry-run", **SUB)).allow
    assert not decide(bash("assay import --from previous --map SHOP=new", **SUB)).allow

    out = run("import", "--from", "previous", "--map", "SHOP=new")
    assert out["projects"][0]["status"] == "applied" and out["projects"][0]["dst"] == "SHOP"
    assert out["source_archive"] == []
    note1 = f"imported into {dbswitch.redact(world['a'].uri)} SHOP on {_today()}"
    assert _archived(one, "SHOP") == note1
    assert [t.key for t in svc.list_tests("SHOP")] == ["SHOP-T1", "SHOP-T2"]  # Alice's own keys, kept (the key was free)
    assert _marks(svc) == []  # nothing in the shared database to repeat yet

    # ---- Bob switches, previews every category, imports into the same project ----------------------------------------
    config.set_value("active_project", "WEB")
    report = _switch(world, two)
    assert [p["key"] for p in report["projects"]["here"]] == ["SHOP"]
    assert [p["key"] for p in report["projects"]["left"]] == ["WEB"]
    assert report["active_project_missing"] is True
    # same name, other key: the report suggests the project with the same name
    assert report["suggestions"] == ["assay import --from previous --map WEB=SHOP --dry-run"]

    preview = run("import", "--from", "previous", "--map", "WEB=SHOP", "--dry-run")
    p = preview["projects"][0]
    assert (p["src"], p["dst"], p["status"]) == ("WEB", "SHOP", "preview")
    assert p["tables"]["tests"] == {"create": 3}
    assert p["tables"]["knowledge_items"] == {"create": 6}
    assert p["tables"]["areas"] == {"create": 1, "map": 1}  # Checkout folds onto SHOP's, Accounts is new
    assert p["tables"]["area_revisions"]["omitted"] == 1  # the folded area's own history is not imported
    assert p["omitted"] and any("folded" in o["summary"] or "area" in o["summary"] for o in p["omitted"])
    assert sorted((r["kind"], r["old_key"], r["new_key"]) for r in p["renumbered"]) == [
        ("area", "WEB-A2", "SHOP-A2"), ("session", "WEB-W1", "SHOP-W2"), ("test", "WEB-T1", "SHOP-T3"),
        ("test", "WEB-T2", "SHOP-T4"), ("test", "WEB-T3", "SHOP-T5")]
    assert p["conflicts"] == [] and p["counts"]["mark"] == 5 and "already_present" not in p["counts"]
    # the marks it would record: duplicates, reworded, contradictory, the same rule in two areas, and the tests
    [art_key] = preview["preview_artifacts"]
    art, version = svc.get_artifact(art_key)
    planned = version.data["rows"]["mark"]
    assert len(planned) == p["marks"] and p["marks"] >= 5
    assert _archived(two, "WEB") is None

    out = run("import", "--from", "previous", "--map", "WEB=SHOP")
    assert out["projects"][0]["status"] == "applied" and out["source_archive"] == []
    note2 = f"imported into {dbswitch.redact(world['a'].uri)} SHOP on {_today()}"
    assert _archived(two, "WEB") == note2 and _archived(one, "SHOP") == note1
    assert len(svc.list_tests("SHOP")) == 5 and len(svc.list_knowledge("SHOP")) == 12
    status = dbswitch.status({"database_url": two.uri})
    assert status["imported"] == [{"project": "WEB", "note": note2}]

    # ---- no confirmed rule lost, none changed -------------------------------------------------------------------------
    for src, ids, specs in ((alice, ids1, (COUPON, CANCEL_ONE, DELIVERY_ONE, PASSWORD, REFUND_ONE, ONLY_ONE)),
                            (bob, ids2, (COUPON, CANCEL_TWO, DELIVERY_TWO, PASSWORD, REFUND_TWO, ONLY_TWO))):
        names = ("coupon", "cancel", "delivery", "password", "refund", "only")
        for name, (title, body) in zip(names, specs):
            here = [(r.version, r.title, r.body, r.status) for r in svc.knowledge_history(ids[name])]
            assert here == [(r.version, r.title, r.body, r.status) for r in src.knowledge_history(ids[name])], name
            assert here[-1] == (2, title, body, "confirmed"), name

    # ---- marks: the pairs that look like each other ------------------------------------------------------------------
    marks = _marks(svc)
    by_pair = {frozenset((m["a"], m["b"])): m for m in marks}
    assert all(m["label"] == "possible_duplicate" and m["origin"] == "import" and m["status"] == "open" for m in marks)
    for name in ("coupon", "cancel", "delivery", "password"):  # identical, reworded, contradictory, other area
        assert frozenset((ids1[name], ids2[name])) in by_pair, name
    assert frozenset((ids1["refund"], ids2["refund"])) not in by_pair  # a different rule: below the cross-area bar
    assert frozenset((ids1["only"], ids2["only"])) not in by_pair
    kinds = {m["kind"] for m in marks}
    assert kinds == {"knowledge", "test"}
    [test_mark] = [m for m in marks if m["kind"] == "test"]
    assert _titles(test_mark) == ("Pay by card", "Pay by card")
    assert {test_mark["a"], test_mark["b"]} == {_test_id(svc, "SHOP-T1"), _test_id(svc, "SHOP-T3")}
    # review focus 4: the contradictory pair stays as two confirmed rules, with a mark between them
    pair = by_pair[frozenset((ids1["delivery"], ids2["delivery"]))]
    assert pair["status"] == "open" and "fifty" in svc.knowledge_history(ids1["delivery"])[-1].body
    assert "thirty" in svc.knowledge_history(ids2["delivery"])[-1].body
    assert {str(k.item_id) for k in svc.list_knowledge("SHOP", status="confirmed")} >= {ids1["delivery"], ids2["delivery"]}

    # ---- colliding keys: renumbered, and the old keys resolve ---------------------------------------------------------
    assert [t.key for t in svc.list_tests("SHOP")] == ["SHOP-T1", "SHOP-T2", "SHOP-T3", "SHOP-T4", "SHOP-T5"]
    shown = run("test", "show", "WEB-T2")  # the CLI: an old key still finds its test, and says so
    assert shown["notices"] == ["WEB-T2 is now SHOP-T4"] and shown["test"]["title"] == "Reset a password"
    assert api.handle(lambda: svc, "GET", "/api/tests/WEB-T2", "", None) == {"redirect": "SHOP-T4", "project": "SHOP"}
    assert api.handle(lambda: svc, "GET", "/api/areas/WEB-A2", "", None) == {"redirect": "SHOP-A2", "project": "SHOP"}
    from assay import export_md
    files = export_md.render(svc, "test", "WEB-T3")  # a link in a document that names the old key
    assert any("SHOP-T5" in text and "View order history" in text for text in files.values())
    assert [t.key for t in svc.list_tests("SHOP", area="WEB-A2")] == ["SHOP-T4", "SHOP-T5"]  # filters follow aliases
    assert svc.get_area("WEB-A2").key == "SHOP-A2"

    # ---- dismiss one pair; `kb check` does not bring it back ---------------------------------------------------------
    coupon = by_pair[frozenset((ids1["coupon"], ids2["coupon"]))]
    svc.dismiss_pair_mark(coupon["id"], "same rule, one of them will be retired later")
    open_before = {m["id"] for m in _marks(svc)}
    check = run("kb", "check", "--project", "SHOP")
    assert check["marks_recorded"] == 0 and {m["id"] for m in _marks(svc)} == open_before
    assert any(frozenset((d["a"], d["b"])) == frozenset((ids1["coupon"], ids2["coupon"])) for d in check["duplicates"])
    after = _marks(svc, status=None)
    assert [m["status"] for m in after if m["id"] == coupon["id"]] == ["dismissed"]
    assert len([m for m in after if frozenset((m["a"], m["b"])) == frozenset((ids1["coupon"], ids2["coupon"]))]) == 1
    assert coupon["id"] not in {m["id"] for m in _marks(svc)}  # still dismissed, not open

    # ---- re-importing either bundle changes nothing ------------------------------------------------------------------
    ignored = ("artifacts", "artifact_versions", "imports")  # what an import records about itself
    before = _snapshot(svc, ignore=ignored)
    for file, src in ((file1, "SHOP"), (file2, "WEB")):
        again = run("import", str(file), "--map", f"{src}=SHOP")
        [pr] = again["projects"]
        assert pr["status"] == "applied" and "create" not in pr["counts"] and pr["marks"] == 0, pr
    assert _snapshot(svc, ignore=ignored) == before  # every table: same rows, same content
    assert [m["status"] for m in _marks(svc, status=None) if m["id"] == coupon["id"]] == ["dismissed"]
    for src, ids in ((alice, ids1), (bob, ids2)):
        for name in ("coupon", "cancel", "delivery", "password", "refund", "only"):
            assert [(r.version, r.title, r.body, r.status) for r in svc.knowledge_history(ids[name])] == \
                [(r.version, r.title, r.body, r.status) for r in src.knowledge_history(ids[name])], name
    assert len(svc.list_tests("SHOP")) == 5 and len(svc.list_knowledge("SHOP")) == 12
    # and `--from` reports what an earlier run imported and archived as already imported (it refuses any other archived
    # source)
    again = run("import", "--from", "previous", "--map", "WEB=SHOP")
    assert [(p["src"], p["status"]) for p in again["projects"]] == [("WEB", "already_imported")]

    # ---- the sources are archived; agent commands there refuse ------------------------------------------------------
    config.set_value("database_url", two.uri)
    body = tmp_path / "rule.md"
    body.write_text("Some new rule about parcels")
    out = run("kb", "propose", "--project", "WEB", "--type", "domain_rule", "--title", "New rule",
              "--body-file", str(body), ok=False)
    assert "project WEB is archived" in out["error"]["message"] and "assay project unarchive WEB" in out["error"]["message"]
    with pytest.raises(Invalid, match="is archived"):
        _test(bob, "WEB", "Another", [("a", "b")])
    config.set_value("database_url", one.uri)
    with pytest.raises(Invalid, match="is archived"):
        _test(alice, "SHOP", "Another", [("a", "b")])
    config.set_value("database_url", world["a"].uri)


# ---- helpers on the shared database -----------------------------------------------------------------------------------


def _archived(db, key):
    with db.connect() as conn:
        r = conn.execute("select archived_at, archive_note from projects where key = %s", (key,)).fetchone()
    return None if r is None or r["archived_at"] is None else r["archive_note"]


def _test_id(svc, key):
    with svc.db.connect() as conn:
        return str(conn.execute("select id from tests where key = %s", (key,)).fetchone()["id"])


def _snapshot(svc, ignore=()):
    """Row count and an md5 of the content of every table of the shared database."""
    with svc.db.connect() as conn:
        tables = [r["tablename"] for r in conn.execute(
            "select tablename from pg_tables where schemaname = 'public' order by tablename")]
        sql = "select count(*) n, md5(coalesce(string_agg(x::text, '|' order by x::text), '')) h from \"{}\" x"
        return {t: tuple(conn.execute(sql.format(t)).fetchone().values())
                for t in tables if t not in ignore}


# ---- after the cut-over: a later bundle, and a project merged inside the shared database ------------------------------


def _cut_over(world):
    """Both people import their project (Alice into a new SHOP, Bob into it)."""
    for own, src, dst in ((world["one"], "SHOP", "new"), (world["two"], "WEB", "SHOP")):
        _switch(world, own)
        out = world["run"]("import", "--from", "previous", "--map", f"{src}={dst}")
        assert out["projects"][0]["status"] == "applied" and out["source_archive"] == []


def _session_state(db, key, state):
    with db.connect() as conn:
        conn.execute("update sessions set state = %s::jsonb where key = %s", (json.dumps(state), key))


def test_later_bundle_appends_and_a_conflict_is_decided(world, tmp_path):
    svc, run, bob, two = world["svc"], world["run"], world["bob"], world["two"]
    _cut_over(world)
    assert len(svc.list_tests("SHOP")) == 5
    _session_state(world["a"], "SHOP-W2", {"edited": "in the shared database"})

    # Bob's own database was archived by the import; he reopens it, adds a test and edits the same session there
    bob.unarchive_project("WEB")
    _test(bob, "WEB", "Track a parcel", [("Open the tracking link", "The parcel position is shown")],
          world["ids2"]["accounts"])
    _session_state(two, "WEB-W1", {"edited": "in Bob's database"})
    _switch(world, two)

    # the preview shows what is already there, what is new, and the one conflict
    preview = run("import", "--from", "previous", "--map", "WEB=SHOP", "--dry-run")
    p = preview["projects"][0]
    assert p["tables"]["tests"] == {"already_present": 3, "create": 1}
    assert p["tables"]["knowledge_items"] == {"already_present": 6}
    assert p["counts"]["conflict"] == 1 and p["counts"]["already_present"] > 20 and p["counts"]["create"] >= 1
    [conflict] = p["conflicts"]
    assert conflict["table"] == "sessions" and conflict["decision"] is None and p["open_conflicts"] == [conflict["id"]]
    assert p["marks"] == 0  # the same rules were marked by the first import; nothing new looks alike

    # `--from` cannot carry a decision: it refuses and says how to go by file; nothing was written
    refused = run("import", "--from", "previous", "--map", "WEB=SHOP", ok=False)
    assert "conflicts need decisions" in refused["error"]["message"]
    assert "--decisions decisions.json" in refused["error"]["message"]
    assert len(svc.list_tests("SHOP")) == 5 and _archived(two, "WEB") is None

    # the file route: export from the source, preview, refuse without a decision, decide, apply, apply again
    file = tmp_path / "later.assay"
    backup(bob, file, ["WEB"], False)
    config.set_value("database_url", world["a"].uri)
    dry = run("import", str(file), "--map", "WEB=SHOP", "--dry-run")
    [c] = dry["projects"][0]["conflicts"]
    refused = run("import", str(file), "--map", "WEB=SHOP", ok=False)
    assert c["id"] in refused["error"]["message"] and "decision" in refused["error"]["message"]
    decisions = tmp_path / "decisions.json"
    decisions.write_text(json.dumps({"bundle_sha": dry["bundle_sha"], "decisions": {c["id"]: "take_incoming"}}))
    done = run("import", str(file), "--map", "WEB=SHOP", "--decisions", str(decisions))
    assert done["projects"][0]["status"] == "applied" and done["projects"][0]["tables"]["tests"] == {
        "already_present": 3, "create": 1}
    assert [t.key for t in svc.list_tests("SHOP")][-1] == "SHOP-T6"
    with svc.db.connect() as conn:
        state = conn.execute("select state from sessions where key = 'SHOP-W2'").fetchone()["state"]
    assert state == {"edited": "in Bob's database"}
    again = run("import", str(file), "--map", "WEB=SHOP", "--decisions", str(decisions))
    assert again["projects"][0]["status"] == "already_imported"
    assert len(svc.list_tests("SHOP")) == 6
    # a file import leaves the source as it was: archiving it is the person's own step
    assert _archived(two, "WEB") is None
    bob.archive_project("WEB", f"imported into {dbswitch.redact(world['a'].uri)} SHOP on {_today()}")


def test_same_prefix_import_writes_no_shadowed_alias(world, tmp_path):
    """SHOP into SHOP: the incoming SHOP-T3 becomes SHOP-T6, but SHOP-T3 is the target's live key, so no alias is written
    (it could never be used) and the preview and the artifact say what SHOP-T3 now means."""
    svc, run, alice, one = world["svc"], world["run"], world["alice"], world["one"]
    _cut_over(world)
    alice.unarchive_project("SHOP")
    _test(alice, "SHOP", "Track a parcel", [("Open the tracking link", "The parcel position is shown")],
          world["ids1"]["area"])  # Alice's SHOP-T3; the shared SHOP has its own SHOP-T3
    file = tmp_path / "same.assay"
    backup(alice, file, ["SHOP"], False)
    config.set_value("database_url", world["a"].uri)

    dry = run("import", str(file), "--map", "SHOP=SHOP", "--dry-run")
    p = dry["projects"][0]
    assert p["renumbered"] == []
    [s] = p["shadowed"]
    assert (s["old_key"], s["new_key"], s["existing"]) == ("SHOP-T3", "SHOP-T6", "target")
    assert "SHOP-T3 in imported text now means the existing SHOP-T3; the imported item is SHOP-T6" in s["summary"]
    [art_key] = dry["preview_artifacts"]
    art, version = svc.get_artifact(art_key)
    assert "SHOP-T3 in imported text now means the existing SHOP-T3" in version.body_md
    assert version.data["shadowed"] == p["shadowed"]

    done = run("import", str(file), "--map", "SHOP=SHOP")
    out = done["projects"][0]
    assert out["status"] == "applied" and out["aliases_written"] == 0 and len(out["shadowed"]) == 1
    keys = [t.key for t in svc.list_tests("SHOP")]
    assert keys[-1] == "SHOP-T6" and keys.count("SHOP-T3") == 1
    with svc.db.connect() as conn:
        assert conn.execute("select count(*) as n from key_aliases where old_key = 'SHOP-T3'").fetchone()["n"] == 0
    _art, applied = svc.get_artifact(out["artifact"])
    assert "SHOP-T3 in imported text now means the existing SHOP-T3" in applied.body_md
    assert applied.data["shadowed"][0]["new_key"] == "SHOP-T6"


def test_project_merged_inside_the_shared_database(world, tmp_path):
    svc, run = world["svc"], world["run"]
    _cut_over(world)
    config.set_value("database_url", world["a"].uri)
    # a second project that someone made directly in the shared database: the same shop again
    svc.create_project("LOCAL", "Shop (a local copy)", {})
    area = svc.create_area("LOCAL", "Checkout").key
    _test(svc, "LOCAL", "Pay by card", [("Add a book to the basket", "The basket shows one item"),
                                        ("Pay with a valid card", "The order is confirmed")], area)
    _test(svc, "LOCAL", "Download an invoice", [("Open an order", "An invoice link is shown")], area)
    _rule(svc, "LOCAL", ("Invoices", "An invoice is available as soon as an order is paid"), area)
    before = len(_marks(svc))
    file = tmp_path / "local.assay"
    backup(svc, file, ["LOCAL"], False)

    out = run("import", str(file), "--into-project", "SHOP")
    [p] = out["projects"]
    assert p["status"] == "applied" and p["dst"] == "SHOP"
    assert p["source_archive"]["note"] == f"merged into SHOP on {_today()}"
    assert _archived(svc.db, "LOCAL") == f"merged into SHOP on {_today()}"  # the old project is archived, never a target
    assert _archived(svc.db, "SHOP") is None
    assert len(svc.list_tests("SHOP")) == 7  # 5 + the two copies, which have fresh ids and the next keys
    assert len(svc.list_knowledge("SHOP")) == 13
    assert len(_marks(svc)) > before  # "Pay by card" looks like the two that were there
    assert any(m["kind"] == "test" and _titles(m) == ("Pay by card", "Pay by card") for m in _marks(svc)[before:])
    # nothing is imported into the archived project any more
    refused = run("import", str(file), "--into-project", "LOCAL", ok=False)
    assert "archived" in refused["error"]["message"]
