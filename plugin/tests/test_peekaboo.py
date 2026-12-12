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


@pytest.fixture
def notes(run_cli, svc, project, pb, tmp_path):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("app", "add", "notes", "--kind", "desktop", "--driver", "peekaboo", "--base-version", 2)
    bundle = tmp_path / "Acme Notes.app"
    (bundle / "Contents" / "MacOS").mkdir(parents=True)
    _exe(bundle / "Contents" / "MacOS" / "Acme Notes", "#!/bin/sh\n")
    run_cli("env", "app-set", "dev1", "notes", "--build", str(bundle), "--base-version", 3)
    return bundle


def _running(pb, *names):
    apps = [{"name": n, "pid": 100 + i, "bundle_id": f"com.acme.{i}"} for i, n in enumerate(names)]
    (pb["dir"] / "apps.json").write_text(json.dumps({"success": True, "data": {"count": len(apps), "apps": apps}}))


def test_open_launches_app_not_running(run_cli, pb, notes):
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    assert (out["driver"], out["app_target"], out["launched"]) == ("peekaboo", "Acme Notes", True)
    assert ["app", "launch", str(notes), "--wait-ready", "--foreground"] in pb["calls"]()


def test_open_does_not_relaunch_running_app(run_cli, pb, notes):
    _running(pb, "Finder", "Acme Notes")
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    assert out["launched"] is False
    assert not any(c[:2] == ["app", "launch"] for c in pb["calls"]())


def test_close_quits_only_what_assay_launched(run_cli, pb, notes):
    run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    run_cli("browser", "close", "--session", "s-notes")
    assert ["app", "quit", "Acme Notes"] in pb["calls"]()
    _running(pb, "Acme Notes")
    run_cli("browser", "open", "--session", "s-2", "--env", "dev1", "--app", "notes")
    before = len([c for c in pb["calls"]() if c[:2] == ["app", "quit"]])
    out = run_cli("browser", "close", "--session", "s-2")
    assert len([c for c in pb["calls"]() if c[:2] == ["app", "quit"]]) == before and out["mode"] == "peekaboo"


def test_build_must_be_an_app(run_cli, pb, notes, svc, tmp_path):
    prog = tmp_path / "tool"
    _exe(prog, "#!/bin/sh\n")
    run_cli("env", "app-set", "dev1", "notes", "--build", str(prog), "--base-version",
            svc.get_project("ACME").settings_version)
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes", ok=False)
    assert out["error"]["code"] == "bad_build"


def test_remote_machine_refused(run_cli, pb, notes):
    run_cli("machine", "add", "vm", "--kind", "cdp", "--endpoint", "http://10.0.0.5:9222")
    run_cli("machine", "use", "vm", "--env", "dev1", "--app", "notes")
    run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes", ok=False)


SECRET = "N0tes-Pa55-word!"


@pytest.fixture
def cred(svc, notes):
    from assay import secrets
    svc.add_credential("ACME", "editor", "login_totp")
    secrets.provider().set("editor.password", SECRET)
    secrets.provider().set("editor.totp", "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")


def test_fill_desktop_types_through_peekaboo_never_prints(run_cli, pb, cred, capsys):
    run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "notes")
    assert out["filled"] is True and SECRET not in json.dumps(out)
    assert ["type", "--app", "Acme Notes", "--text", SECRET] in pb["calls"]()


def test_fill_desktop_needs_open_session(run_cli, pb, cred):
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "nope", "--app", "notes", ok=False)
    assert "nope" in out["error"]["message"] and SECRET not in json.dumps(out)
    assert not any(c and c[0] == "type" for c in pb["calls"]())


def test_fill_desktop_totp_code(run_cli, pb, cred, monkeypatch):
    run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    monkeypatch.setattr("time.time", lambda: 59)
    run_cli("secret", "fill", "editor", "--field", "totp", "--session", "s-notes", "--app", "notes")
    assert ["type", "--app", "Acme Notes", "--text", "287082"] in pb["calls"]()


def test_fill_without_app_still_needs_target(run_cli, pb, cred):
    run_cli("secret", "fill", "editor", "--field", "password", "--session", "s1", ok=False)


def test_fill_desktop_app_must_match_session(run_cli, pb, cred):
    run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "other", ok=False)
    assert not any(c and c[0] == "type" for c in pb["calls"]())
