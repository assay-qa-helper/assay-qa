import json
import stat

import pytest

from assay import browser_sessions


def _exe(path, body):
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Fake playwright-cli (with a playwright-core version beside it) and docker; both log their argv."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.txt"
    logger = f'#!/bin/sh\nline="$(basename $0)"\nfor a in "$@"; do line="$line | $a"; done\necho "$line" >> "{log}"\n'
    _exe(bindir / "playwright-cli", logger + "exit 0\n")
    _exe(bindir / "docker", logger + 'if [ "$1" = "ps" ]; then cat "' + str(tmp_path / "running") + '" 2>/dev/null; fi\nexit 0\n')
    core = bindir / "node_modules" / "playwright-core"
    core.mkdir(parents=True)
    (core / "package.json").write_text(json.dumps({"version": "1.66.0-alpha-2026-11-18"}))
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setattr(browser_sessions, "_wait_port", lambda port, timeout: None)
    calls = lambda: [ln.split(" | ") for ln in log.read_text().splitlines()] if log.exists() else []
    return {"calls": calls, "running": tmp_path / "running", "core": core}


@pytest.fixture(autouse=True)
def acme(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})


def test_image_tag_matches_playwright_core(tools):
    assert browser_sessions.playwright_version() == "1.66.0-alpha-2026-11-18"
    assert browser_sessions.default_image() == "mcr.microsoft.com/playwright:v1.66.0-noble"
    assert browser_sessions.server_version("mcr.microsoft.com/playwright:v1.65.2-noble") == "1.65.2"
    assert browser_sessions.server_version("registry.local/pw:latest") == "1.66.0"


def test_unknown_version_is_clear(tools):
    (tools["core"] / "package.json").unlink()
    with pytest.raises(Exception) as e:
        browser_sessions.playwright_version()
    assert e.value.code == "playwright_version_unknown"


def test_starts_container_once(run_cli, tools):
    run_cli("machine", "add", "pw", "--kind", "docker", "--port", "3100")
    run_cli("machine", "use", "pw", "--env", "dev1", "--app", "web")
    run_cli("browser", "open", "--session", "s1", "--env", "dev1")
    runs = [c for c in tools["calls"]() if c[:2] == ["docker", "run"]]
    assert len(runs) == 1
    run = runs[0]
    assert run[run.index("--name") + 1] == "assay-pw" and run[run.index("-p") + 1] == "127.0.0.1:3100:3000"
    assert "mcr.microsoft.com/playwright:v1.66.0-noble" in run
    assert run[-1] == "npx -y playwright@1.66.0 run-server --port 3000 --host 0.0.0.0"
    assert ["playwright-cli", "attach", "--endpoint=ws://127.0.0.1:3100/?browser=chromium", "--session=s1"] in tools["calls"]()
    tools["running"].write_text("assay-pw\n")
    run_cli("browser", "open", "--session", "s2", "--env", "dev1")
    assert len([c for c in tools["calls"]() if c[:2] == ["docker", "run"]]) == 1


def test_network_passed(run_cli, tools):
    run_cli("machine", "add", "pw", "--kind", "docker", "--network", "acme_default")
    run_cli("machine", "start", "pw")
    run = next(c for c in tools["calls"]() if c[:2] == ["docker", "run"])
    assert run[run.index("--network") + 1] == "acme_default"


def test_stop(run_cli, tools):
    run_cli("machine", "add", "pw", "--kind", "docker")
    run_cli("machine", "stop", "pw")
    assert ["docker", "stop", "assay-pw"] in tools["calls"]()


def test_start_refused_for_non_docker(run_cli, tools):
    run_cli("machine", "add", "vm", "--kind", "cdp", "--endpoint", "http://x:9222")
    run_cli("machine", "start", "vm", ok=False)


def test_version_without_numbers_is_clear(tools):
    (tools["core"] / "package.json").write_text(json.dumps({"version": "next"}))
    with pytest.raises(Exception) as e:
        browser_sessions.default_image()
    assert e.value.code == "playwright_version_unknown"


def test_docker_error_shows_the_cause_and_the_desktop_hint(run_cli, tools, tmp_path):
    _exe(tmp_path / "bin" / "docker",
         '#!/bin/sh\nif [ "$1" = "ps" ]; then exit 0; fi\n'
         'echo "Unable to find image \'x\' locally" >&2\n'
         'echo "docker: error getting credentials - err: exec: \\"docker-credential-desktop\\": executable file not found in \\$PATH" >&2\n'
         'echo "" >&2\necho "Run \'docker run --help\' for more information" >&2\nexit 125\n')
    run_cli("machine", "add", "pw", "--kind", "docker")
    out = run_cli("machine", "start", "pw", ok=False)
    msg = out["error"]["message"]
    assert "error getting credentials" in msg and "docker run --help" not in msg
    assert "/Applications/Docker.app/Contents/Resources/bin" in msg
