import pytest

from assay.errors import Conflict, Invalid

UNICODE = "Fehler: „Notizbuch“ nicht gefunden\nПовторите попытку"


def test_project_key_validated(svc):
    with pytest.raises(Invalid):
        svc.create_project("acme", "lower case", {})
    with pytest.raises(Invalid):
        svc.create_project("A", "too short", {})
    assert svc.create_project("ACME2", "ok", {}).key == "ACME2"


def test_project_settings_stale_base_conflicts(svc, project):
    p2 = svc.update_project_settings("ACME", 1, {"browser_driver": "cli"})
    assert p2.settings_version == 2
    with pytest.raises(Conflict) as exc:
        svc.update_project_settings("ACME", 1, {"browser_driver": "mcp"})
    assert exc.value.current["settings_version"] == 2


def test_source_is_immutable(svc, project):
    a = svc.add_source("ACME", "document", "Doc", "same", "docs/a.md")
    b = svc.add_source("ACME", "document", "Doc", "same", "docs/a.md")
    assert a.id != b.id
    assert not hasattr(svc, "update_source")


def test_unicode_source_roundtrip_and_exact_citation(svc, project):
    src = svc.add_source("ACME", "observation", "Error banner", UNICODE, "https://app.local/notebooks")
    assert svc.get_source(src.id).content == UNICODE


def test_invalid_source_kind(svc, project):
    with pytest.raises(Invalid):
        svc.add_source("ACME", "rumour", "t", "c", "o")


def test_search_finds_source_by_word(svc, project):
    svc.add_source("ACME", "document", "Sharing rules", "Only the owner can share a notebook.", "docs/sharing.md")
    svc.add_source("ACME", "document", "Export", "Notebooks export as Markdown.", "docs/export.md")
    hits = svc.search("ACME", "notebook owner")
    assert [h.title for h in hits] == ["Sharing rules"]
    assert hits[0].kind == "source"


def test_cli_project_and_source(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme Notes")
    run_cli("project", "use", "ACME")
    f = tmp_path / "c.md"
    f.write_text(UNICODE, encoding="utf-8")
    out = run_cli("source", "add", "--kind", "document", "--title", "T", "--origin", "o", "--content-file", f)
    shown = run_cli("source", "show", out["source"]["id"])
    assert shown["source"]["content"] == UNICODE
    assert run_cli("project", "set", "ACME", "browser_driver", "mcp", "--base-version", "1")["project"]["settings"] == {"browser_driver": "mcp"}


def test_cli_kb_search(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    assert run_cli("kb", "search", "anything")["hits"] == []


def test_project_set_accepts_json_objects_and_lists(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "environments.prod", '{"url": "https://app.example.test", "exploration": "allowed"}',
            "--base-version", 1)
    run_cli("project", "set", "ACME", "bugs.priority.values", '["Critical", "Major"]', "--base-version", 2)
    s = run_cli("project", "show", "ACME")["project"]["settings"]
    assert s["environments"]["prod"] == {"url": "https://app.example.test", "exploration": "allowed"}
    assert s["bugs"]["priority"]["values"] == ["Critical", "Major"]
    run_cli("project", "set", "ACME", "x.note", "{not json", "--base-version", 3, ok=False)
