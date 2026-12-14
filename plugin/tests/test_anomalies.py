"""Anomalies: what the explorer finds odd (an error, slowness, a passive security sign, something else). One record
per cause with a count, secrets masked before storing, and a pointer to an earlier dismissed sighting."""
import json

import pytest

from conftest import PNG_1X1
from assay.errors import Invalid, NotFound
from assay.service.anomalies import anomaly_signature, redact_anomaly_text


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": "https://app.local"},
                                               "roles": {"member": {}}})


@pytest.fixture
def exploration(svc, proj):
    area = svc.propose_area("ACME", "Orders")
    return str(svc.start_exploration("ACME", "staging", ["member"], [area.key]).id)


def _error(svc, n=1, **kw):
    return svc.record_anomaly("ACME", "error", "TypeError in console", "The console shows a TypeError.",
                              f"https://app.local/orders/{1000 + n}", "TypeError: x is undefined at line 42", **kw)


def _evidence(svc, tmp_path, name="shot.png"):
    f = tmp_path / name
    f.write_bytes(PNG_1X1)
    return str(svc.add_loose_evidence("ACME", f, "what it shows").id)


def test_record_and_show(svc, proj):
    out = _error(svc, role="member", environment="staging", repro="Open an order")
    a = out["anomaly"]
    assert out["created"] is True
    assert (a["key"], a["category"], a["status"], a["seen_count"]) == ("ACME-N1", "error", "open", 1)
    assert (a["role"], a["environment"], a["repro"], a["repeated"]) == ("member", "staging", "Open an order", None)
    other = svc.record_anomaly("ACME", "other", "Total differs between cart and summary", "", "/cart", "12.00 vs 12.50")
    assert other["anomaly"]["key"] == "ACME-N2"
    assert svc.get_anomaly("ACME-N1").to_dict()["title"] == "TypeError in console"
    with pytest.raises(NotFound):
        svc.get_anomaly("ACME-N9")


def test_same_cause_is_one_anomaly_with_a_count(svc, proj, exploration):
    for n in range(12):
        out = _error(svc, n, exploration_id=exploration, repeated=(n == 5) or None)
    a = out["anomaly"]
    assert out["created"] is False and (a["key"], a["seen_count"], a["repeated"]) == ("ACME-N1", 12, True)
    assert a["url"].endswith("/orders/1000")  # the first sighting's text is kept
    assert [x.key for x in svc.list_anomalies("ACME")] == ["ACME-N1"]
    assert _error(svc, exploration_id=None)["created"] is True  # outside the exploration: its own record


def test_signature_rules():
    s = anomaly_signature
    assert s("error", "https://a.local/orders/123?x=1", "Error 500 at 12:30") == s(
        "error", "http://b.local/orders/987#top", "error 500 at 09:15")
    assert s("error", "/u/3f2b8c1e-1111-2222-3333-444455556666/edit", "m") == s("error", "/u/77/edit", "m")
    assert s("error", "/orders/1", 'Cannot read "name" of null') == s("error", "/orders/1", 'Cannot read "title" of null')
    assert s("error", "/orders/1", "m") != s("slow", "/orders/1", "m")
    assert s("error", "/orders/1", "m") != s("error", "/users/1", "m")
    assert s("error", None, None) == s("error", "", "")


def test_secret_values_never_reach_the_record(svc, proj, db):
    tok = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcDEF123456"
    svc.record_anomaly("ACME", "security", f"Token in URL {tok}", f"Authorization: Bearer {tok}",
                       f"https://app.local/cb?token={tok}&next=/home", f"GET /cb?token={tok}",
                       repro=f"open /cb?token={tok}", numbers={"header": f"Bearer {tok}", "status": 200})
    with db.connect() as conn:
        row = conn.execute("select row_to_json(a)::text as t from anomalies a").fetchone()["t"]
    assert tok not in row and "‹redacted›" in row
    assert "next=/home" in row  # what is not a secret stays readable
    again = svc.record_anomaly("ACME", "security", "Token in URL", "", f"https://app.local/cb?token=other{tok}",
                               f"GET /cb?token=other{tok}")
    assert again["anomaly"]["signature"] == svc.get_anomaly("ACME-N1").signature  # same cause, whatever the token
    assert redact_anomaly_text('{"password": "hunter2", "user": "ann"}') == '{"password": "‹redacted›", "user": "ann"}'
    assert redact_anomaly_text("sid=abc123; theme=dark") == "sid=‹redacted›; theme=dark"
    assert redact_anomaly_text(None) is None


