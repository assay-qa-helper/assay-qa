import re

import pytest

from conftest import pass_step, pass_steps, start_video
from assay import report
from assay.errors import Invalid
from assay.models import Citation, Step


@pytest.fixture
def data(svc, tmp_path):
    svc.create_project("DEMO", "Demo shop", {"environments": {"staging": "https://app.local"}, "roles": {"member": {}}})
    area = svc.propose_area("DEMO", "Checkout")
    doc = svc.add_source("DEMO", "document", "Delivery", "Express costs 4.90.", "docs/delivery.md")
    src = svc.add_source("DEMO", "observation", "Checkout", "Delivery: Standard, Express, Scheduled", "https://app.local/c")
    svc.propose_knowledge("DEMO", "page", "Checkout", "b", [Citation(src.id, "Delivery: Standard")], area=area.key,
                          structured={"controls": [{"name": "Delivery option", "kind": "choice",
                                                    "options": ["Standard", "Express", "Scheduled"]}]})
    t = svc.draft_test("DEMO", "Express delivery changes the fee", "Cart has 1 item",
                       [Step("Choose Express", "Fee shows 4.90", "rule", f"{doc.id}::Express costs 4.90"),
                        Step("Open <script>alert(1)</script>", "Nothing breaks", "observed")], area_ref=area.key)
    svc.approve_test(t.key, 1, accept_observed=True)
    run = svc.start_run(t.key, 1, "staging", driver="cli")
    shot, video, net = tmp_path / "s1.png", tmp_path / "run.webm", tmp_path / "network.txt"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 16)
    video.write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 16)
    net.write_text("POST /api/quote 500 Internal Server Error\n<b>raw</b>", encoding="utf-8")
    svc.add_evidence(run.id, shot, "step 1: fee after Express")
    svc.add_evidence(run.id, video, "video of the run")
    svc.add_evidence(run.id, net, "failed network requests")
    svc.finish_run(run.id, "Fee showed 5.90", "fail", ["Fee was 5.90, expected 4.90"])
    svc.open_question("DEMO", "Is Express 4.90 or 5.90?", knowledge_item_ids=[])
    return {"area": area.key, "test": t.key, "run": run.id}


def test_area_report_has_tests_runs_evidence_and_coverage(svc, data, qa_home):
    out = report.build(svc, "area", data["area"])
    html = out.read_text(encoding="utf-8")
    assert out.name == "index.html" and out.parent.parent == qa_home / "reports"
    assert data["test"] in html and "Express delivery changes the fee" in html
    assert "Express costs 4.90" in html  # the quote a rule-based step rests on
    assert "observed" in html and "fail" in html and "Fee was 5.90, expected 4.90" in html
    assert re.search(r'<img [^>]*src="evidence/[0-9a-f]{12}\.png"', html)
    assert re.search(r'<video [^>]*src="evidence/[0-9a-f]{12}\.webm"', html)
    assert "POST /api/quote 500" in html and "&lt;b&gt;raw&lt;/b&gt;" in html
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "Scheduled" in html and "no test" in html  # coverage gap
    for f in (out.parent / "evidence").iterdir():
        assert f.stat().st_size > 0


def test_test_and_run_reports(svc, data):
    assert data["test"] in report.build(svc, "test", data["test"]).read_text(encoding="utf-8")
    html = report.build(svc, "run", str(data["run"])).read_text(encoding="utf-8")
    assert "Fee showed 5.90" in html and "video of the run" in html


def test_story_report_and_unknown_scope(svc, data):
    svc.draft_test("DEMO", "Story test", "", [Step("a", "b")], story_ref="DEMO-1")
    assert "Story test" in report.build(svc, "story", "DEMO-1").read_text(encoding="utf-8")
    with pytest.raises(Invalid):
        report.build(svc, "galaxy", "x")


def test_report_cli(run_cli, svc, data):
    out = run_cli("report", "area", data["area"])
    assert out["path"].endswith("index.html") and out["tests"] == 1


def test_report_summary_collapsible_carousel_and_network(svc, data, tmp_path):
    import json as _json
    from assay import network
    import shutil as _sh
    from pathlib import Path as _P
    passed = svc.draft_test("DEMO", "Standard delivery", "", [Step("Choose Standard", "Fee shows", "observed")],
                            area_ref=data["area"])
    svc.approve_test(passed.key, 1, accept_observed=True)
    r = svc.start_run(passed.key, 1, "staging")
    shots = []
    for i in (1, 2):
        s = tmp_path / f"p{i}.png"
        s.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([i]) * 16)
        svc.add_evidence(r.id, s, f"step {i}", 1 if i == 1 else None)
    raw = tmp_path / "net"
    _sh.copytree(_P(__file__).parent / "fixtures" / "network", raw)
    nf = tmp_path / "network.json"
    nf.write_text(_json.dumps(network.build(raw)))
    svc.add_evidence(r.id, nf, "network: 2 requests, 2 failed")
    start_video(svc, r.id)
    svc.record_step(r.id, 1, "passed", "the fee showed")
    svc.finish_run(r.id, "ok", "pass")
    html = report.build(svc, "area", data["area"]).read_text(encoding="utf-8")
    assert "1 passed" in html and "1 failed" in html
    assert re.search(rf'<details class="test" id="{data["test"]}" open>', html)  # failed test opens
    assert re.search(rf'<details class="test" id="{passed.key}">', html)         # passed test collapsed
    assert 'class="carousel"' in html and "1 / 2" in html and "2 / 2" in html
    assert "POST" in html and "/api/quote" in html and "500" in html
    assert "&quot;delivery&quot;: &quot;express&quot;" in html  # pretty-printed request body
    assert "[redacted, 23 chars]" in html and "secret-token-123" not in html


def test_report_reads_evidence_through_the_store_not_the_stored_path(svc, data, db):
    from assay import paths

    with db.connect() as conn:
        conn.execute("update evidence set path = '/elsewhere/machine/' || id")  # rows recorded on another machine
    import shutil
    shutil.rmtree(paths.evidence_dir())  # and no cache here: the bytes come from the database
    out = report.build(svc, "run", str(data["run"]))
    html = out.read_text(encoding="utf-8")
    copied = {f.suffix: f.read_bytes() for f in (out.parent / "evidence").iterdir()}
    assert copied[".png"] == b"\x89PNG\r\n\x1a\n" + b"\0" * 16
    assert copied[".webm"].startswith(b"\x1aE\xdf\xa3")
    assert "POST /api/quote 500" in html and "(missing)" not in html
