"""How a shell command line names its programs, for the PreToolUse gate.

A gate pattern is written for the plain form of a command (`glab issue close 12`), but the shell runs the same program
for `"glab" …`, `GLAB …` (macOS file names ignore case), `glab.exe …`, `g\\lab …`, `/opt/homebrew/bin/glab …`, a line
continued with a backslash, or behind `env`, `sudo` or `xargs`. `normalise` gives a copy of the line in which only the
command word of each simple command is written plainly; arguments are left exactly as written. The gate matches its
patterns against the line and against this copy, so a pattern can only match more.

Stdlib only, Python 3.9 syntax: the hook imports this module.
"""
from __future__ import annotations

import re

VENDOR_CLIS = frozenset(("glab", "gh", "az", "assay"))
# Programs that run the command after them, with the flags of theirs that take a value (the value is skipped too).
_WRAPPERS = {
    "env": frozenset(("-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-P")),
    "command": frozenset(),
    "sudo": frozenset(("-u", "--user", "-g", "--group", "-C", "--close-from", "-D", "--chdir", "-h", "--host", "-p",
                       "--prompt", "-U", "--other-user", "-r", "--role", "-t", "--type", "-T", "--command-timeout")),
    "time": frozenset(("-f", "--format", "-o", "--output")),
    "nohup": frozenset(),
    "exec": frozenset(("-a",)),
    "xargs": frozenset(("-I", "-L", "-n", "-P", "-s", "-E", "-e", "-d", "-a", "--arg-file", "--delimiter",
                        "--max-args", "--max-procs", "--max-chars", "--max-lines", "--eof", "--replace")),
}
# Words that may come before a command word without being one.
_KEYWORDS = frozenset(("!", "{", "if", "then", "else", "elif", "do", "while", "until"))
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECT_RE = re.compile(r"\d*(?:&>>?|>>?|<<?<?|>&|<&|>\||<>)")
_EXE_RE = re.compile(r"\.(?:exe|cmd|bat)$", re.I)


def join_continuations(command: str) -> str:
    """The line with each backslash-newline outside single quotes removed, as the shell joins continued lines."""
    out, i, quote = [], 0, None
    while i < len(command):
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
            out.append(ch)
            i += 1
            continue
        if ch == "\\":
            if command.startswith("\n", i + 1):
                i += 2
                continue
            if command.startswith("\r\n", i + 1):
                i += 3
                continue
            out.append(command[i:i + 2])
            i += 2
            continue
        if ch == '"':
            quote = None if quote == '"' else '"'
        elif ch == "'" and quote is None:
            quote = "'"
        out.append(ch)
        i += 1
    return "".join(out)


def unquote(word: str) -> str:
    """A word with its shell quoting and backslash escapes removed (an unterminated quote runs to the end)."""
    out, i, quote = [], 0, None
    while i < len(word):
        ch = word[i]
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                out.append(ch)
        elif ch == "\\" and i + 1 < len(word):
            nxt = word[i + 1]
            if quote == '"' and nxt not in '"\\$`':
                out.append(ch)
            out.append(nxt)
            i += 1
        elif ch == '"':
            quote = None if quote == '"' else '"'
        elif ch == "'" and quote is None:
            quote = "'"
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def cli_name(word: str) -> str:
    """The program a (shell-unquoted) command word runs, as a vendor CLI's name: its base name, lower-cased, without
    `.exe`; `glab` for `/opt/homebrew/bin/GLAB.exe`."""
    base = re.split(r"[/\\]", word)[-1]
    return _EXE_RE.sub("", base).lower()


def plain_command_word(raw: str) -> str:
    """A command word as written -> the word written plainly: unquoted, without `.exe`, its directory kept, and
    lower-cased when it names a vendor CLI."""
    word = unquote(raw)
    cut = word.rfind("/") + 1
    prefix, base = word[:cut], _EXE_RE.sub("", word[cut:])
    if base.lower() in VENDOR_CLIS:
        return prefix + base.lower()
    if "\\" in raw and not re.search(r"['\"]", raw):  # a Windows path (C:\tools\gh.exe), read by PowerShell
        win_cut = raw.rfind("\\") + 1
        if cli_name(raw[win_cut:]) in VENDOR_CLIS:
            return raw[:win_cut] + cli_name(raw[win_cut:])
    return prefix + base


