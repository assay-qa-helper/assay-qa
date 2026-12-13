import json
import stat
import sys

import pytest

from assay import browser_sessions, peekaboo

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
         f'#!/bin/sh\nline=""\nfor a in "$@"; do line="$line$a | "; done\nprintf \'%s\\n\' "$line" >> "{log}"\n'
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
    import plistlib
    (bundle / "Contents" / "Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleIdentifier": "com.acme.notes", "CFBundleName": "Notes Dev", "CFBundleExecutable": "Acme Notes"}))
    run_cli("env", "app-set", "dev1", "notes", "--build", str(bundle), "--base-version", 3)
    return bundle


def _running(pb, *apps_):
    """apps_: (name, bundle_id, pid) tuples."""
    apps = [{"name": n, "bundle_id": b, "pid": pid, "process_start_identity_decimal": str(9000 + pid)}
            for n, b, pid in apps_]
    (pb["dir"] / "apps.json").write_text(json.dumps({"success": True, "data": {"count": len(apps), "apps": apps}}))


@pytest.fixture
def procs(monkeypatch, notes):
    """Which executable each pid runs (stands in for `ps`), and which pids are alive."""
    table = {}
    monkeypatch.setattr(browser_sessions, "_command_of", lambda pid: table.get(int(pid), ""))
    monkeypatch.setattr(browser_sessions, "_alive", lambda pid: int(pid) in table)
    return table


def _launch_makes_running(pb, pid=4321):
    """After `app launch`, the fake lists the app as running (as the real one would)."""
    _running(pb, ("Notes Dev", "com.acme.notes", pid))


def test_open_launches_app_not_running(run_cli, pb, notes, procs, monkeypatch):
    real_run = peekaboo.run

    def run(*args, **kw):
        out = real_run(*args, **kw)
        if args[:2] == ("app", "launch"):
            _launch_makes_running(pb)
            procs[4321] = str(notes / "Contents" / "MacOS" / "Acme Notes")
        return out
    monkeypatch.setattr(peekaboo, "run", run)
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    assert (out["driver"], out["app_target"], out["launched"]) == ("peekaboo", "PID:4321", True)
    assert ["app", "launch", str(notes), "--wait-ready", "--foreground"] in pb["calls"]()


def test_running_app_with_another_display_name_is_reused_not_quit(run_cli, pb, notes, procs):
    _running(pb, ("Finder", "com.apple.finder", 10), ("Notes Dev", "com.acme.notes", 77))
    procs[77] = str(notes / "Contents" / "MacOS" / "Acme Notes")
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")
    assert (out["launched"], out["app_target"]) == (False, "PID:77")
    assert not any(c[:2] == ["app", "launch"] for c in pb["calls"]())
    run_cli("browser", "close", "--session", "s-notes")
    assert not any(c[:2] == ["app", "quit"] for c in pb["calls"]())


def test_same_bundle_running_from_elsewhere_is_refused(run_cli, pb, notes, procs):
    _running(pb, ("Notes", "com.acme.notes", 88))
    procs[88] = "/Applications/Acme Notes.app/Contents/MacOS/Acme Notes"
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes", ok=False)
    assert out["error"]["code"] == "app_conflict" and "/Applications" in out["error"]["message"]
    assert not any(c[:2] == ["app", "launch"] for c in pb["calls"]())


def test_close_quits_only_what_assay_launched_by_pid_and_identity(run_cli, pb, notes, procs, monkeypatch):
    test_open_launches_app_not_running(run_cli, pb, notes, procs, monkeypatch)
    run_cli("browser", "close", "--session", "s-notes")
    assert ["app", "quit", "--pid", "4321", "--expected-process-start-identity", "13321"] in pb["calls"]()


def test_close_when_app_already_gone_is_fine(run_cli, pb, notes, procs, monkeypatch):
    test_open_launches_app_not_running(run_cli, pb, notes, procs, monkeypatch)
    procs.clear()
    out = run_cli("browser", "close", "--session", "s-notes")
    assert out["closed"] == "s-notes" and not any(c[:2] == ["app", "quit"] for c in pb["calls"]())


def test_second_session_on_the_same_app_is_refused(run_cli, pb, notes, procs):
    _running(pb, ("Notes Dev", "com.acme.notes", 77))
    procs[77] = str(notes / "Contents" / "MacOS" / "Acme Notes")
    run_cli("browser", "open", "--session", "s-1", "--env", "dev1", "--app", "notes")
    out = run_cli("browser", "open", "--session", "s-2", "--env", "dev1", "--app", "notes", ok=False)
    assert out["error"]["code"] == "session_open" and "s-1" in out["error"]["message"]


def test_unexpected_app_list_output_is_a_clear_error(run_cli, pb, notes, procs):
    (pb["dir"] / "apps.json").write_text("Warning: bridge restarted\n{")
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes", ok=False)
    assert out["error"]["code"] == "invalid" and "app list" in out["error"]["message"]


def test_build_must_be_an_app(run_cli, pb, notes, svc, tmp_path, procs):
    prog = tmp_path / "tool"
    _exe(prog, "#!/bin/sh\n")
    run_cli("env", "app-set", "dev1", "notes", "--build", str(prog), "--base-version",
            svc.get_project("ACME").settings_version)
    out = run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes", ok=False)
    assert out["error"]["code"] == "bad_build"


