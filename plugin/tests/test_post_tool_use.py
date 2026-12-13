"""post-tool-use: browser tool output never shows a stored secret, in any form Assay knows."""
import io
import json

from assay import config, hooks

SECRET = 'a%PATH%&echo ^"x'


def _run(payload, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert hooks.main(["post-tool-use"]) == 0
    out = capsys.readouterr().out
    return json.loads(out) if out.strip() else None


def _payload(response, tool="mcp__plugin_playwright_playwright__browser_evaluate"):
    return {"hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {}, "tool_response": response}


def test_escaped_secret_in_mcp_output_is_replaced(monkeypatch, capsys):
    config.set_secret("acme.password", SECRET)
    text = "### Result\n" + json.dumps(SECRET)  # JSON-escaped: Playwright MCP's own redaction misses it
    out = _run(_payload([{"type": "text", "text": text}]), monkeypatch, capsys)
    new = out["hookSpecificOutput"]["updatedMCPToolOutput"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert SECRET not in json.dumps(new) and json.dumps(SECRET)[1:-1] not in json.dumps(new)
    assert new[0]["type"] == "text" and "### Result" in new[0]["text"]


def test_content_wrapper_and_plain_string_shapes(monkeypatch, capsys):
    config.set_secret("acme.password", SECRET)
    out = _run(_payload({"content": [{"type": "text", "text": f"v={SECRET}"}]}), monkeypatch, capsys)
    assert SECRET not in json.dumps(out["hookSpecificOutput"]["updatedMCPToolOutput"])
    out = _run(_payload(f"v={SECRET}"), monkeypatch, capsys)
    assert out["hookSpecificOutput"]["updatedMCPToolOutput"] == "v=[redacted secret]"


def test_clean_output_is_left_alone(monkeypatch, capsys):
    config.set_secret("acme.password", SECRET)
    assert _run(_payload([{"type": "text", "text": "nothing here"}]), monkeypatch, capsys) is None


def test_other_tools_are_left_alone(monkeypatch, capsys):
    config.set_secret("acme.password", SECRET)
    assert _run(_payload(f"v={SECRET}", tool="Bash"), monkeypatch, capsys) is None


def test_a_broken_payload_never_fails_the_tool(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert hooks.main(["post-tool-use"]) == 0
