"""Readers turn a test-management server's answers into one shape, word for word; the same reader code serves the
direct way (a client) and the carried way (answers an agent saved to files)."""
import json
import sys
from pathlib import Path

import pytest

from assay.errors import Invalid
from assay.mcp_client import McpClient
from assay.tm import readers
from assay.tm.readers import AnswerFiles, NeedAnswers, Scope, ToolTest, fingerprint
from assay.tm.readers.testrail import TestRailReader

FAKE = Path(__file__).parent / "fake_mcp_server.py"
FIXTURE = Path(__file__).parent / "tm_fixtures" / "testrail.json"


@pytest.fixture
def client():
    with McpClient.stdio([sys.executable, str(FAKE), str(FIXTURE)]) as c:
        yield c


def by_key(tests):
    return {t.key: t for t in tests}


def test_reads_tests_into_the_one_shape(client):
    tests = by_key(TestRailReader().read_scope(client, "1", Scope()))
    assert sorted(tests) == ["C101", "C102", "C103", "C104", "C105"]
    t = tests["C101"]
    assert (t.title, t.folder, t.status, t.kind) == ("Pay with a saved card", "/Shop/Checkout", None, "manual")
    assert t.preconditions == "A user with one saved card.  \r\nThe cart has an item."  # the tool's text, untouched
    assert t.steps == [{"action": "Open the cart", "data": "", "expected": "The cart shows 1 item"},
                       {"action": "Press **Pay**", "data": "card: 4111 1111 1111 1111",
                        "expected": "The order is <b>confirmed</b>"}]
    assert (t.labels, t.story_refs) == (["smoke"], ["SHOP-12", "SHOP-15"])
    assert t.url == "https://shop.testrail.invalid/index.php?/cases/view/101"
    assert t.updated_at.startswith("2025-12-14T") or t.updated_at.endswith("+00:00")
    assert t.raw["id"] == 101 and t.raw["custom_steps_separated"][1]["additional_info"] == "card: 4111 1111 1111 1111"
    assert tests["C102"].folder == "/Shop/Checkout/Refunds"  # a section three levels down
    assert tests["C102"].steps == [{"action": "Open the order and press Refund", "data": "",
                                    "expected": "The refund is listed"}]  # the one-text template is one step


def test_automated_and_stepless_tests_are_marked(client):
    tests = by_key(TestRailReader().read_scope(client, "1", Scope()))
    assert (tests["C103"].kind, tests["C103"].steps) == ("unknown", [])   # an exploratory session: no steps
    assert (tests["C104"].kind, tests["C104"].steps) == ("automated", [])  # a BDD scenario
    assert tests["C102"].kind == "manual"  # "is automated" on a case with written steps is still a manual test


def test_lists_a_folder_with_its_subfolders(client):
    reader = TestRailReader()
    assert sorted(t.key for t in reader.read_scope(client, "1", Scope(("/Shop/Checkout",)))) == ["C101", "C102", "C104"]
    assert [t.key for t in reader.read_scope(client, "1", Scope(("Returns/",)))] == ["C103"]
    assert reader.read_scope(client, "1", Scope(("/Shop/Check",))) == []  # a name prefix is not a subfolder
    refs = reader.list_scope(client, "1", Scope(("/Shop",)))
    assert sorted((r.key, r.folder) for r in refs) == [("C101", "/Shop/Checkout"), ("C102", "/Shop/Checkout/Refunds"),
                                                       ("C104", "/Shop/Checkout"), ("C105", "/Shop")]
    assert all(r.updated_at for r in refs)


def test_reader_keeps_text_verbatim_and_safe(client):
    t = by_key(TestRailReader().read_scope(client, "1", Scope()))["C105"]
    assert t.steps[0]["action"] == "Type \u0007 a name <script>alert(1)</script>"  # stored as text, never run
    assert json.loads(json.dumps(t.to_dict()))["steps"] == t.steps
    assert ToolTest.from_dict(t.to_dict()) == t


def test_fingerprint_ignores_status_folder_and_whitespace_at_line_ends():
    a = ToolTest("C1", "Pay", "One  \r\nTwo", [{"action": "Open ", "data": "", "expected": "Shown"}], status="Ready",
                 folder="/A", labels=["x"])
    b = ToolTest("C1", "Pay", "One\nTwo", [{"action": "Open", "data": "", "expected": "Shown"}], status="Draft",
                 folder="/B")
    assert fingerprint(a) == fingerprint(b)
    for changed in (ToolTest("C1", "Pay!", "One\nTwo", b.steps), ToolTest("C1", "Pay", "One\nTwo!", b.steps),
                    ToolTest("C1", "Pay", "One\nTwo", [{"action": "Open", "data": "d", "expected": "Shown"}]),
                    ToolTest("C1", "Pay", "One\nTwo", [{"action": "Open", "data": "", "expected": "Shown."}]),
                    ToolTest("C1", "Pay", "One\nTwo", [*b.steps, *b.steps])):
        assert fingerprint(changed) != fingerprint(b)


def _carry(folder, call):
    """What the agent does in the carried way: make the call, save the answer unchanged to the named file."""
    answers = json.loads(FIXTURE.read_text())["answers"][call["tool"]]
    for answer in answers:
        if all(call["arguments"].get(k) == v for k, v in answer["when"].items()):
            (folder / call["file"]).write_text(answer["text"])
            return
    raise AssertionError(f"no canned answer for {call}")


def test_saved_answers_give_the_same_tests_as_reading_directly(client, tmp_path):
    direct = TestRailReader().read_scope(client, "1", Scope())
    allowed = ["query_project", "query_suite", "query_section", "get_cases"]
    rounds, made = 0, []
    while True:
        files = AnswerFiles(tmp_path, allowed)
        try:
            carried = readers.read_all(TestRailReader(), files, "1", Scope())
            break
        except NeedAnswers as need:
            rounds += 1
            assert rounds < 10 and need.calls
            assert all(c["tool"] in allowed for c in need.calls)
            for call in need.calls:
                _carry(tmp_path, call)
                made.append(call["file"])
    assert carried == direct and rounds >= 2
    assert len(made) == len(set(made))  # no call is asked for twice
    assert rounds <= 4  # project, suites, sections and their trees, cases


def test_saved_answers_refuse_a_write_tool_and_a_broken_file(tmp_path):
    files = AnswerFiles(tmp_path, ["query_project"])
    with pytest.raises(Invalid) as e:
        files.call("update_case", {"case_id": "1"})
    assert e.value.code == "tm_write_refused"
    (tmp_path / readers.answer_file("query_project", {"payload": 1})).write_text("the server said: ok")
    with pytest.raises(Invalid):
        files.call("query_project", {"payload": 1}).json()


def test_reader_for():
    assert isinstance(readers.reader_for("uarlouski-testrail-mcp-server"), TestRailReader)
    assert readers.reader_for("lucius-mcp") is None