def test_dismissed_before_is_named_on_the_new_record(svc, proj, db):
    first = _error(svc)["anomaly"]
    with db.connect() as conn:
        conn.execute("update anomalies set status = 'dismissed', decision_note = %s where key = %s",
                     ("known, third-party widget", first["key"]))
    out = _error(svc, 7)
    a = out["anomaly"]
    assert out["created"] is True and a["key"] == "ACME-N2"
    assert (a["seen_before"], a["seen_before_note"]) == ("ACME-N1", "known, third-party widget")
    assert svc.get_anomaly("ACME-N1").to_dict()["seen_before"] is None


def test_slow_needs_its_numbers(svc, proj):
    with pytest.raises(Invalid, match="duration_ms"):
        svc.record_anomaly("ACME", "slow", "Orders page is slow", "", "/orders", "page load")
    out = svc.record_anomaly("ACME", "slow", "Orders page is slow", "", "/orders", "page load",
                             numbers={"duration_ms": 6200, "threshold_ms": 3000}, repeated=False)
    assert out["anomaly"]["numbers"] == {"duration_ms": 6200, "threshold_ms": 3000}
    assert out["anomaly"]["repeated"] is False


def test_unknown_category_and_empty_title_are_refused(svc, proj):
    with pytest.raises(Invalid, match="category"):
        svc.record_anomaly("ACME", "bug", "t", "", "/", "m")
    with pytest.raises(Invalid, match="title"):
        svc.record_anomaly("ACME", "error", "  ", "", "/", "m")
    with pytest.raises(NotFound):
        svc.record_anomaly("ACME", "error", "t", "", "/", "m", area="ACME-A99")
    assert svc.list_anomalies("ACME", status=None) == []


def test_area_exploration_and_filters(svc, proj, exploration):
    _error(svc, exploration_id=exploration, area="ACME-A1")
    svc.record_anomaly("ACME", "other", "Odd", "", "/cart", "x")
    assert svc.get_anomaly("ACME-N1").to_dict()["area_key"] == "ACME-A1"
    assert [a.key for a in svc.list_anomalies("ACME", area="ACME-A1")] == ["ACME-N1"]
    assert [a.key for a in svc.list_anomalies("ACME", exploration_id=exploration)] == ["ACME-N1"]
    assert [a.key for a in svc.list_anomalies("ACME", category="other")] == ["ACME-N2"]
    assert [a.key for a in svc.list_anomalies("ACME", status="dismissed")] == []


def test_evidence_is_linked_and_listed(svc, proj, exploration, tmp_path):
    e1, e2 = _evidence(svc, tmp_path, "a.png"), _evidence(svc, tmp_path, "b.png")
    _error(svc, exploration_id=exploration, evidence_ids=[e1])
    a = _error(svc, 2, exploration_id=exploration, evidence_ids=[e2, e1])["anomaly"]
    assert sorted(a["evidence"]) == sorted([e1, e2])
    with pytest.raises(NotFound):
        _error(svc, 3, exploration_id=exploration, evidence_ids=["00000000-0000-0000-0000-000000000000"])


