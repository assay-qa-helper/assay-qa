"""A fake MCP server for tests: speaks MCP over stdio (one JSON-RPC message per line) and serves the tools and canned
answers of a JSON file.

    python fake_mcp_server.py FIXTURES.json [--hang] [--banner] [--exit-after-init] [--error-tool NAME]
                                            [--page-size N] [--calls-file FILE]

FIXTURES.json: {"tools": [{"name", "description", "inputSchema"}...],
                "answers": {"<tool>": [{"when": {<argument subset>}, "text": "..."}...]}}
The first answer whose `when` is a subset of the call's arguments is returned as one text content. --calls-file
appends every tools/call it receives (one JSON line), so a test can assert that a call was never made."""
import json
import sys
import time


def main() -> int:
    args = sys.argv[1:]
    fixtures = json.loads(open(args[0], encoding="utf-8").read())
    flags = args[1:]

    def opt(name, default=None):
        return flags[flags.index(name) + 1] if name in flags else default

    page = int(opt("--page-size", "0"))
    calls_file = opt("--calls-file")
    error_tool = opt("--error-tool")
    if "--banner" in flags:
        print("Fake MCP server starting…", flush=True)  # noise on stdout, as some servers print
    if "--hang" in flags:
        time.sleep(600)
    stderr_text = opt("--stderr", "fatal: credentials missing (token abc123SECRET)")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # a notification
            continue

        def reply(result=None, error=None):
            out = {"jsonrpc": "2.0", "id": mid}
            out.update({"error": error} if error else {"result": result})
            print(json.dumps(out), flush=True)

        if method == "initialize":
            reply({"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
                   "serverInfo": {"name": "fake", "version": "1"}})
            if "--exit-after-init" in flags:
                print(stderr_text, file=sys.stderr, flush=True)
                return 3
        elif method == "tools/list":
            if "--flood" in flags:  # log notifications for ever, never the answer
                while True:
                    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}}), flush=True)
                    time.sleep(0.05)
            if "--ping-first" in flags:  # ask the client something and wait for its reply before answering
                print(json.dumps({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"}), flush=True)
                reply_line = json.loads(sys.stdin.readline())
                assert reply_line.get("id") == "srv-1" and "result" in reply_line, reply_line
            tools = fixtures.get("tools", [])
            start = int((msg.get("params") or {}).get("cursor") or 0)
            if page:
                chunk, nxt = tools[start:start + page], start + page
                reply({"tools": chunk, **({"nextCursor": str(nxt)} if nxt < len(tools) else {})})
            else:
                reply({"tools": tools})
        elif method == "tools/call":
            name, arguments = msg["params"]["name"], msg["params"].get("arguments") or {}
            if calls_file:
                with open(calls_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"tool": name, "arguments": arguments}) + "\n")
            if name == error_tool:
                reply({"content": [{"type": "text", "text": "boom: not allowed"}], "isError": True})
                continue
            for answer in fixtures.get("answers", {}).get(name, []):
                if all(arguments.get(k) == v for k, v in (answer.get("when") or {}).items()):
                    if "structured" in answer:  # some servers answer with structured content and no text
                        reply({"content": [], "structuredContent": answer["structured"]})
                    else:
                        reply({"content": [{"type": "text", "text": answer["text"]}]})
                    break
            else:
                reply(error={"code": -32602, "message": f"no canned answer for {name} {arguments}"})
        else:
            reply(error={"code": -32601, "message": f"unknown method {method}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
