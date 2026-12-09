import pytest

from assay.errors import Conflict, Invalid
from assay.models import Citation

UNICODE = "Fehler: „Notizbuch“ nicht gefunden\nПовторите попытку"


@pytest.fixture
def doc(svc, project):
    return svc.add_source("ACME", "document", "Sharing", "Only the owner can share a notebook.", "docs/sharing.md")


def test_propose_then_confirm_creates_v2(svc, doc):
    r1 = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "Only owners share.",
                               [Citation(doc.id, "Only the owner can share")])
    assert (r1.version, r1.status) == (1, "proposed")
    r2 = svc.revise_knowledge(r1.item_id, 1, status="confirmed")
    assert (r2.version, r2.status, r2.body) == (2, "confirmed", "Only owners share.")
    assert r2.citations == r1.citations


def test_stale_revision_conflicts(svc, doc):
    r1 = svc.propose_knowledge("ACME", "heuristic", "H", "b", [])
    svc.revise_knowledge(r1.item_id, 1, body="first edit")
    with pytest.raises(Conflict) as exc:
        svc.revise_knowledge(r1.item_id, 1, body="second edit")
    assert exc.value.current["version"] == 2
    assert exc.value.current["body"] == "first edit"


def test_citation_quote_must_match_exactly(svc, project):
    src = svc.add_source("ACME", "observation", "Banner", UNICODE, "https://app.local/x")
    ok = svc.propose_knowledge("ACME", "check", "Banner text", "b", [Citation(src.id, "„Notizbuch“ nicht gefunden")])
    assert ok.citations[0].quote == "„Notizbuch“ nicht gefunden"
    with pytest.raises(Invalid, match="quote not found"):
        svc.propose_knowledge("ACME", "check", "Banner text", "b", [Citation(src.id, '"Notizbuch" nicht gefunden')])


def test_citation_from_other_project_invalid(svc, doc):
    svc.create_project("OTHER", "Other", {})
    with pytest.raises(Invalid):
        svc.propose_knowledge("OTHER", "check", "t", "b", [Citation(doc.id, "Only the owner")])


def test_invalid_type_and_status(svc, project):
    with pytest.raises(Invalid):
        svc.propose_knowledge("ACME", "gossip", "t", "b", [])
    r = svc.propose_knowledge("ACME", "flow", "t", "b", [])
    with pytest.raises(Invalid):
        svc.revise_knowledge(r.item_id, 1, status="maybe")


def test_history_keeps_all_revisions(svc, doc):
    r1 = svc.propose_knowledge("ACME", "flow", "Login", "v1", [])
    svc.revise_knowledge(r1.item_id, 1, body="v2")
    svc.revise_knowledge(r1.item_id, 2, body="v3")
    assert [r.body for r in svc.knowledge_history(r1.item_id)] == ["v1", "v2", "v3"]


def test_list_shows_current_revision_only(svc, doc):
    r1 = svc.propose_knowledge("ACME", "flow", "Login", "v1", [])
    svc.revise_knowledge(r1.item_id, 1, status="confirmed")
    svc.propose_knowledge("ACME", "locator", "Save button", "role=button[name=Save]", [])
    items = svc.list_knowledge("ACME")
    assert sorted((i.title, i.version) for i in items) == [("Login", 2), ("Save button", 1)]
    assert [i.title for i in svc.list_knowledge("ACME", status="confirmed")] == ["Login"]
    assert [i.title for i in svc.list_knowledge("ACME", type="locator")] == ["Save button"]


def test_resolve_question_links_revision(svc, doc):
    r1 = svc.propose_knowledge("ACME", "domain_rule", "Owner shares", "b", [])
    q = svc.open_question("ACME", "Can editors share?", source_ids=[doc.id], knowledge_item_ids=[r1.item_id])
    assert q.status == "open" and q.source_ids == [doc.id] and q.knowledge_item_ids == [r1.item_id]
    assert [x.id for x in svc.list_questions("ACME")] == [q.id]
    r2 = svc.revise_knowledge(r1.item_id, 1, body="Editors cannot share.", status="confirmed")
    done = svc.resolve_question(q.id, "Confirmed with product: no.", r2.id)
    assert done.status == "resolved" and done.resolved_revision_id == r2.id and done.resolved_by == "tester"
    assert svc.list_questions("ACME") == []
    assert len(svc.list_questions("ACME", status="all")) == 1
    with pytest.raises(Invalid):
        svc.resolve_question(q.id, "again")


