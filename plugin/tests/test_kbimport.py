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


def _docx(path, paragraphs, table=None):
    import zipfile

    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = ""
    for style, text in paragraphs:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body += f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"
    if table:
        body += "<w:tbl>" + "".join(
            "<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in row) + "</w:tr>"
            for row in table) + "</w:tbl>"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document {w}><w:body>{body}</w:body></w:document>")


def test_ingest_csv_checklist_verbatim(svc, project, tmp_path):
    csv = tmp_path / "release-checklist.csv"
    csv.write_text("Area,Check\nCheckout,Each delivery option shows its fee\n", encoding="utf-8")
    src = kbimport.ingest_document(svc, "ACME", csv)
    assert "Each delivery option shows its fee" in src.content
    assert src.title == "release-checklist"


def test_ingest_html_export_becomes_readable_text(svc, project, tmp_path):
    page = tmp_path / "checkout-help.html"
    page.write_text("<html><head><title>Checkout help</title><style>p{color:red}</style>"
                    "<script>alert(1)</script></head><body><h1>Checkout</h1><p>Pick a delivery &amp; slot.</p>"
                    "<ul><li>Leave at the door</li><li>Hand it to me</li></ul>"
                    "<table><tr><td>Option</td><td>Fee</td></tr><tr><td>Express</td><td>4.99</td></tr></table>"
                    "</body></html>", encoding="utf-8")
    src = kbimport.ingest_document(svc, "ACME", page)
    assert src.title == "Checkout help"
    assert "# Checkout" in src.content and "Pick a delivery & slot." in src.content
    assert "- Leave at the door" in src.content and "- Hand it to me" in src.content
    assert "Express | 4.99" in src.content
    assert "alert" not in src.content and "color:red" not in src.content
    assert src.metadata["converted_from"] == "html"


def test_ingest_word_document(svc, project, tmp_path):
    doc = tmp_path / "Payments guide.docx"
    _docx(doc, [("Heading1", "Payments"), (None, "Cards are charged on delivery.")],
          table=[["Method", "Refund"], ["Card", "5 days"]])
    src = kbimport.ingest_document(svc, "ACME", doc)
    assert "# Payments" in src.content and "Cards are charged on delivery." in src.content
    assert "Card | 5 days" in src.content
    assert src.title == "Payments" and src.metadata["converted_from"] == "docx"


def test_ingest_same_file_twice_reuses_the_source(svc, project, tmp_path):
    md = tmp_path / "a.md"
    md.write_text("one", encoding="utf-8")
    first = kbimport.ingest_document(svc, "ACME", md)
    assert kbimport.ingest_document(svc, "ACME", md).id == first.id
    md.write_text("two", encoding="utf-8")
    assert kbimport.ingest_document(svc, "ACME", md).id != first.id


def test_ingest_folder(svc, project, tmp_path):
    (tmp_path / "docs" / "sub").mkdir(parents=True)
    (tmp_path / "docs" / "a.md").write_text("# A\n\nalpha", encoding="utf-8")
    (tmp_path / "docs" / "sub" / "b.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (tmp_path / "docs" / "c.pdf").write_bytes(b"%PDF-1.7")
    (tmp_path / "docs" / ".hidden.md").write_text("no", encoding="utf-8")
    result = kbimport.ingest_folder(svc, "ACME", tmp_path / "docs")
    assert sorted(i["path"] for i in result["ingested"]) == ["a.md", "sub/b.csv"]
    assert result["skipped"] == [{"path": "c.pdf", "reason": "PDF is not supported; export it as Markdown, text, HTML or Word"}]
    again = kbimport.ingest_folder(svc, "ACME", tmp_path / "docs")
    assert again["ingested"] == [] and len(again["unchanged"]) == 2


def test_cli_ingest_folder(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    (tmp_path / "a.md").write_text("alpha", encoding="utf-8")
    assert len(run_cli("kb", "ingest", tmp_path)["ingested"]) == 1
