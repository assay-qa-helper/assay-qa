"""The `assay` CLI: every command prints exactly one JSON object.

Success: {"ok": true, ...}. Failure: {"ok": false, "error": {"code", "message"}}, exit 1.
A handler may return {"_plain": text} to print just that text (for shell substitution); errors stay JSON.
Command groups register handlers with @command(group, name, help=..., args=[...]).
"""
from __future__ import annotations

import argparse
import importlib
import json
import pkgutil
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from assay.errors import QAError

Handler = Callable[[argparse.Namespace], dict]


@dataclass
class _Command:
    group: str
    name: str
    help: str
    handler: Handler
    args: list[tuple[tuple, dict]] = field(default_factory=list)


_REGISTRY: dict[tuple[str, str], _Command] = {}


def arg(*flags: str, **kwargs: Any) -> tuple[tuple, dict]:
    """Describe one argparse argument for @command(args=[...])."""
    return (flags, kwargs)


def command(group: str, name: str, help: str = "", args: list[tuple[tuple, dict]] | None = None):
    def deco(fn: Handler) -> Handler:
        _REGISTRY[(group, name)] = _Command(group, name, help, fn, list(args or []))
        return fn

    return deco


def _load_groups() -> None:
    pkg = importlib.import_module(__name__)
    for mod in pkgutil.iter_modules(pkg.__path__):
        importlib.import_module(f"{__name__}.{mod.name}")


def _utf8_stdio() -> None:
    """Make stdin, stdout and stderr UTF-8 where Python chose another encoding (a Windows pipe without UTF-8 mode
    encodes cp1252 and fails on ✅ or CJK text). A stream that is already UTF-8 is left exactly as it is; one that
    cannot be reconfigured (replaced by a test harness, or already read from) is left too."""
    import codecs

    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            if codecs.lookup(stream.encoding).name == "utf-8":
                continue
            stream.reconfigure(encoding="utf-8", errors=stream.errors)
        except Exception:  # no encoding, no reconfigure, or data already read: keep the stream as it is
            continue


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="assay")
    parser.add_argument("--help-json", action="store_true")
    groups = parser.add_subparsers(dest="group")
    by_group: dict[str, argparse._SubParsersAction] = {}
    for (g, n), cmd in sorted(_REGISTRY.items()):
        if n == "":  # single-level command, e.g. `assay route "<message>"`
            p = groups.add_parser(g, help=cmd.help)
            for flags, kwargs in cmd.args:
                p.add_argument(*flags, **kwargs)
            p.set_defaults(_cmd=cmd)
            continue
        if g not in by_group:
            gp = groups.add_parser(g)
            by_group[g] = gp.add_subparsers(dest="name", required=True)
        # no abbreviated flags: the hook policy reads the command line, and `--ap` must never mean `--apply`
        p = by_group[g].add_parser(n, help=cmd.help, allow_abbrev=False)
        for flags, kwargs in cmd.args:
            p.add_argument(*flags, **kwargs)
        p.set_defaults(_cmd=cmd)
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    _load_groups()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] != ["hook"] and sys.stderr.isatty():  # a person at a terminal: say where Assay went
        from assay.hooks import MOVED_NOTICE

        sys.stderr.write(MOVED_NOTICE + "\n")
        sys.stderr.flush()
    parser = _parser()
    if argv[:1] == ["--help-json"]:
        _emit({"ok": True, "commands": {f"{g} {n}".strip(): c.help for (g, n), c in sorted(_REGISTRY.items())}})
        return 0
    try:
        ns = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        _emit({"ok": False, "error": {"code": "invalid", "message": "invalid arguments; see assay --help-json"}})
        return 1
    cmd = getattr(ns, "_cmd", None)
    if cmd is None:
        _emit({"ok": False, "error": {"code": "invalid", "message": "missing command; see assay --help-json"}})
        return 1
    from assay.cli import _common

    _common.BACKENDS.clear()
    try:
        result = cmd.handler(ns) or {}
        from assay.storage import db as storage_db

        notices = [f"{old} is now {new}" for svc in _common.BACKENDS for old, new in svc.alias_hits]
        for svc in _common.BACKENDS:
            old = getattr(getattr(svc, "db", None), "upgraded_from", None)
            if old:
                from assay.storage import migrate

                notices.append(storage_db.upgrade_message(old, migrate.bundled_version()))
        try:
            recorded = storage_db.pop_upgrade()  # also an upgrade an earlier process (the bootstrap) made
        except Exception:  # never fail a command over the announcement
            recorded = None
        if recorded:
            notices.append(storage_db.upgrade_message(*recorded))
        notices = list(dict.fromkeys(notices))
        if notices and "_plain" in result:  # plain output has no place for them: stderr keeps stdout as it was
            for n in notices:
                sys.stderr.write(f"notice: {n}\n")
        elif notices:
            result = {**result, "notices": notices}
    except QAError as exc:
        _emit({"ok": False, "error": exc.to_dict()})
        return 1
    except Exception as exc:  # keep the one-JSON-object contract even on unexpected errors
        _emit({"ok": False, "error": {"code": "error", "message": f"{type(exc).__name__}: {exc}"}})
        return 1
    if "_plain" in result:
        sys.stdout.write(str(result["_plain"]) + "\n")
        return 0
    _emit({"ok": True, **result})
    return 0