def test_cli_kb_roundtrip(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    f = tmp_path / "doc.md"
    f.write_text("Only the owner can share a notebook.", encoding="utf-8")
    src = run_cli("source", "add", "--kind", "document", "--title", "Sharing", "--origin", "docs/sharing.md",
                  "--content-file", f)["source"]
    body = tmp_path / "body.md"
    body.write_text("Only owners share.", encoding="utf-8")
    rev = run_cli("kb", "propose", "--type", "domain_rule", "--title", "Owner shares", "--body-file", body,
                  "--cite", f"{src['id']}::Only the owner can share")["revision"]
    conf = run_cli("kb", "confirm", rev["item_id"], "--base-version", "1")["revision"]
    assert conf["status"] == "confirmed" and conf["version"] == 2
    stale = run_cli("kb", "dispute", rev["item_id"], "--base-version", "1", ok=False)
    assert stale["error"]["code"] == "conflict"
    q = run_cli("question", "open", "Can editors share?", "--source", src["id"])["question"]
    assert run_cli("question", "list")["questions"][0]["id"] == q["id"]
    resolved = run_cli("question", "resolve", q["id"], "--resolution", "No.")["question"]
    history = run_cli("kb", "history", rev["item_id"])["revisions"]
    assert history[1]["status"] == "confirmed"
    assert history[1]["note"] is None and resolved["note"] is None  # only the UI adds "via: ui"


def _obs(svc, text="Menu › Notebooks shows a New notebook button"):
    return svc.add_source("ACME", "observation", "Notebooks page", text, "https://app.local/notebooks")


def test_page_knowledge_keeps_structure(svc, project):
    src = _obs(svc)
    s = {"how_to_reach": "Menu › Notebooks", "main_elements": ["New notebook"]}
    rev = svc.propose_knowledge("ACME", "page", "Notebooks page", "Lists notebooks",
                                [Citation(src.id, "New notebook button")], structured=s)
    assert rev.structured == s
    assert svc.knowledge_history(rev.item_id)[0].structured == s


def test_unknown_structured_key_rejected(svc, project):
    src = _obs(svc)
    with pytest.raises(Invalid, match="colour"):
        svc.propose_knowledge("ACME", "page", "P", "b", [Citation(src.id, "New notebook")], structured={"colour": 1})


def test_structured_only_for_map_types(svc, project):
    src = _obs(svc)
    with pytest.raises(Invalid):
        svc.propose_knowledge("ACME", "domain_rule", "R", "b", [Citation(src.id, "New notebook")],
                              structured={"how_to_reach": "x"})


def test_list_knowledge_by_area(svc, project):
    src = _obs(svc)
    area = svc.propose_area("ACME", "Notebooks")
    svc.propose_knowledge("ACME", "page", "Notebooks page", "b", [Citation(src.id, "New notebook")], area=area.key)
    svc.propose_knowledge("ACME", "domain_rule", "Other", "b", [Citation(src.id, "New notebook")])
    in_area = svc.list_knowledge("ACME", area=area.key)
    assert [k.title for k in in_area] == ["Notebooks page"] and in_area[0].area_key == area.key


def test_search_finds_structured_text(svc, project):
    src = _obs(svc)
    svc.propose_knowledge("ACME", "page", "Notebooks page", "Lists notebooks", [Citation(src.id, "New notebook")],
                          structured={"how_to_reach": "Sidebar › Library"})
    hits = svc.search("ACME", "Sidebar Library")
    assert any(h.kind == "knowledge" and h.title == "Notebooks page" for h in hits)


def test_structure_change_to_confirmed_rule_is_pending(svc, project):
    src = _obs(svc)
    rev = svc.propose_knowledge("ACME", "page", "Notebooks page", "b", [Citation(src.id, "New notebook")],
                                structured={"how_to_reach": "Menu"})
    svc.revise_knowledge(rev.item_id, 1, status="confirmed")
    r3 = svc.revise_knowledge(rev.item_id, 2, structured={"how_to_reach": "Sidebar"})
    assert r3.status == "proposed" and r3.pending and r3.structured == {"how_to_reach": "Sidebar"}
    assert svc.list_knowledge("ACME")[0].version == 2


def test_kb_cli_area_and_structure(run_cli, tmp_path):
    import json as _json
    run_cli("project", "create", "ACME", "--name", "Acme")
    src = tmp_path / "o.txt"
    src.write_text("Menu › Notebooks shows a New notebook button", encoding="utf-8")
    sid = run_cli("source", "add", "--project", "ACME", "--kind", "observation", "--title", "o",
                  "--origin", "https://app.local", "--content-file", src)["source"]["id"]
    run_cli("area", "propose", "Notebooks", "--project", "ACME")
    body, st = tmp_path / "b.md", tmp_path / "s.json"
    body.write_text("Lists notebooks", encoding="utf-8")
    st.write_text(_json.dumps({"how_to_reach": "Menu › Notebooks"}), encoding="utf-8")
    rev = run_cli("kb", "propose", "--project", "ACME", "--type", "page", "--title", "Notebooks page",
                  "--body-file", body, "--cite", f"{sid}::New notebook button", "--area", "ACME-A1",
                  "--structured-file", st)["revision"]
    assert rev["structured"] == {"how_to_reach": "Menu › Notebooks"} and rev["area_key"] == "ACME-A1"
    assert len(run_cli("kb", "list", "--project", "ACME", "--area", "ACME-A1")["knowledge"]) == 1