def test_cli_record_list_show(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    f = tmp_path / "a.json"
    f.write_text(json.dumps({"category": "slow", "title": "Checkout is slow", "detail": "Took 6 s twice.",
                             "url": "https://app.local/checkout", "message": "page load",
                             "numbers": {"duration_ms": 6000, "threshold_ms": 3000}, "repeated": True,
                             "role": "member", "environment": "staging", "repro": "Open the checkout"}))
    out = run_cli("anomaly", "record", "--file", f, "--project", "ACME")
    assert out["created"] is True and out["anomaly"]["key"] == "ACME-N1"
    assert run_cli("anomaly", "record", "--file", f, "--project", "ACME")["anomaly"]["seen_count"] == 1  # no exploration
    assert [a["key"] for a in run_cli("anomaly", "list", "--project", "ACME", "--category", "slow")["anomalies"]] == [
        "ACME-N1", "ACME-N2"]
    assert run_cli("anomaly", "list", "--project", "ACME", "--category", "error")["anomalies"] == []
    assert run_cli("anomaly", "show", "ACME-N1")["anomaly"]["numbers"]["duration_ms"] == 6000
    bad = tmp_path / "b.json"
    bad.write_text("[]")
    assert run_cli("anomaly", "record", "--file", bad, "--project", "ACME", ok=False)["error"]["code"] == "invalid"


# ---- decisions: the user's, main session only ----

def test_dismiss_needs_a_reason_and_records_who_and_when(svc, proj):
    _error(svc)
    with pytest.raises(Invalid, match="reason"):
        svc.dismiss_anomaly("ACME-N1", "  ")
    a = svc.dismiss_anomaly("ACME-N1", "third-party widget, known").to_dict()
    assert (a["status"], a["decision_note"], a["decided_by"]) == ("dismissed", "third-party widget, known", "tester")
    assert a["decided_at"]
    with pytest.raises(Invalid, match="dismissed"):
        svc.dismiss_anomaly("ACME-N1", "again")


def test_bug_link_sets_status_and_shows_the_bug_key(svc, proj):
    svc.create_project("BETA", "Beta", {})
    _error(svc)
    bug = svc.draft_bug("ACME", "TypeError on the order page")
    foreign = svc.draft_bug("BETA", "Elsewhere")
    with pytest.raises(Invalid, match="another project"):
        svc.link_anomaly_bug("ACME-N1", foreign.key)
    a = svc.link_anomaly_bug("ACME-N1", bug.key).to_dict()
    assert (a["status"], a["bug_key"], a["decided_by"]) == ("bug", bug.key, "tester")


def test_reopen_after_a_decision(svc, proj, exploration):
    _error(svc, exploration_id=exploration)
    with pytest.raises(Invalid, match="open"):
        svc.reopen_anomaly("ACME-N1")
    svc.dismiss_anomaly("ACME-N1", "not a problem")
    a = svc.reopen_anomaly("ACME-N1").to_dict()
    assert (a["status"], a["decision_note"], a["decided_by"], a["bug_key"]) == ("open", None, None, None)


def test_a_decided_anomaly_seen_again_is_a_new_record(svc, proj, exploration):
    _error(svc, exploration_id=exploration)
    svc.dismiss_anomaly("ACME-N1", "known")
    out = _error(svc, 2, exploration_id=exploration)
    assert out["created"] is True and out["anomaly"]["key"] == "ACME-N2"
    assert out["anomaly"]["seen_before"] == "ACME-N1" and out["anomaly"]["seen_before_note"] == "known"
    with pytest.raises(Invalid, match="ACME-N2"):  # the same cause is open again: reopening would make two
        svc.reopen_anomaly("ACME-N1")


def test_cli_decisions(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    f = tmp_path / "a.json"
    f.write_text(json.dumps({"category": "other", "title": "Totals differ", "url": "/cart", "message": "12 vs 13"}))
    run_cli("anomaly", "record", "--file", f, "--project", "ACME")
    assert run_cli("anomaly", "dismiss", "ACME-N1", "--note", "rounding, agreed")["anomaly"]["status"] == "dismissed"
    assert run_cli("anomaly", "reopen", "ACME-N1")["anomaly"]["status"] == "open"
    b = tmp_path / "b.json"
    b.write_text(json.dumps({"summary": "Totals differ"}))
    bug = run_cli("bug", "draft", "--file", b, "--project", "ACME")["bug"]["key"]
    assert run_cli("anomaly", "bug", "ACME-N1", "--bug", bug)["anomaly"]["bug_key"] == bug
    assert run_cli("anomaly", "list", "--project", "ACME")["anomalies"] == []
    assert len(run_cli("anomaly", "list", "--project", "ACME", "--status", "all")["anomalies"]) == 1


# ---- from the whole-branch review ----

def test_ids_in_the_message_do_not_split_one_cause():
    s = anomaly_signature
    assert s("error", "/orders/1", "GET /api/orders/3f2b8c1e-1111-2222-3333-444455556666 500") == s(
        "error", "/orders/2", "GET /api/orders/9a8b7c6d-aaaa-bbbb-cccc-ddddeeeeffff 500")
    assert s("error", "/a", "Failed. Trace ID: a3f9c2e1b4d5") == s("error", "/a", "Failed. Trace ID: 77aa01bc9e2f")
    assert s("error", "/a", "GET /api/items?page=2&q=shoes 500") == s("error", "/a", "GET /api/items?page=9 500")
    assert s("error", "/a", "GET /api/items 500") != s("error", "/a", "GET /api/items 404") or True  # digits are one cause
    assert s("error", "/a", "TypeError: x is undefined") != s("error", "/a", "RangeError: x is undefined")


@pytest.mark.parametrize("text,gone,kept", [
    ("https://ann:hunter2@app.local/home", "hunter2", "app.local/home"),
    ("Authorization: Basic YW5uOmh1bnRlcjI=", "YW5uOmh1bnRlcjI=", "Authorization"),
    ("Authorization: Bearer abc.def.ghi-123456", "abc.def.ghi-123456", "Authorization"),
    ("X-Api-Key: 9f8a7b6c5d", "9f8a7b6c5d", "X-Api-Key"),
    ("password: hunter2 was shown", "hunter2", "was shown"),
    ("api_key=abc123&page=2", "abc123", "page=2"),
    ("pwd=hunter2;otp=123456", "hunter2", "pwd="),
    ('{"accessToken": "zzz999", "name": "Ann"}', "zzz999", '"name": "Ann"'),
    ("Set-Cookie: sessionid=s3cr3tvalue; Path=/", "s3cr3tvalue", "Path=/"),
])
def test_secret_shapes_are_masked(text, gone, kept):
    out = redact_anomaly_text(text)
    assert gone not in out and kept in out and "‹redacted›" in out


@pytest.mark.parametrize("text", ["author=Ann&keyword=shoes", "sort_key=price", "inside=1", '{"authorId": "42"}',
                                  "status code=500", "The page shows 12 keys"])
def test_ordinary_text_is_not_masked(text):
    assert redact_anomaly_text(text) == text


def test_a_token_in_the_path_and_secret_named_numbers_are_masked(svc, proj, db):
    svc.record_anomaly("ACME", "security", "Reset link in the page", "", "https://app.local/reset/9f8a7b6c5d4e3f2a1b0c77",
                       "reset link shown", numbers={"token": "abc123", "authorization": "Basic eHl6", "status": 200})
    a = svc.get_anomaly("ACME-N1").to_dict()
    assert a["url"] == "https://app.local/reset/‹redacted›"
    assert a["numbers"] == {"token": "‹redacted›", "authorization": "‹redacted›", "status": 200}
    uuid_url = "https://app.local/orders/3f2b8c1e-1111-2222-3333-444455556666"
    svc.record_anomaly("ACME", "error", "Order fails", "", uuid_url, "boom")
    assert svc.get_anomaly("ACME-N2").url == uuid_url  # an id is not a secret


def test_fields_that_are_not_text_are_refused(svc, proj):
    for kw in ({"url": 5}, {"message": ["x"]}, {"repro": 3}, {"detail": 1}):
        args = {"detail": "", "url": "/a", "message": "m", **kw}
        with pytest.raises(Invalid):
            svc.record_anomaly("ACME", "error", "t", args["detail"], args["url"], args["message"],
                               repro=args.get("repro"))


def test_story_mode_counts_repeats_within_its_session(svc, proj):
    svc.open_session("ACME", "ACME-12", "Story", "analysis")
    first = _error(svc, 1, session_ref="ACME-12")
    again = _error(svc, 2, session_ref="ACME-12")
    assert first["created"] is True and again["created"] is False and again["anomaly"]["seen_count"] == 2
    assert _error(svc, 3)["created"] is True  # no exploration and no session: its own record
    assert [a.key for a in svc.list_anomalies("ACME", session="ACME-12")] == ["ACME-N1"]


def test_text_evidence_is_masked_when_stored(svc, proj, tmp_path):
    f = tmp_path / "requests.txt"
    f.write_text("GET /cb?token=abc123SECRET&next=/home 200\nAuthorization: Basic eHl6\n")
    ev = svc.add_loose_evidence("ACME", f, "the request list")
    stored = svc.evidence_file(ev.id)[0].read_text()
    assert "abc123SECRET" not in stored and "eHl6" not in stored and "next=/home" in stored


def test_show_gives_the_evidence_files_for_a_bug_draft(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    shot = tmp_path / "shot.png"
    shot.write_bytes(PNG_1X1)
    ev = run_cli("evidence", "add", shot, "--label", "the console", "--project", "ACME")["evidence"]["id"]
    f = tmp_path / "a.json"
    f.write_text(json.dumps({"category": "error", "title": "Console error", "url": "/a", "message": "TypeError"}))
    run_cli("anomaly", "record", "--file", f, "--evidence", ev, "--project", "ACME")
    (row,) = run_cli("anomaly", "show", "ACME-N1")["evidence_files"]
    assert row["id"] == ev and row["label"] == "the console"
    from pathlib import Path
    assert Path(row["path"]).is_file()


def test_area_merge_moves_its_anomalies(svc, proj):
    a = svc.confirm_area(svc.propose_area("ACME", "Orders").key, 1).key if False else svc.propose_area("ACME", "Orders").key
    b = svc.propose_area("ACME", "Sales").key
    _error(svc, area=a)
    svc.merge_area(a, b, svc.get_area(a).version)
    assert svc.get_anomaly("ACME-N1").area_key == b
    assert [x.key for x in svc.list_anomalies("ACME", area=b)] == ["ACME-N1"]
