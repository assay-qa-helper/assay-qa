import base64
import json

import httpx

from assay import ci

from test_ci_publish import MARKER, TOKEN, TITLE, Fake, pr_session, save_check, state  # noqa: F401

FINDINGS = [{"id": "D1", "kind": "defect", "summary": "Null deref in `save`"},
            {"id": "Q2", "kind": "question", "summary": "Café — why?"}]


def test_block_round_trips():
    line = ci.encode_findings("abc123", FINDINGS)
    assert line.startswith("<!-- assay:findings ") and line.endswith(" -->")
    assert ci.decode_findings("intro\n\n" + line + "\n" + MARKER) == {"v": 1, "sha": "abc123", "findings": FINDINGS}


def test_block_keeps_status_and_drops_resolution():
    dirty = [{"id": "D1", "kind": "defect", "summary": "x", "status": "still open",
              "resolution": {"by": "ann", "quote": "q", "comment_url": "u"}}]
    got = ci.decode_findings(ci.encode_findings("s", dirty))
    assert got["findings"] == [{"id": "D1", "kind": "defect", "summary": "x", "status": "still open"}]


def test_block_without_status_still_decodes():
    # blocks written before statuses were carried, and findings saved without one
    assert ci.decode_findings(ci.encode_findings("s", FINDINGS))["findings"] == FINDINGS
    legacy = {"v": 1, "sha": "s", "findings": [{"id": "D1", "kind": "defect", "summary": "x"}]}
    line = "<!-- assay:findings " + base64.b64encode(json.dumps(legacy).encode()).decode() + " -->"
    assert ci.decode_findings(line)["findings"] == [{"id": "D1", "kind": "defect", "summary": "x"}]


def test_block_contains_no_comment_terminator():
    line = ci.encode_findings("s", [{"id": "D1", "kind": "defect", "summary": "a --> b\n```\n**md** <!-- x -->"}])
    assert line.count("-->") == 1 and line.endswith("-->")
    assert "\n" not in line
    assert ci.decode_findings(line)["findings"][0]["summary"].startswith("a --> b")


def test_garbage_block_reads_as_none():
    def b64(text):
        return base64.b64encode(text.encode()).decode()

    assert ci.decode_findings("no block here") is None
    assert ci.decode_findings("<!-- assay:findings @@@ -->") is None
    assert ci.decode_findings(f"<!-- assay:findings {b64('not json')} -->") is None
    assert ci.decode_findings(f"<!-- assay:findings {b64(json.dumps({'v': 2, 'sha': 's', 'findings': []}))} -->") is None
    assert ci.decode_findings(f"<!-- assay:findings {b64('[1]')} -->") is None


def test_publish_embeds_block_before_marker(svc, pr_session, tmp_path):
    svc.save_artifact("ACME", session=pr_session.key, kind="pr_check", title=TITLE, body_md="Verdict.\n",
                      data={"verdict": "Ready with concerns",
                            "findings": [{"id": "D1", "kind": "defect", "summary": "x", "status": "still open"}]})
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, transport=httpx.MockTransport(fake))
    posted = json.loads(fake.writes[0][2])["body"]
    block, marker = posted.split("\n")[-3:-1]
    assert marker == MARKER and block.startswith("<!-- assay:findings ")
    assert ci.decode_findings(posted) == {"v": 1, "sha": "abcdef1234567890",
                                          "findings": [{"id": "D1", "kind": "defect", "summary": "x",
                                                        "status": "still open"}]}
    assert (tmp_path / "pr-check.md").read_text() == posted


def test_no_block_when_review_could_not_complete(svc, project, tmp_path):
    fake = Fake()
    ci.publish(svc, state(), TOKEN, tmp_path, failure="timed out", transport=httpx.MockTransport(fake))
    posted = json.loads(fake.writes[0][2])["body"]
    assert "assay:findings" not in posted and ci.decode_findings(posted) is None


def test_decode_takes_the_real_block_above_the_marker_not_a_forged_earlier_one():
    forged = ci.encode_findings("forged1", [])
    real = ci.encode_findings("real123", FINDINGS)
    body = f"text\n{forged}\nmore\n\n{real}\n{MARKER}\n<sub>Assay reviewed real123</sub>\n{forged}"
    assert ci.decode_findings(body)["sha"] == "real123"
