"""Assay's own MCP client: start a server, list its tools, call one; clear errors and no process left behind."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from assay.errors import Invalid, Unavailable
from assay.mcp_client import McpClient

FAKE = Path(__file__).parent / "fake_mcp_server.py"
TOOLS = [{"name": f"tool_{n}", "description": f"Tool {n}", "inputSchema": {"type": "object"}} for n in range(5)]
ANSWERS = {"tool_0": [{"when": {"key": "A-1"}, "text": json.dumps({"key": "A-1", "title": "First"})},
                      {"when": {}, "text": "plain words"}]}


@pytest.fixture
def fixtures(tmp_path):
    f = tmp_path / "fixtures.json"
    f.write_text(json.dumps({"tools": TOOLS, "answers": ANSWERS}))
    return f


def cmd(fixtures, *flags):
    return [sys.executable, str(FAKE), str(fixtures), *flags]


def _alive(marker: str) -> bool:
    # -ww: the whole command line (Linux cuts it at the terminal width otherwise, and the marker is at its end)
    out = subprocess.run(["ps", "-axww", "-o", "command"], capture_output=True, text=True).stdout
    return any(marker in line and "fake_mcp_server.py" in line for line in out.splitlines())


def test_initialize_list_and_call(fixtures):
    with McpClient.stdio(cmd(fixtures)) as c:
        assert [t["name"] for t in c.list_tools()] == [f"tool_{n}" for n in range(5)]
        r = c.call("tool_0", {"key": "A-1"})
        assert r.json() == {"key": "A-1", "title": "First"} and not r.is_error
        assert c.call("tool_0", {"other": 1}).text == "plain words"


def test_tools_list_follows_the_cursor(fixtures):
    with McpClient.stdio(cmd(fixtures, "--page-size", "2")) as c:
        assert len(c.list_tools()) == 5


def test_result_text_and_json(fixtures):
    with McpClient.stdio(cmd(fixtures)) as c:
        r = c.call("tool_0", {})
        assert r.text == "plain words" and r.raw["content"][0]["type"] == "text"
        with pytest.raises(Invalid):
            r.json()


def test_server_that_hangs_times_out_and_is_killed(fixtures):
    with pytest.raises(Unavailable) as e:
        with McpClient.stdio(cmd(fixtures, "--hang"), timeout=1.0):
            pass
    assert e.value.code == "mcp_unreachable" and "did not answer" in e.value.message
    assert not _alive(str(fixtures))


def test_server_noise_and_errors(fixtures):
    with McpClient.stdio(cmd(fixtures, "--banner", "--error-tool", "tool_1")) as c:  # a banner line is skipped
        assert len(c.list_tools()) == 5
        with pytest.raises(Invalid) as e:
            c.call("tool_1", {})
        assert e.value.code == "mcp_tool_error" and "boom: not allowed" in e.value.message
        with pytest.raises(Invalid) as e:  # a JSON-RPC error answer
            c.call("tool_3", {})
        assert e.value.code == "mcp_tool_error" and "no canned answer" in e.value.message
    with pytest.raises(Unavailable) as e:
        with McpClient.stdio(cmd(fixtures, "--exit-after-init")) as c:
            c.list_tools()
    assert e.value.code == "mcp_unreachable" and "credentials missing" in e.value.message


def test_a_command_that_does_not_exist_is_unreachable(tmp_path):
    with pytest.raises(Unavailable) as e:
        with McpClient.stdio([str(tmp_path / "no-such-program")]):
            pass
    assert e.value.code == "mcp_unreachable"


def test_no_process_left_after_normal_use(fixtures):
    with McpClient.stdio(cmd(fixtures)) as c:
        c.list_tools()
        assert _alive(str(fixtures))
    assert not _alive(str(fixtures))


def test_given_environment_is_added_and_calls_are_recorded(fixtures, tmp_path):
    calls = tmp_path / "calls.jsonl"
    with McpClient.stdio(cmd(fixtures, "--calls-file", str(calls)), env={"FAKE_ONLY": "1"}) as c:
        c.call("tool_0", {"key": "A-1"})
    assert json.loads(calls.read_text().splitlines()[0]) == {"tool": "tool_0", "arguments": {"key": "A-1"}}


class _Handler(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append((body.get("method"), self.headers.get("X-Key"), self.headers.get("Mcp-Session-Id")))
        if "id" not in body:
            self.send_response(202)
            self.end_headers()
            return
        if body["method"] == "initialize":
            result = {"protocolVersion": body["params"]["protocolVersion"], "capabilities": {}, "serverInfo": {}}
        elif body["method"] == "tools/list":
            result = {"tools": TOOLS[:2]}
        else:
            result = {"content": [{"type": "text", "text": "over http"}]}
        payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
        sse = body["method"] == "tools/call"  # one answer as an event stream, the others as plain JSON
        data = (f"event: message\ndata: {payload}\n\n" if sse else payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.send_header("Mcp-Session-Id", "sess-1")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_http_server_with_fixed_headers_json_and_event_stream():
    _Handler.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with McpClient.http(f"http://127.0.0.1:{srv.server_port}/mcp", headers={"X-Key": "k"}) as c:
            assert [t["name"] for t in c.list_tools()] == ["tool_0", "tool_1"]
            assert c.call("tool_0", {}).text == "over http"
    finally:
        srv.shutdown()
    assert all(key == "k" for _, key, _ in _Handler.seen)
    assert _Handler.seen[0][2] is None and _Handler.seen[-1][2] == "sess-1"  # the session id is kept once given


def test_http_server_that_is_not_there_is_unreachable():
    with pytest.raises(Unavailable) as e:
        with McpClient.http("http://127.0.0.1:9/mcp", timeout=2.0):
            pass
    assert e.value.code == "mcp_unreachable"


def test_a_server_that_asks_first_is_answered(fixtures):
    with McpClient.stdio(cmd(fixtures, "--ping-first")) as c:  # it waits for our reply to its ping
        assert len(c.list_tools()) == 5


def test_a_server_that_only_chatters_still_times_out(fixtures):
    with pytest.raises(Unavailable) as e:
        with McpClient.stdio(cmd(fixtures, "--flood"), timeout=1.0) as c:
            c.list_tools()
    assert e.value.code == "mcp_unreachable" and "did not answer" in e.value.message
    assert not _alive(str(fixtures))


def test_what_a_failing_server_prints_is_masked(fixtures):
    with pytest.raises(Unavailable) as e:
        with McpClient.stdio(cmd(fixtures, "--exit-after-init", "--stderr", "Authorization: Bearer abcdef123456")) as c:
            c.list_tools()
    assert "abcdef123456" not in e.value.message and "Authorization" in e.value.message


def test_structured_content_is_read_when_a_server_sends_no_text(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"tools": [], "answers": {"t": [{"when": {}, "structured": {"total": 2, "items": [1, 2]}}]}}))
    with McpClient.stdio([sys.executable, str(FAKE), str(f)]) as c:
        r = c.call("t", {})
        assert r.json() == {"total": 2, "items": [1, 2]} and r.text == ""