def _words(text: str):
    """The line as events: ("word", start, end, starts_command, fragment), ("open",) and ("close",) for `(`, `$(` and
    backticks. starts_command is True for the first word after a command separator (`;`, `|`, `&`, newline) or an
    open; fragment is True for the rest of a word that a `$(…)` interrupted (`X=$(cmd)rest`)."""
    words = []
    i, n = 0, len(text)
    quote = None  # None, "'" or '"'
    stack = []  # the quote state to restore when a `(`, `$(` or backtick closes
    start = None
    command_next = True
    fragment = False

    def end_word(at):
        nonlocal start, command_next, fragment
        if start is not None:
            words.append(("word", start, at, command_next, fragment))
            command_next = False
            start = None
        fragment = False

    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch == "\\":
            if start is None:
                start = i
            i += 2
            continue
        opens = ch == "`" and not (stack and stack[-1][0] == "`")
        if (ch == "$" and text.startswith("(", i + 1)) or (ch == "(" and quote is None) or opens:
            end_word(i)
            words.append(("open",))
            stack.append((ch, quote))
            quote = None
            i += 2 if ch == "$" else 1
            command_next = True
            continue
        if (ch == ")" and quote is None and stack and stack[-1][0] != "`") or (ch == "`" and stack
                                                                                and stack[-1][0] == "`"):
            end_word(i)
            words.append(("close",))
            opener, quote = stack.pop()
            i += 1
            command_next = False
            fragment = opener != "("  # `$(…)rest` and `` `…`rest ``: the word goes on
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in "'\"":
            if start is None:
                start = i
            quote = ch
            i += 1
            continue
        if ch in " \t":
            end_word(i)
            i += 1
            continue
        if ch == "&" and ((i > 0 and text[i - 1] in "<>" and start is not None) or text.startswith(">", i + 1)):
            if start is None:
                start = i
            i += 1
            continue
        if ch in ";|&\n\r)":
            end_word(i)
            command_next = True
            i += 1
            continue
        if start is None:
            start = i
        i += 1
    end_word(n)
    return words


def normalise(command: str) -> str:
    """The line with continued lines joined and the command word of each simple command written plainly (see
    `plain_command_word`); every other word as written. Leading assignments (`X=1`), redirections, the keywords
    `if`/`then`/`do`/… and the wrappers `env`, `command`, `sudo`, `time`, `nohup`, `exec`, `xargs` (with their flags)
    are skipped to find the command word."""
    text = join_continuations(command)
    out, last = [], 0
    looking = False  # still looking for the command word of the current simple command
    wrapper = None  # the wrapper whose flags are being skipped
    skip_value = False
    outer = []  # the search state of the enclosing command, restored when a `(`, `$(` or backtick closes
    for event in _words(text):
        if event[0] == "open":
            outer.append((looking, wrapper, skip_value))
            continue
        if event[0] == "close":
            looking, wrapper, skip_value = outer.pop() if outer else (False, None, False)
            continue
        _kind, start, end, starts_command, fragment = event
        raw = text[start:end]
        if starts_command:
            looking, wrapper, skip_value = True, None, False
        if not looking or fragment:
            continue
        if skip_value:
            skip_value = False
            continue
        word = unquote(raw)
        if _REDIRECT_RE.fullmatch(word):
            skip_value = True  # the operator alone: its target is the next word
            continue
        if _REDIRECT_RE.match(word) or word in _KEYWORDS or _ASSIGNMENT_RE.match(word):
            continue
        if wrapper is not None and word.startswith("-"):
            skip_value = word in _WRAPPERS[wrapper]
            continue
        plain = plain_command_word(raw)
        if plain != raw:
            out.append(text[last:start])
            out.append(plain)
            last = end
        if plain in _WRAPPERS:
            wrapper = plain
            continue
        looking = False
    out.append(text[last:])
    return "".join(out)
