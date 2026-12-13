import pytest

from assay.errors import NotFound


@pytest.fixture(autouse=True)
def acme(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    svc.update_project_settings("ACME", 1, {"environments": {"dev1": "https://dev1.acme.test"}})
    run_cli("app", "add", "client", "--kind", "desktop", "--base-version", 2)
    run_cli("app", "add", "admin", "--kind", "web", "--base-version", 3)


def ver(svc):
    return svc.get_project("ACME").settings_version


def test_string_env_gets_app_entry_keeps_url(run_cli, svc):
    run_cli("env", "app-set", "dev1", "client", "--build", r"\\builds\client\1.42", "--server", "dev1.acme.test",
            "--base-version", ver(svc))
    env = svc.get_project("ACME").settings["environments"]["dev1"]
    assert env["url"] == "https://dev1.acme.test"
    assert env["apps"] == {"client": {"build": r"\\builds\client\1.42", "server": "dev1.acme.test"}}


def test_environment_info_default_app_unchanged(svc):
    before = svc.environment_info("ACME", "dev1")
    assert svc.environment_info("ACME", "dev1", "web") == before
    assert before["url"] == "https://dev1.acme.test" and "app" not in before


def test_environment_info_other_app(run_cli, svc):
    run_cli("env", "app-set", "dev1", "admin", "--url", "https://admin.dev1.acme.test", "--base-version", ver(svc))
    info = svc.environment_info("ACME", "dev1", "admin")
    assert info["app"] == "admin" and info["url"] == "https://admin.dev1.acme.test"
    assert info["origin"] == "https://admin.dev1.acme.test"
    with pytest.raises(NotFound):
        svc.environment_info("ACME", "dev1", "client")


def test_desktop_needs_build_web_needs_url(run_cli, svc):
    run_cli("env", "app-set", "dev1", "client", "--url", "https://x.test", "--base-version", ver(svc), ok=False)
    run_cli("env", "app-set", "dev1", "admin", "--build", "1.0", "--base-version", ver(svc), ok=False)


def test_unknown_app_refused(run_cli, svc):
    run_cli("env", "app-set", "dev1", "mobile", "--url", "https://m.test", "--base-version", ver(svc), ok=False)


def test_default_app_url_sets_environment_url(run_cli, svc):
    run_cli("env", "app-set", "dev1", "web", "--url", "https://new.dev1.acme.test", "--base-version", ver(svc))
    env = svc.get_project("ACME").settings["environments"]["dev1"]
    assert env == {"url": "https://new.dev1.acme.test"}


def test_env_show_lists_default_app(run_cli, svc):
    run_cli("env", "app-set", "dev1", "client", "--build", "1.42", "--base-version", ver(svc))
    out = run_cli("env", "show", "dev1")
    assert out["url"] == "https://dev1.acme.test"
    assert out["apps"] == {"web": {"url": "https://dev1.acme.test"}, "client": {"build": "1.42"}}


def test_rules_survive_app_set(run_cli, svc):
    run_cli("env", "rule-add", "dev1", "--id", "reserve", "--when", "before", "--do", "Reserve", "--base-version", ver(svc))
    run_cli("env", "app-set", "dev1", "client", "--build", "1.42", "--base-version", ver(svc))
    assert [r["id"] for r in run_cli("env", "rules", "dev1")["before"]] == ["reserve"]
