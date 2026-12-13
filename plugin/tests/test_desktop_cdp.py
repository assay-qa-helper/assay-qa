import os
import stat
import sys
import time

import pytest

from assay import browser_sessions

FAKE_APP = '''#!{py}
import http.server, json, sys
port = int(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--remote-debugging-port=")))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({{"Browser": "FakeElectron/1.0"}}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''
SILENT_APP = "#!/bin/sh\nsleep 60\n"


def _exe(path, body):
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def pw(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.txt"
    _exe(bindir / "playwright-cli", f'#!/bin/sh\nline=""\nfor a in "$@"; do line="$line$a | "; done\necho "$line" >> "{log}"\n')
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    return lambda: [ln.rstrip(" |").split(" | ") for ln in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def desktop(run_cli, svc, project, tmp_path):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("app", "add", "client", "--kind", "desktop", "--driver", "cdp", "--base-version", 2)
    app = _exe(tmp_path / "acme-client", FAKE_APP.format(py=sys.executable))
    run_cli("env", "app-set", "dev1", "client", "--build", str(app), "--base-version", 3)
    return app


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_desktop_cdp_driver_allowed(run_cli, desktop):
    client = next(a for a in run_cli("app", "list")["apps"] if a["name"] == "client")
    assert client["driver"] == "cdp"


def test_launch_and_attach(run_cli, pw, desktop):
    out = run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    call = pw()[0]
    assert call[0] == "attach" and call[1].startswith("--cdp=http://127.0.0.1:") and call[2] == "--session=s-client"
    assert len(pw()) == 1  # no goto for a desktop app
    assert out["mode"] == "attach" and out["launched"] is True
    run_cli("browser", "close", "--session", "s-client")


def test_close_terminates_launched_app(run_cli, pw, desktop):
    run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    pid = browser_sessions._read()["s-client"]["pid"]
    assert _alive(pid)
    run_cli("browser", "close", "--session", "s-client")
    assert pw()[-1] == ["-s=s-client", "detach"]
    for _ in range(50):
        if not _alive(pid):
            break
        time.sleep(0.1)
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
    assert not _alive(pid)


def test_app_bundle_resolves_executable(tmp_path):
    bundle = tmp_path / "Acme.app" / "Contents" / "MacOS"
    bundle.mkdir(parents=True)
    _exe(bundle / "Acme", "#!/bin/sh\n")
    assert browser_sessions.app_executable(str(tmp_path / "Acme.app")) == str(bundle / "Acme")
    assert browser_sessions.app_executable(str(bundle / "Acme")) == str(bundle / "Acme")


def test_app_that_never_listens_is_killed(run_cli, pw, desktop, svc, monkeypatch, tmp_path):
    silent = _exe(tmp_path / "silent-app", SILENT_APP)
    run_cli("env", "app-set", "dev1", "client", "--build", str(silent), "--base-version",
            svc.get_project("ACME").settings_version)
    monkeypatch.setattr(browser_sessions, "LAUNCH_TIMEOUT", 1)
    out = run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client", ok=False)
    assert out["error"]["code"] == "app_did_not_start" and "silent-app" in out["error"]["message"]
    assert pw() == []


def test_cdp_machine_attaches_without_launch(run_cli, pw, desktop):
    run_cli("machine", "add", "win", "--kind", "cdp", "--endpoint", "http://10.0.0.7:9222")
    run_cli("machine", "use", "win", "--env", "dev1", "--app", "client")
    out = run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    assert pw() == [["attach", "--cdp=http://10.0.0.7:9222", "--session=s-client"]]
    assert out["launched"] is False


def test_desktop_only_project_default_app(run_cli, svc, project, tmp_path):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"apps": {"client": {"kind": "desktop", "driver": "cdp"}},
                                            "environments": {"dev1": {"apps": {"client": {"build": "/x/app"}}}}})
    assert svc.environment_info("ACME", "dev1", "client")["build"] == "/x/app"


FAMILY_APP = """#!{py}
import http.server, json, subprocess, sys
child = subprocess.Popen(["sleep", "60"])
open(sys.argv[0] + ".child", "w").write(str(child.pid))
port = int(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--remote-debugging-port=")))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"{{}}")
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


def _gone(pid):
    for _ in range(60):
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_close_kills_the_whole_app_even_when_detach_fails(run_cli, pw, desktop, svc, tmp_path, monkeypatch):
    family = _exe(tmp_path / "family-app", FAMILY_APP.format(py=sys.executable))
    run_cli("env", "app-set", "dev1", "client", "--build", str(family), "--base-version",
            svc.get_project("ACME").settings_version)
    run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    pid = browser_sessions._read()["s-client"]["pid"]
    child = int((tmp_path / "family-app.child").read_text())
    _exe(tmp_path / "bin" / "playwright-cli", "#!/bin/sh\nexit 1\n")  # detach fails
    out = run_cli("browser", "close", "--session", "s-client", ok=False)
    assert "detach" in out["error"]["message"]
    assert _gone(pid) and _gone(child)
    assert "s-client" not in browser_sessions._read()


def test_stale_pid_of_another_program_is_not_killed(tmp_path):
    import subprocess
    other = subprocess.Popen(["sleep", "30"])
    try:
        browser_sessions._remember("s-old", {"mode": "attach", "app": "client", "machine": "local",
                                             "pid": other.pid, "exe": "/Applications/Acme.app/Contents/MacOS/Acme"})
        browser_sessions._stop_launched(browser_sessions._read()["s-old"])
        time.sleep(0.3)
        assert other.poll() is None
    finally:
        other.kill()


@pytest.mark.parametrize("build", ["2.4.1", "acme-client", "relative/path/app", "/no/such/app"])
def test_build_must_be_an_existing_absolute_program(run_cli, pw, desktop, svc, build):
    run_cli("env", "app-set", "dev1", "client", "--build", build, "--base-version",
            svc.get_project("ACME").settings_version)
    out = run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client", ok=False)
    assert out["error"]["code"] == "bad_build" and pw() == []


def test_proxy_settings_do_not_break_the_readiness_check(run_cli, pw, desktop, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setattr(browser_sessions, "LAUNCH_TIMEOUT", 5)
    run_cli("browser", "open", "--session", "s-client", "--env", "dev1", "--app", "client")
    run_cli("browser", "close", "--session", "s-client")
