from pathlib import Path

from assay.html_redact import redact_html

FIX = Path(__file__).parent / "fixtures" / "html"


def red(name):
    return redact_html((FIX / name).read_text())


def test_redact_strips_scripts():
    out = red("scripts.html")
    assert "<script" not in out and "SECRET_SCRIPT_TEXT" not in out and "a.js" not in out
    assert "after" in out


def test_redact_clears_inputs_keeps_buttons():
    out = red("inputs.html")
    for gone in ("alice-typed", "hunter2-pass", "hidden-csrf-value", "private notes text"):
        assert gone not in out
    assert 'value="Save"' in out


def test_redact_masks_url_tokens_and_meta():
    out = red("tokens.html")
    assert out.count("token=%5Bredacted%5D") == 3 and out.count("q=shoes") == 3
    assert "abc123" not in out and "meta-secret-abc" not in out
    assert 'content="[redacted]"' in out


def test_redact_masks_formaction_poster_object_ping_and_meta_refresh():
    out = red("urls.html")
    for gone in ("refresh111", "formaction222", "poster333", "object444", "ping555", "ping666"):
        assert gone not in out, gone
    assert out.count("token=%5Bredacted%5D") == 6 and out.count("q=shoes") == 6
    assert 'content="5; url=https://x.test/next?' in out


def test_redact_removes_handlers():
    out = red("handlers.html")
    assert "steal" not in out and "srcdoc" not in out and "onclick" not in out and "onload" not in out
    assert 'href="#"' in out


def test_redact_unclosed_script():
    out = red("malformed.html")
    assert "Visible" in out and "SCRIPT_TAIL" not in out and "after the unclosed" not in out


def test_redact_keeps_text_and_entities():
    out = red("scripts.html")
    assert "Hello &amp; welcome" in out and "<!-- keep me -->" in out and "<!doctype html>" in out.lower()
