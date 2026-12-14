"""A small MCP client: Assay's own code talks to an MCP server the way an agent's host does.

Used to read a test-management tool through the server the user already set up (assay.tm.reach): start a local
server (stdio) or connect to a remote one (streamable HTTP with fixed headers), list its tools, call one. Standard
library only. Every failure to start, connect or answer in time is `Unavailable(code="mcp_unreachable")`; a tool
that answers with an error is `Invalid(code="mcp_tool_error")`. A started server never outlives the client."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from assay import procs, secrets
from assay.errors import Invalid, Unavailable

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "assay", "version": "1"}
_STDERR_KEPT = 4096


def _unreachable(message: str) -> Unavailable:
    """What a server printed may hold its login: known secrets are scrubbed and secret shapes masked."""
    from assay.service.anomalies import redact_anomaly_text

    return Unavailable(redact_anomaly_text(message) or message, code="mcp_unreachable")


@dataclass
class McpResult:
    raw: dict

    @property
    def is_error(self) -> bool:
        return bool(self.raw.get("isError"))

    @property
    def text(self) -> str:
        return "\n".join(c.get("text", "") for c in self.raw.get("content") or [] if c.get("type") == "text")

    def json(self):
        """The answer as data: the server's structured content when it sends that, else its text read as JSON."""
        if self.raw.get("structuredContent") is not None:
            return self.raw["structuredContent"]
        try:
            return json.loads(self.text)
        except ValueError:
            raise Invalid("the server's answer is not JSON", code="mcp_tool_error") from None


class McpClient:
    """Use as a context manager: `with McpClient.stdio([...]) as c: c.call("tool", {...})`."""

    def __init__(self, transport, timeout: float):
        self._t, self.timeout, self._next_id = transport, timeout, 0

    @classmethod
    def stdio(cls, command: list[str], env: dict | None = None, cwd: str | None = None,
              timeout: float = 30.0, inherit_environment: bool = True) -> "McpClient":
        """A local server started as a child process. `env` is added to this process's environment, or is the whole
        environment with `inherit_environment=False`."""
        return cls(_Stdio(command, env, cwd, inherit_environment), timeout)

    @classmethod
    def http(cls, url: str, headers: dict | None = None, timeout: float = 30.0) -> "McpClient":
        """A remote server over streamable HTTP, with fixed headers (a key in its configuration entry)."""
        return cls(_Http(url, headers), timeout)

    def __enter__(self) -> "McpClient":
        try:
            self._t.open()
            self._request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                         "clientInfo": CLIENT_INFO})
            self._t.notify({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.timeout)
        except BaseException:
            self._t.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self._t.close()

    def _request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}
        answer = self._t.request(msg, self.timeout)
        if "error" in answer:
            err = answer["error"] or {}
            text = secrets.scrub(str(err.get("message") or err)) or ""
            if method == "tools/call":
                raise Invalid(f"the server refused {params.get('name')}: {text}", code="mcp_tool_error")
            raise _unreachable(f"the MCP server refused {method}: {text}")
        return answer.get("result") or {}

    def list_tools(self) -> list[dict]:
        tools, cursor = [], None
        for _ in range(1000):  # a server that never ends its pages is cut off
            page = self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools += page.get("tools") or []
            cursor = page.get("nextCursor")
            if not cursor:
                break
        return tools

    def call(self, tool: str, arguments: dict | None = None) -> McpResult:
        result = McpResult(self._request("tools/call", {"name": tool, "arguments": arguments or {}}))
        if result.is_error:
            raise Invalid(f"{tool} answered with an error: {secrets.scrub(result.text) or ''}"[:2000],
                          code="mcp_tool_error")
        return result


class _Stdio:
    def __init__(self, command, env, cwd, inherit=True):
        self.command, self.env, self.cwd, self.inherit = list(command), env, cwd, inherit
        self.proc = None
        self.lines: queue.Queue = queue.Queue()
        self.stderr = bytearray()

    def open(self) -> None:
        try:
            self.proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.cwd,
                env={**(os.environ if self.inherit else {}), **(self.env or {})},
                **procs.detached())  # its own group: the server and what it starts (npx, uvx) are stopped together
        except OSError as e:
            raise _unreachable(f"the MCP server could not be started ({self.command[0]}): {e}") from None
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        for raw in self.proc.stdout:
            self.lines.put(raw)
        self.lines.put(None)  # the server closed its output

    def _read_stderr(self) -> None:
        for raw in self.proc.stderr:
            self.stderr += raw
            del self.stderr[:-_STDERR_KEPT]

    def _said(self) -> str:
        text = self.stderr.decode("utf-8", errors="replace").strip()
        return f"; it said: {text}" if text else ""

    def _send(self, msg: dict) -> None:
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise _unreachable(f"the MCP server stopped{self._said()}") from None

    def notify(self, msg: dict, timeout: float) -> None:
        self._send(msg)

    def request(self, msg: dict, timeout: float) -> dict:
        self._send(msg)
        deadline = time.monotonic() + timeout  # for the answer, however much else the server says meanwhile
        while True:
            try:
                raw = self.lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise _unreachable(f"the MCP server did not answer {msg['method']} within {timeout:g} s"
                                   f"{self._said()}") from None
            if raw is None:
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                raise _unreachable(f"the MCP server stopped (exit {self.proc.returncode}){self._said()}")
            try:
                answer = json.loads(raw)
            except ValueError:
                continue  # a banner or log line on stdout
            if not isinstance(answer, dict):
                continue
            if answer.get("id") == msg["id"] and "method" not in answer:
                return answer
            if "method" in answer and answer.get("id") is not None:  # the server asks us something
                reply = ({"result": {}} if answer["method"] == "ping" else
                         {"error": {"code": -32601, "message": "not supported by this client"}})
                self._send({"jsonrpc": "2.0", "id": answer["id"], **reply})

    def close(self) -> None:
        p = self.proc
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        # closing its input asks it to end; then its whole group or tree is stopped, gently and then for good
        for stop in (None, lambda: procs.stop(p.pid), lambda: procs.stop(p.pid, force=True)):
            if stop is not None:
                stop()
            try:
                p.wait(timeout=2)
                break
            except subprocess.TimeoutExpired:
                continue
        for stream in (p.stdout, p.stderr):
            try:
                stream.close()
            except OSError:
                pass


class _Http:
    def __init__(self, url, headers):
        self.url, self.headers, self.session = url, dict(headers or {}), None

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def _post(self, msg: dict, timeout: float):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   **self.headers}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.url, data=json.dumps(msg).encode("utf-8"), headers=headers, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 (the URL is the configured server's)
        except urllib.error.HTTPError as e:
            raise _unreachable(f"the MCP server answered HTTP {e.code} to {msg['method']}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise _unreachable(f"the MCP server could not be reached: {getattr(e, 'reason', e)}") from None
        self.session = resp.headers.get("Mcp-Session-Id") or self.session
        return resp

    def notify(self, msg: dict, timeout: float) -> None:
        self._post(msg, timeout).close()

    def request(self, msg: dict, timeout: float) -> dict:
        with self._post(msg, timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            stream = "text/event-stream" in (resp.headers.get("Content-Type") or "")
        candidates = ([line[5:].strip() for line in body.splitlines() if line.startswith("data:")] if stream
                      else [body])
        for text in candidates:
            try:
                answer = json.loads(text)
            except ValueError:
                continue
            if isinstance(answer, dict) and answer.get("id") == msg["id"]:
                return answer
        raise _unreachable(f"the MCP server's answer to {msg['method']} could not be read")
