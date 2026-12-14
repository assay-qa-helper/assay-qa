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
    assert readers.reader_for("pestrail") is None


# ---- Xray Cloud (the xray-cloud plugin's server) ----

XRAY = Path(__file__).parent / "tm_fixtures" / "xray_cloud.json"


@pytest.fixture
def xray():
    with McpClient.stdio([sys.executable, str(FAKE), str(XRAY)]) as c:
        yield c


def _xray_reader():
    from assay.tm.readers.xray_cloud import XrayCloudReader

    reader = XrayCloudReader()
    reader.site_url = "https://shop.atlassian.invalid/"
    return reader


def test_xray_reads_folders_pages_and_tests(xray):
    tests = by_key(_xray_reader().read_scope(xray, "SHOP", Scope()))
    assert len(tests) == 122  # 1 at the root, 120 in /Checkout over two pages, 1 in /Checkout/Refunds
    t = tests["SHOP-1"]
    assert (t.title, t.folder, t.status, t.kind, t.preconditions) == ("Search by name", "/", "Ready", "manual", "")
    assert t.steps == [{"action": "Type a name", "data": "", "expected": "Matches are listed"}]
    assert t.url == "https://shop.atlassian.invalid/browse/SHOP-1"
    assert tests["SHOP-219"].folder == "/Checkout" and tests["SHOP-219"].status == "In Review"


def test_xray_called_test_steps_are_written_out(xray):
    t = by_key(_xray_reader().read_scope(xray, "SHOP", Scope(("/Checkout/Refunds",))))["SHOP-300"]
    assert (t.status, t.labels, t.preconditions) == ("Deprecated", ["regression"], "An order that was paid.")
    assert t.steps == [{"action": "Open the order", "data": "order: 1001", "expected": "The order page opens"},
                       {"action": "Type a name", "data": "", "expected": "Matches are listed"}]
    assert t.updated_at == "2026-12-01T10:00:00.000+0000"


def test_xray_automated_and_stepless_tests_are_marked(xray):
    tests = by_key(_xray_reader().read_scope(xray, "SHOP", Scope(("/Checkout",))))
    assert (tests["SHOP-101"].kind, tests["SHOP-102"].kind) == ("automated", "automated")
    assert (tests["SHOP-103"].kind, tests["SHOP-103"].steps) == ("unknown", [])
    assert tests["SHOP-104"].kind == "manual"


def test_xray_scope_and_listing(xray):
    reader = _xray_reader()
    assert [t.key for t in reader.read_scope(xray, "SHOP", Scope(("/Sprint 12",)))] == []
    refs = reader.list_scope(xray, "SHOP", Scope(("/Checkout",)))
    assert len(refs) == 121 and {r.folder for r in refs} == {"/Checkout", "/Checkout/Refunds"}


def test_xray_saved_answers_give_the_same_tests(xray, tmp_path):
    direct = _xray_reader().read_scope(xray, "SHOP", Scope(("/Checkout/Refunds", "/Sprint 12")))
    answers = json.loads(XRAY.read_text())["answers"]
    allowed = ["list_folders", "get_tests_in_folder", "get_test", "get_test_steps"]
    for rounds in range(1, 10):
        files = AnswerFiles(tmp_path, allowed)
        try:
            carried = readers.read_all(_xray_reader(), files, "SHOP", Scope(("/Checkout/Refunds", "/Sprint 12")))
            break
        except NeedAnswers as need:
            for call in need.calls:
                text = next(x["text"] for x in answers[call["tool"]]
                            if all(call["arguments"].get(k) == v for k, v in x["when"].items()))
                (tmp_path / call["file"]).write_text(text)
    assert carried == direct and rounds <= 5
    assert isinstance(readers.reader_for("xray-cloud-plugin"), type(_xray_reader()))


