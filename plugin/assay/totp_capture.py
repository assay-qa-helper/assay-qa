"""Take an authenticator secret from a 2FA setup page and store it, without it ever appearing in output.

By default Assay reads the page of a Playwright CLI session itself (the agent never sees the key). A project may opt
in to `--from-text` (secrets.allow_visible_totp_capture): the agent passes what it read, so the key is in the session
log; meant for test accounts only."""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
import urllib.parse

from assay import paths, procs, secrets, totp
from assay.errors import Invalid

DRIVER = "playwright-cli"
TIMEOUT = 60
VISIBLE = "\x00ASSAY-VISIBLE-TEXT\x00"  # separates the page's HTML from its visible text
PAGE_JS = ("() => document.documentElement.outerHTML + '\\u0000ASSAY-VISIBLE-TEXT\\u0000' + "
           "(document.body ? document.body.innerText : '')")
OTPAUTH_RE = re.compile(r"otpauth://totp/[^\s\"'<>]+", re.IGNORECASE)
# A key shown as text: base32, often in groups of four; at least 16 characters once separators are dropped.
TEXT_KEY_RE = re.compile(r"(?<![A-Za-z0-9])((?:[A-Za-z2-7]{4}[ -]?){3,15}[A-Za-z2-7]{4,}=*)(?![A-Za-z0-9])")


def _normal(key: str) -> str:
    return re.sub(r"[\s-]", "", key).upper().rstrip("=")


def _from_otpauth(uri: str) -> str | None:
    query = urllib.parse.urlsplit(uri).query
    values = urllib.parse.parse_qs(query).get("secret") or []
    return _normal(values[0]) if values else None


def _looks_like_key(candidate: str) -> bool:
    """Random base32 keys almost always contain a digit; without one, only an upper-case grouped key counts (words
    such as "this code into your apps" also fit the pattern)."""
    raw = candidate.strip()
    key = _normal(raw)
    grouped = bool(re.search(r"[ -]", raw))
    return len(key) >= 16 and (any(c in "234567" for c in key) or (grouped and raw == raw.upper()))


def extract(page: str) -> tuple[str, str]:
    """(secret, source) from page text: an otpauth:// URI first, else a key shown as text. One distinct key only."""
    stripped = page.strip()
    if stripped.startswith('"'):  # the driver may save the result as a JSON string
        try:
            page = json.loads(stripped)
        except ValueError:
            pass
    text = html.unescape(page.replace("\\u0026", "&").replace("\\/", "/"))
    visible = text.split(VISIBLE, 1)[1] if VISIBLE in text else text  # a shown key is looked for in visible text only
    keys = {k for k in (_from_otpauth(u) for u in OTPAUTH_RE.findall(text)) if k}
    source = "otpauth"
    if not keys:
        keys = {_normal(m) for m in TEXT_KEY_RE.findall(visible) if _looks_like_key(m)}
        source = "text"
    if not keys:
        raise Invalid("no authenticator key found on this page; open the 2FA setup page that shows the QR code "
                      "(and, if offered, its 'can't scan?' key), then try again", code="totp_not_found")
    if len(keys) > 1:
        raise Invalid(f"{len(keys)} different possible keys on this page; show only the one being set up",
                      code="totp_ambiguous")
    key = keys.pop()
    totp.code(key)  # refuses anything that is not a usable key
    return key, source


def _page_text(session: str) -> str:
    folder = paths.tmp_dir()
    folder.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=folder, prefix=".totp-page-")
    os.close(fd)
    os.chmod(name, 0o600)
    try:
        cmd = procs.cli(DRIVER)
        if cmd is None:
            raise Invalid(f"{DRIVER} is not installed or not on PATH")
        try:
            proc = subprocess.run([*cmd, f"-s={session}", "eval", PAGE_JS, "--filename", name],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TIMEOUT)
        except FileNotFoundError:
            raise Invalid(f"{DRIVER} is not installed or not on PATH") from None
        except subprocess.TimeoutExpired:
            raise Invalid(f"{DRIVER} timed out reading the page") from None
        if proc.returncode != 0:
            raise Invalid(f"{DRIVER} could not read the page of session {session} (exit {proc.returncode})")
        with open(name, encoding="utf-8", errors="replace") as f:
            return f.read()
    finally:
        os.unlink(name)


def capture(alias: str, session: str | None, text: str | None, visible_allowed: bool) -> dict:
    """Store `<alias>.totp`. Exactly one of `session` (Assay reads the page) or `text` (opt-in) is given."""
    if (session is None) == (text is None):
        raise Invalid("give --session (Assay reads the page itself) or --from-text (needs the project's opt-in)")
    if text is not None and not visible_allowed:
        raise Invalid("--from-text puts the key in the session log; the project has not allowed it "
                      "(secrets.allow_visible_totp_capture). Use --session with the Playwright CLI driver",
                      code="visible_capture_not_allowed")
    key, source = extract(_page_text(session) if text is None else text)
    secrets.provider().set(f"{alias}.totp", key)
    return {"alias": alias, "captured": True, "source": source}
