from pathlib import Path

import pytest

from assay import kbimport
from assay.errors import Invalid

FIXTURE = Path(__file__).parent / "fixtures" / "kb" / "canonical"


def test_import_maps_categories(svc, project):
    result = kbimport.import_tree(svc, "ACME", FIXTURE)
    assert result["imported"] == 5
    by_title = {k.title: k for k in svc.list_knowledge("ACME")}
    assert by_title["Empty states"].type == "heuristic"
    assert by_title["Share a notebook"].type == "flow"
    assert by_title["Share button"].type == "locator"
    assert by_title["sharing"].type == "help_doc"
    assert by_title["Only owners share"].type == "domain_rule"
    assert all(k.status == "proposed" for k in by_title.values())
    assert all(len(k.citations) == 1 for k in by_title.values())


def test_credentials_never_imported(svc, project):
    result = kbimport.import_tree(svc, "ACME", FIXTURE)
    skipped = {Path(s["path"]).name: s["reason"] for s in result["skipped"]}
    assert "credentials are never imported" in skipped["aliases.md"]
    assert "README.md" in skipped
    assert not svc.search("ACME", "not-a-real-password")


def test_reimport_unchanged_is_skipped(svc, project):
    kbimport.import_tree(svc, "ACME", FIXTURE)
    again = kbimport.import_tree(svc, "ACME", FIXTURE)
    assert again["imported"] == 0
    assert sum(1 for s in again["skipped"] if s["reason"] == "already imported") == 5


def test_ingest_rejects_pdf(svc, project, tmp_path):
    pdf = tmp_path / "spec.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    with pytest.raises(Invalid):
        kbimport.ingest_document(svc, "ACME", pdf)


def test_ingest_markdown_title_from_heading(svc, project, tmp_path):
    md = tmp_path / "spec.md"
    md.write_text("# Sharing spec\n\nOnly the owner can share.", encoding="utf-8")
    src = kbimport.ingest_document(svc, "ACME", md)
    assert (src.kind, src.title, src.origin) == ("document", "Sharing spec", str(md.resolve()))


def test_cli_ingest_and_import(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    md = tmp_path / "a.txt"
    md.write_text("plain text spec", encoding="utf-8")
    assert run_cli("kb", "ingest", md, "--title", "A")["source"]["title"] == "A"
    assert run_cli("kb", "import", FIXTURE)["imported"] == 5
