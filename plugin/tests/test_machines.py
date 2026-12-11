import pytest

from assay import config


@pytest.fixture(autouse=True)
def acme(run_cli, project):
    run_cli("project", "use", "ACME")


def test_local_builtin(run_cli):
    assert run_cli("machine", "list")["machines"] == [{"name": "local", "kind": "local", "builtin": True}]
    run_cli("machine", "add", "local", "--kind", "local", ok=False)
    run_cli("machine", "remove", "local", ok=False)


def test_add_list_remove(run_cli):
    run_cli("machine", "add", "win-vm", "--kind", "playwright-server", "--endpoint", "ws://win-vm:3000")
    names = [m["name"] for m in run_cli("machine", "list")["machines"]]
    assert names == ["local", "win-vm"]
    run_cli("machine", "remove", "win-vm")
    assert [m["name"] for m in run_cli("machine", "list")["machines"]] == ["local"]


@pytest.mark.parametrize("argv", [("a", "--kind", "playwright-server"), ("a", "--kind", "cdp"),
                                  ("a", "--kind", "docker"), ("a", "--kind", "screen"), ("a", "--kind", "ftp"),
                                  ("Bad", "--kind", "runner")])
def test_kind_fields_validated(run_cli, argv):
    run_cli("machine", "add", *argv, ok=False)


def test_use_per_project_env_app(run_cli, svc):
    run_cli("machine", "add", "pw", "--kind", "docker", "--image", "mcr.microsoft.com/playwright:v1.50.0")
    run_cli("machine", "use", "pw", "--env", "dev1", "--app", "web")
    assert config.machine_for("ACME", "dev1", "web") == "pw"
    assert config.machine_for("ACME", "dev2", "web") == "local"
    assert config.machine_for("OTHER", "dev1", "web") == "local"
    run_cli("machine", "use", "local", "--env", "dev1", "--app", "web")
    assert config.machine_for("ACME", "dev1", "web") == "local"
    run_cli("machine", "use", "nope", "--env", "dev1", "--app", "web", ok=False)


def test_remove_in_use_refused(run_cli):
    run_cli("machine", "add", "vm", "--kind", "screen", "--host", "vm.local", "--via", "vnc")
    run_cli("machine", "use", "vm", "--env", "dev1", "--app", "web")
    out = run_cli("machine", "remove", "vm", ok=False)
    assert "dev1" in out["error"]["message"]


def test_never_in_project_settings(run_cli, svc):
    run_cli("machine", "add", "vm", "--kind", "runner", "--host", "ci-runner-1")
    run_cli("machine", "use", "vm", "--env", "dev1", "--app", "web")
    settings = svc.get_project("ACME").settings or {}
    assert "machines" not in settings and "machine_for" not in settings


def test_setup_check_shows_machine(run_cli, svc):
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("machine", "add", "pw", "--kind", "cdp", "--endpoint", "http://127.0.0.1:9222")
    run_cli("machine", "use", "pw", "--env", "dev1", "--app", "web")
    apps = run_cli("setup", "check")["apps"]
    assert apps[0]["machines"] == {"dev1": "pw"}
