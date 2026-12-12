"""Full network capture for a run: parse the browser driver's files, assign requests to steps, redact secrets.

The executor writes, without reading them:
  step-NN.txt      the request list after step NN (`requests --all` / browser_network_requests all=true)
  <i>.txt          details of request i (`request <i>` / browser_network_request)
  <i>.request      its request body, <i>.response its response body (optional)
Assay turns them into one redacted JSON evidence file and deletes the raw files."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from assay.errors import Invalid

BODY_LIMIT = 100_000
LIST_LINE = re.compile(r"^\s*(\d+)\.\s+\[([A-Z]+)\]\s+(\S+)\s+=>\s+\[(\d{3})\]\s*(.*)$")
SECRET_HEADER = re.compile(r"(authorization|cookie|api[-_]?key|token|secret|session|auth|csrf|xsrf|password)", re.I)
SECRET_FIELD = re.compile(r"^(password|passwd|pwd|pass|secret|client_secret|token|access_token|refresh_token|id_token|"
                          r"api[-_]?key|apikey|authorization|auth|session|sessionid|sid|cookie|otp|pin|cvv|cvc|"
                          r"card_?number|cardnumber|pan|iban|ssn|private_?key)$", re.I)
SECRET_PARAM = re.compile(r"^(token|access_token|refresh_token|id_token|api[-_]?key|apikey|key|secret|password|sig|"
                          r"signature|session|sid|auth)$", re.I)
JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]+")
# The value must look like a token (a digit, `+`, `/`, `=` or an inner `.` in it, or 24+ characters), so prose such as
# "Basic setup" is left alone.
BEARER = re.compile(r"(Bearer|Basic)\s+(?=[A-Za-z0-9._~+/=-]*(?:[0-9+/=]|\.[A-Za-z0-9])|[A-Za-z0-9._~+/=-]{24})[A-Za-z0-9._~+/=-]+",
                    re.I)


def _mask(value) -> str:
    return f"[redacted, {len(str(value))} chars]"


def redact_text_counted(text: str) -> tuple[str, int]:
    """redact_text, and how many tokens it replaced."""
    text, jwts = JWT.subn("[redacted JWT]", text)
    text, tokens = BEARER.subn(lambda m: f"{m.group(1)} [redacted]", text)
    return text, jwts + tokens


def redact_text(text: str) -> str:
    return redact_text_counted(text)[0]


def _redact_json(value):
    if isinstance(value, dict):
        return {k: (_mask(v) if SECRET_FIELD.match(str(k)) and not isinstance(v, (dict, list)) else _redact_json(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_json(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_body(body: str) -> str:
    if body is None:
        return None
    try:
        parsed = json.loads(body)
        out = json.dumps(_redact_json(parsed), ensure_ascii=False)
    except (ValueError, TypeError):
        if "=" in body and "&" in body and "\n" not in body.strip():
            pairs = parse_qsl(body, keep_blank_values=True)
            out = urlencode([(k, _mask(v) if SECRET_FIELD.match(k) else v) for k, v in pairs]) if pairs else body
        else:
            out = redact_text(body)
    if len(out) > BODY_LIMIT:
        out = out[:BODY_LIMIT] + f"\n[truncated {len(out) - BODY_LIMIT} chars]"
    return out


def redact_url(url: str) -> str:
    parts = urlsplit(url)
    if not parts.query:
        return url
    q = [(k, "[redacted]" if SECRET_PARAM.match(k) else v) for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))


def redact_headers(headers: dict) -> dict:
    return {k: (_mask(v) if SECRET_HEADER.search(k) else redact_text(v)) for k, v in headers.items()}


def parse_list(text: str) -> list[tuple]:
    rows = []
    for line in text.splitlines():
        m = LIST_LINE.match(line)
        if m:
            rows.append((int(m.group(1)), m.group(2), m.group(3), int(m.group(4)), m.group(5).strip()))
    return rows


def parse_detail(text: str) -> dict:
    out = {"general": {}, "request_headers": {}, "response_headers": {}}
    section = None
    names = {"general": "general", "request headers": "request_headers", "response headers": "response_headers"}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower() in names:
            section = names[stripped.lower()]
            continue
        if section and line.startswith("    ") and ":" in stripped:
            key, value = stripped.split(":", 1)
            out[section][key.strip()] = value.strip()
        elif not line.startswith(" "):
            section = None if not stripped.startswith("#") else section
    return out


def missing_label(steps: list[int]) -> str:
    """`, steps 6–7 not captured` for the label of a capture that lacks some steps' request lists."""
    if not steps:
        return ""
    ranges, start = [], steps[0]
    for prev, cur in zip(steps, steps[1:] + [None]):
        if cur != prev + 1:
            ranges.append(str(start) if start == prev else f"{start}–{prev}")
            start = cur
    return f", step{'s' if len(steps) > 1 else ''} {', '.join(ranges)} not captured"