def test_remote_machine_refused(run_cli, pb, notes, procs):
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


@pytest.fixture
def opened(run_cli, pb, notes, procs):
    _running(pb, ("Notes Dev", "com.acme.notes", 77))
    procs[77] = str(notes / "Contents" / "MacOS" / "Acme Notes")
    run_cli("browser", "open", "--session", "s-notes", "--env", "dev1", "--app", "notes")


def _types(pb):
    return [c for c in pb["calls"]() if c and c[0] == "type"]


def test_fill_desktop_types_through_peekaboo_never_prints(run_cli, pb, cred, opened, capsys):
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "notes",
                  "--window", "Sign in")
    assert out["filled"] is True and out["confirmed"] is True and SECRET not in json.dumps(out)
    assert _types(pb) == [["type", "--app", "PID:77", "--window-title", "Sign in", f"--text={SECRET}"]]


def test_fill_desktop_types_secrets_literally(run_cli, pb, cred, opened):
    from assay import secrets
    secrets.provider().set("editor.password", "-a\\nb\\\\c")  # -a\nb\\c: never Peekaboo escapes
    run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "notes",
            "--window", "Sign in")
    texts = [c[-1] for c in _types(pb)]
    assert texts == ["--text=-a", "--text=\\\\", "--text=nb", "--text=\\\\", "--text=\\\\", "--text=c"]


def test_fill_desktop_unconfirmed_typing_is_reported_not_failed(run_cli, pb, cred, opened, tmp_path):
    _exe(tmp_path / "bin" / "peekaboo", (tmp_path / "bin" / "peekaboo").read_text().replace(
        "exit 0\n", 'if [ "$1" = "type" ]; then echo "Error: Typing did not return an accepted outcome."; exit 1; fi\nexit 0\n'))
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "notes",
                  "--window", "Sign in")
    assert out["filled"] is True and out["confirmed"] is False


def test_fill_desktop_refused_before_typing_is_an_error_without_output(run_cli, pb, cred, opened, tmp_path):
    _exe(tmp_path / "bin" / "peekaboo", (tmp_path / "bin" / "peekaboo").read_text().replace(
        "exit 0\n", 'if [ "$1" = "type" ]; then echo "refused before dispatch: multiple eligible windows $*"; exit 1; fi\nexit 0\n'))
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "notes", ok=False)
    assert "--window" in out["error"]["message"] and SECRET not in json.dumps(out)
    assert len(_types(pb)) == 1


def test_fill_desktop_refuses_target_and_app_together(run_cli, pb, cred, opened):
    run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "notes",
            "--target", "e5", ok=False)


def test_fill_desktop_needs_open_session(run_cli, pb, cred):
    out = run_cli("secret", "fill", "editor", "--field", "password", "--session", "nope", "--app", "notes", ok=False)
    assert "nope" in out["error"]["message"] and SECRET not in json.dumps(out)
    assert not any(c and c[0] == "type" for c in pb["calls"]())


def test_fill_desktop_totp_code(run_cli, pb, cred, opened, monkeypatch):
    monkeypatch.setattr("time.time", lambda: 59)
    run_cli("secret", "fill", "editor", "--field", "totp", "--session", "s-notes", "--app", "notes")
    assert _types(pb) == [["type", "--app", "PID:77", "--text=287082"]]


def test_fill_without_app_still_needs_target(run_cli, pb, cred):
    run_cli("secret", "fill", "editor", "--field", "password", "--session", "s1", ok=False)


def test_fill_desktop_app_must_match_session(run_cli, pb, cred, opened):
    run_cli("secret", "fill", "editor", "--field", "password", "--session", "s-notes", "--app", "other", ok=False)
    assert not any(c and c[0] == "type" for c in pb["calls"]())


def test_permissions_unreadable_gives_no_hint(pb):
    (pb["dir"] / "perms").write_text("Peekaboo 5 says: all good\n")
    assert peekaboo.permissions() is None
    assert peekaboo.permission_hint("notes") is None


def test_setup_check_hint_once_for_several_peekaboo_apps(run_cli, svc, project, pb):
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "notes", "--kind", "desktop", "--driver", "peekaboo", "--base-version", 1)
    run_cli("app", "add", "mail", "--kind", "desktop", "--driver", "peekaboo", "--base-version", 2)
    (pb["dir"] / "perms").write_text(GRANTED.replace("Accessibility (Required): Granted",
                                                     "Accessibility (Required): Not Granted"))
    hints = run_cli("setup", "check")["hints"]
    assert sum("Peekaboo needs" in h for h in hints) == 1


def test_setup_check_warns_when_peekaboo_server_is_named_otherwise(run_cli, svc, project, pb, monkeypatch):
    from assay import plugin_config
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("pb", "peekaboo"), ("jira", "npx")])
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "notes", "--kind", "desktop", "--driver", "peekaboo", "--base-version", 1)
    hints = " ".join(run_cli("setup", "check")["hints"])
    assert "pb" in hints and "named peekaboo" in hints