def test_xray_follows_an_incomplete_folder_listing_and_lists_a_test_once(tmp_path):
    def a(when, obj):
        return {"when": when, "text": json.dumps(obj)}

    node = lambda path, kids=(): {"name": path.rsplit("/", 1)[-1] or "/", "path": path, "testsCount": 1,  # noqa: E731
                                  "children": list(kids)}
    one = lambda key: {"key": key, "summary": key, "status": "Ready", "testType": "Manual", "labels": [],  # noqa: E731
                       "description": "", "steps": [{"action": "Do", "data": "", "result": "Done"}]}
    page = lambda path, keys: a({"projectKey": "SHOP", "path": path, "start": 0},  # noqa: E731
                                {"path": path, "total": len(keys), "start": 0,
                                 "tests": [{"key": k, "summary": k} for k in keys]})
    fixture = {"tools": [], "answers": {
        "list_folders": [
            a({"projectKey": "SHOP", "path": "/"}, {"tree": node("/", [node("/A")]), "complete": False,
                                                     "pendingPaths": ["/B", "/C"]}),
            a({"projectKey": "SHOP", "path": "/B"}, {"tree": node("/B", [node("/B/Deep")]), "complete": True}),
            a({"projectKey": "SHOP", "path": "/C"}, {"tree": node("/C"), "complete": False, "pendingPaths": ["/C"]})],
        "get_tests_in_folder": [page("/", []), page("/A", ["SHOP-1"]), page("/B", ["SHOP-2", "SHOP-1"]),
                                page("/B/Deep", ["SHOP-3"]), page("/C", [])],
        "get_test": [a({"projectKey": "SHOP", "testKey": k, "detail": True}, one(k)) for k in
                     ("SHOP-1", "SHOP-2", "SHOP-3")]}}
    f = tmp_path / "x.json"
    f.write_text(json.dumps(fixture))
    with McpClient.stdio([sys.executable, str(FAKE), str(f)]) as c:
        with pytest.raises(Invalid, match="/C"):  # a folder that never completes is said, not dropped
            _xray_reader().read_scope(c, "SHOP", Scope())
        tests = _xray_reader().read_scope(c, "SHOP", Scope(("/A", "/B")))
    assert [(t.key, t.folder) for t in tests] == [("SHOP-1", "/A"), ("SHOP-2", "/B"), ("SHOP-3", "/B/Deep")]


# ---- Allure TestOps (lucius-mcp) ----

ALLURE = Path(__file__).parent / "tm_fixtures" / "allure_testops.json"


@pytest.fixture
def allure():
    with McpClient.stdio([sys.executable, str(FAKE), str(ALLURE)]) as c:
        yield c


def _allure_reader():
    from assay.tm.readers.allure_testops import AllureTestOpsReader

    return AllureTestOpsReader()


def test_allure_reads_pages_suites_and_nested_steps(allure):
    tests = by_key(_allure_reader().read_scope(allure, "7", Scope()))
    assert sorted(tests) == ["1", "2", "3", "4"]
    t = tests["1"]
    assert (t.title, t.status, t.folder, t.preconditions, t.labels) == (
        "Pay with a saved card", "Active", "/Checkout", "A user with one saved card.", ["smoke"])
    assert t.steps == [{"action": "Open the cart", "data": "", "expected": "The cart shows 1 item"},
                       {"action": "Pay", "data": "", "expected": ""},
                       {"action": "Press Pay", "data": "", "expected": "A spinner shows"},
                       {"action": "Wait", "data": "", "expected": "The order is confirmed"}]
    assert t.url == "https://allure.invalid/project/7/test-cases/1" and t.kind == "manual"
    assert (tests["2"].folder, tests["3"].folder, tests["4"].folder) == ("/Checkout/Refunds", "/Legacy", "/")
    assert (tests["3"].status, tests["4"].kind, tests["4"].steps) == ("Outdated", "unknown", [])


def test_allure_scope_listing_and_saved_answers(allure, tmp_path):
    reader = _allure_reader()
    assert [t.key for t in reader.read_scope(allure, "7", Scope(("/Checkout",)))] == ["1", "2"]
    assert sorted((r.key, r.folder) for r in reader.list_scope(allure, "7", Scope())) == [
        ("1", "/Checkout"), ("2", "/Checkout/Refunds"), ("3", "/Legacy"), ("4", "/")]
    direct = reader.read_scope(allure, "7", Scope())
    answers = json.loads(ALLURE.read_text())["answers"]
    allowed = ["list_test_cases", "get_test_case_details", "list_test_suites", "get_test_suite_contents"]
    for rounds in range(1, 10):
        files = AnswerFiles(tmp_path, allowed)
        try:
            carried = readers.read_all(_allure_reader(), files, "7", Scope())
            break
        except NeedAnswers as need:
            for call in need.calls:
                obj = next(x["structured"] for x in answers[call["tool"]]
                           if all(call["arguments"].get(k) == v for k, v in x["when"].items()))
                (tmp_path / call["file"]).write_text(json.dumps(obj))
    assert carried == direct and rounds <= 5
    assert isinstance(readers.reader_for("lucius-mcp"), type(_allure_reader()))
