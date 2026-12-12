import json
import stat
import sys

import pytest

from assay import peekaboo

GRANTED = ("Source: local runtime\nScreen Recording (Required): Granted\nAccessibility (Required): Granted\n"
           "Event Synthesizing (Optional): Granted\n")


def _exe(path, body):
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def pb(tmp_path, monkeypatch):
    """A fake peekaboo: logs argv; `permissions status` prints $tmp/perms; `app list --json` prints $tmp/apps.json."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "pb-calls.txt"
    (tmp_path / "perms").write_text(GRANTED)
    (tmp_path / "apps.json").write_text(json.dumps({"success": True, "data": {"count": 0, "apps": []}}))
    _exe(bindir / "peekaboo",
         f'#!/bin/sh\nline=""\nfor a in "$@"; do line="$line$a | "; done\necho "$line" >> "{log}"\n'
         f'if [ "$1" = "permissions" ]; then cat "{tmp_path}/perms"; fi\n'
         f'if [ "$1" = "app" ] && [ "$2" = "list" ]; then cat "{tmp_path}/apps.json"; fi\nexit 0\n')
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = lambda: [ln.rstrip(" |").split(" | ") for ln in log.read_text().splitlines()] if log.exists() else []
    return {"calls": calls, "dir": tmp_path}


def test_peekaboo_driver_allowed_for_desktop():
    from assay import apps
    assert apps.validate_app("notes", {"kind": "desktop", "driver": "peekaboo"})["driver"] == "peekaboo"
    with pytest.raises(Exception):
        apps.validate_app("site", {"kind": "web", "driver": "peekaboo"})


def test_available_needs_darwin_and_cli(pb, monkeypatch):
    assert peekaboo.available()
    monkeypatch.setattr(sys, "platform", "win32")
    assert not peekaboo.available()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert not peekaboo.available()


def test_permissions_parsed(pb):
    assert peekaboo.permissions() == {"screen_recording": True, "accessibility": True}
    (pb["dir"] / "perms").write_text(GRANTED.replace("Accessibility (Required): Granted",
                                                     "Accessibility (Required): Not Granted"))
    assert peekaboo.permissions() == {"screen_recording": True, "accessibility": False}
    assert ["peekaboo", "permissions", "status", "--no-remote"] in [["peekaboo", *c] for c in pb["calls"]()]


def test_setup_check_hints_missing_permission(run_cli, svc, project, pb):
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "notes", "--kind", "desktop", "--driver", "peekaboo", "--base-version", 1)
    (pb["dir"] / "perms").write_text(GRANTED.replace("Accessibility (Required): Granted",
                                                     "Accessibility (Required): Not Granted"))
    out = run_cli("setup", "check")
    notes = next(a for a in out["apps"] if a["name"] == "notes")
    assert notes["driver"] == "peekaboo" and notes["driver_available"] is True
    hint = " ".join(out["hints"])
    assert "Peekaboo needs Accessibility" in hint and "claude" in hint
    assert "Screen Recording" not in hint.split("Peekaboo needs", 1)[1].split(";")[0]