def build(folder: Path, total_steps: int | None = None) -> dict:
    folder = Path(folder)
    step_files = sorted(folder.glob("step-*.txt"))
    if not step_files:
        raise Invalid(f"no step-NN.txt request lists in {folder}")
    have = {int(re.sub(r"\D", "", f.stem) or 0) for f in step_files}
    missing = [n for n in range(1, max(total_steps or 0, max(have)) + 1) if n not in have]
    seen, requests = {}, []
    for f in step_files:
        step = int(re.sub(r"\D", "", f.stem) or 0)
        gap = [step]
        while gap[0] - 1 >= 1 and gap[0] - 1 in missing:
            gap.insert(0, gap[0] - 1)
        for idx, method, url, status, status_text in parse_list(f.read_text(encoding="utf-8", errors="replace")):
            if idx in seen:
                continue
            seen[idx] = step
            detail_file = folder / f"{idx}.txt"
            detail = parse_detail(detail_file.read_text(encoding="utf-8", errors="replace")) if detail_file.exists() else {
                "general": {}, "request_headers": {}, "response_headers": {}}
            body = lambda name: (folder / name).read_text(encoding="utf-8", errors="replace") if (folder / name).exists() else None
            requests.append({
                "index": idx, "step": step, "method": method, "url": redact_url(url), "status": status,
                "status_text": status_text, "duration": detail["general"].get("duration"),
                "type": detail["general"].get("type"), "mime_type": detail["general"].get("mimeType"),
                "request_headers": redact_headers(detail["request_headers"]),
                "response_headers": redact_headers(detail["response_headers"]),
                "request_body": redact_body(body(f"{idx}.request")),
                "response_body": redact_body(body(f"{idx}.response")),
            })
            if len(gap) > 1:
                requests[-1]["step_uncertain"] = True
                requests[-1]["possible_steps"] = gap
    requests.sort(key=lambda r: r["index"])
    return {"assay_network": 1, "count": len(requests), "failed": sum(1 for r in requests if r["status"] >= 400),
            "missing_steps": missing, "requests": requests}


def fetch_with_cli(folder: Path, session: str) -> int:
    """Write each listed request's details and bodies with playwright-cli, so no agent handles them."""
    import subprocess

    from assay import procs

    exe = procs.cli("playwright-cli")
    if not exe:
        raise Invalid("playwright-cli is not on PATH; install it (npm install -g @playwright/cli@latest)")
    lists = sorted(Path(folder).glob("step-*.txt"))
    if not lists:
        raise Invalid(f"no step-NN.txt request lists in {folder}")
    indexes = sorted({row[0] for f in lists for row in parse_list(f.read_text(encoding="utf-8", errors="replace"))})
    for i in indexes:
        for command, suffix in (("request", "txt"), ("request-body", "request"), ("response-body", "response")):
            subprocess.run([*exe, f"-s={session}", command, str(i), "--filename", str(Path(folder) / f"{i}.{suffix}")],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
    return len(indexes)


URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')\]]+\?[^\s<>\"')\]]*")


def redact_urls_counted(text: str) -> tuple[str, int]:
    """Mask secret query parameters (`?token=...`) of every URL in free text; how many URLs changed."""
    count = 0

    def sub(m):
        nonlocal count
        out = redact_url(m.group(0))
        count += out != m.group(0)
        return out

    return URL_IN_TEXT.sub(sub, text), count
