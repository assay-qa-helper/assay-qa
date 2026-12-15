"""Settings from Claude Code's install form (userConfig) and the automatic first-start install."""
import json
from pathlib import Path

import pytest

from assay import config, hooks, plugin_config
from assay.errors import Invalid

REAL_MCP_SERVERS = plugin_config._mcp_servers  # conftest hides this machine's servers from every test

PLUGIN = Path(__file__).resolve().parents[1]


def opts_env(**values):
    return {f"CLAUDE_PLUGIN_OPTION_{k.upper()}": v for k, v in values.items()}


def test_read_options_lowercases_and_drops_empty():
    env = {**opts_env(tracker="youtrack", tracker_url=" https://yt.example.test ", database_url=""), "PATH": "/bin"}
    assert plugin_config.read_options(env) == {"tracker": "youtrack", "tracker_url": "https://yt.example.test"}


def test_parse_environments():
    assert plugin_config.parse_environments("local=http://localhost:3000, staging = https://staging.example.test") == {
        "local": "http://localhost:3000", "staging": "https://staging.example.test"}
    with pytest.raises(Invalid, match="name=url"):
        plugin_config.parse_environments("http://localhost:3000")
    with pytest.raises(Invalid, match="http"):
        plugin_config.parse_environments("local=localhost:3000")


def test_unsupported_tracker_rejected(qa_home, svc):
    with pytest.raises(Invalid, match="linear.*not supported"):
        plugin_config.apply({"tracker": "linear", "project_key": "ACME"}, lambda: svc)


def test_jira_api_access_stores_token_alias_and_email(qa_home, svc):
    out = plugin_config.apply({"tracker": "jira", "tracker_access": "api", "project_key": "ACME",
                               "tracker_url": "https://acme.atlassian.net/", "tracker_email": "qa@example.test",
                               "tracker_token": "tok"}, lambda: svc)
    assert out["missing"] == []
    assert config.secret("jira") == "tok"
    assert svc.get_project("ACME").settings["tracker"] == {
        "type": "jira", "access": "api", "base_url": "https://acme.atlassian.net", "token_alias": "jira",
        "email": "qa@example.test"}


def test_jira_cloud_api_without_email_reports_it_missing(qa_home, svc):
    out = plugin_config.apply({"tracker": "jira", "tracker_access": "api", "project_key": "ACME",
                               "tracker_url": "https://acme.atlassian.net", "tracker_token": "tok"}, lambda: svc)
    assert "tracker_email" in out["missing"]


def test_jira_server_api_needs_no_email(qa_home, svc):
    out = plugin_config.apply({"tracker": "jira", "tracker_access": "api", "project_key": "ACME",
                               "tracker_url": "https://jira.example.test", "tracker_token": "tok"}, lambda: svc)
    assert out["missing"] == []


def test_jira_mcp_access_still_works(qa_home, svc):
    out = plugin_config.apply({"tracker": "jira", "tracker_access": "mcp", "project_key": "ACME",
                               "tracker_url": "https://acme.atlassian.net"}, lambda: svc)
    assert svc.get_project("ACME").settings["tracker"] == {
        "type": "jira", "access": "mcp", "base_url": "https://acme.atlassian.net"}
    assert out["missing"] == []


def test_mcp_access_needs_no_token(qa_home, svc):
    out = plugin_config.apply({"tracker": "youtrack", "tracker_access": "mcp", "project_key": "ACME"}, lambda: svc)
    assert out["missing"] == []
    assert svc.get_project("ACME").settings["tracker"]["access"] == "mcp"


def test_apply_creates_project_and_stores_token(qa_home, svc):
    out = plugin_config.apply({"tracker": "youtrack", "tracker_url": "https://yt.example.test",
                               "tracker_token": "perm:abc", "project_key": "ACME", "project_name": "Acme Notes",
                               "browser_driver": "cli", "environments": "local=http://localhost:3000"}, lambda: svc)
    p = svc.get_project("ACME")
    assert p.settings["tracker"] == {"type": "youtrack", "access": "api", "base_url": "https://yt.example.test",
                                     "token_alias": "youtrack"}
    assert p.settings["environments"] == {"local": "http://localhost:3000"}
    assert config.secret("youtrack") == "perm:abc"
    cfg = config.load()
    assert cfg["active_project"] == "ACME" and cfg["browser_driver"] == "cli"
    assert out["missing"] == []
    assert "perm:abc" not in json.dumps(out)


def test_apply_updates_existing_project_keeping_other_settings(qa_home, svc):
    svc.create_project("ACME", "Acme Notes", {"environments": {"staging": "https://s.example.test"}, "roles": {"x": {}}})
    plugin_config.apply({"tracker_url": "https://yt2.example.test", "project_key": "ACME",
                         "environments": "local=http://localhost:3000"}, lambda: svc)
    s = svc.get_project("ACME").settings
    assert s["tracker"]["base_url"] == "https://yt2.example.test"
    assert s["environments"] == {"staging": "https://s.example.test", "local": "http://localhost:3000"}
    assert s["roles"] == {"x": {}}


def test_apply_reports_what_is_missing(qa_home, svc):
    out = plugin_config.apply({"tracker_url": "https://yt.example.test"}, lambda: svc)
    assert set(out["missing"]) == {"project_key", "tracker_token"}


def test_session_start_installs_in_background_when_venv_missing(qa_home, monkeypatch):
    started = []
    monkeypatch.setattr(plugin_config, "_spawn_setup", lambda log: started.append(log))
    msg = hooks.session_start(env={})
    assert started and "installing" in msg.lower()
    # A second start while the install is still running does not start another one.
    msg2 = hooks.session_start(env={})
    assert len(started) == 1 and "installing" in msg2.lower()


def test_bootstrap_needed_follows_plugin_version(qa_home):
    venv_py = config.paths.venv_dir() / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("")
    assert plugin_config.bootstrap_needed()
    plugin_config.write_stamp()
    assert not plugin_config.bootstrap_needed()
    (config.paths.venv_dir() / ".assay-stamp").write_text("old")
    assert plugin_config.bootstrap_needed()


def test_session_start_applies_changed_options_once(qa_home, svc, monkeypatch):
    monkeypatch.setattr(plugin_config, "bootstrap_needed", lambda: False)
    monkeypatch.setattr(hooks, "_default_backend", lambda: svc)
    env = opts_env(tracker_url="https://yt.example.test", tracker_token="perm:abc", project_key="ACME")
    calls = []
    real = plugin_config.apply
    monkeypatch.setattr(plugin_config, "apply", lambda o, f: calls.append(o) or real(o, f))
    hooks.session_start(env=env)
    hooks.session_start(env=env)
    assert len(calls) == 1
    assert svc.get_project("ACME").settings["tracker"]["base_url"] == "https://yt.example.test"


@pytest.mark.skip(reason="superseded by test_manifest_asks_for_tracker_settings_any_registry (Azure DevOps plan)")
def test_manifest_asks_for_tracker_settings():
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    fields = manifest["userConfig"]
    assert {"tracker", "tracker_access", "tracker_url", "tracker_email", "tracker_token", "project_key",
            "project_name", "browser_driver", "environments", "database_url"} <= set(fields)
    assert fields["tracker"]["options"] == ["youtrack", "jira"]
    assert fields["tracker_access"]["options"] == ["api", "mcp"]
    assert fields["browser_driver"]["options"] == ["mcp", "cli"]
    assert fields["tracker_token"]["sensitive"] and fields["database_url"]["sensitive"]
    assert all(f["title"] and f["description"] for f in fields.values())


def test_failed_install_is_reported_not_retried(qa_home, monkeypatch):
    started = []
    monkeypatch.setattr(plugin_config, "_spawn_setup", lambda log: started.append(log))
    failed = qa_home / "state" / "setup.failed"
    failed.parent.mkdir(parents=True)
    failed.write_text("Assay needs Python 3.11 or 3.12 and could not install one by itself.")
    msg = hooks.session_start(env={})
    assert not started
    assert "could not install one by itself" in msg and "/assay:setup" in msg


def test_setup_finish_writes_stamp_and_applies_options(qa_home, run_cli, monkeypatch):
    venv_py = config.paths.venv_dir() / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("")
    for k, v in opts_env(project_key="ACME", tracker_url="https://yt.example.test", tracker_token="t").items():
        monkeypatch.setenv(k, v)
    out = run_cli("setup", "finish")
    assert out["ok"] and not plugin_config.bootstrap_needed()
    assert out["plugin_config"]["missing"] == []
    assert not plugin_config.options_changed(plugin_config.read_options(__import__("os").environ))


def test_story_commands_point_to_mcp_when_access_is_mcp(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "set", "ACME", "tracker.type", "youtrack", "--base-version", 1)
    run_cli("project", "set", "ACME", "tracker.access", "mcp", "--base-version", 2)
    out = run_cli("story", "fetch", "ACME-12", "--project", "ACME", ok=False)
    assert out["error"]["code"] == "invalid" and "MCP" in out["error"]["message"]
    assert "story snapshot" in out["error"]["message"]


def test_story_snapshot_stores_issue_source(run_cli, tmp_path):
    run_cli("project", "create", "ACME", "--name", "Acme")
    f = tmp_path / "ACME-12.md"
    f.write_text("# ACME-12: Share a notebook\n\nOnly the owner can share.", encoding="utf-8")
    out = run_cli("story", "snapshot", "ACME-12", "--title", "ACME-12: Share a notebook",
                  "--url", "https://yt.example.test/issue/ACME-12", "--content-file", f, "--project", "ACME")
    src = run_cli("source", "show", out["source_id"])["source"]
    assert src["kind"] == "issue_snapshot" and "Only the owner can share." in src["content"]
    assert src["metadata"] == {"key": "ACME-12", "via": "mcp"}


def test_install_answers_survive_a_failed_first_install(qa_home, run_cli, monkeypatch):
    """The hook keeps the answers (token in the secrets store, the rest in a file only the user can read), so a later
    `setup finish` outside hooks (no CLAUDE_PLUGIN_OPTION_* there) still applies them and setup asks nothing again."""
    monkeypatch.setattr(plugin_config, "_spawn_setup", lambda log: None)
    env = opts_env(project_key="acme", project_name="Acme Notes", tracker_url="https://yt.example.test",
                   tracker_token="secret-token", environments="staging=https://staging.example.test")
    hooks.session_start(env=env)  # the venv is missing: the install starts in the background
    saved = qa_home / "state" / "install-options.json"
    assert saved.stat().st_mode & 0o777 == 0o600
    assert "secret-token" not in saved.read_text() and config.secret("youtrack") == "secret-token"
    venv_py = config.paths.venv_dir() / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("")
    for k in list(__import__("os").environ):
        if k.startswith(plugin_config.PREFIX):
            monkeypatch.delenv(k)
    out = run_cli("setup", "finish")
    assert out["plugin_config"]["missing"] == []
    project = run_cli("project", "show", "ACME")["project"]
    assert project["name"] == "Acme Notes" and project["settings"]["environments"] == {
        "staging": "https://staging.example.test"}


def test_a_connected_tracker_mcp_replaces_the_missing_token(qa_home, svc, monkeypatch):
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("youtrack", "https://acme.youtrack.cloud/mcp")])
    out = plugin_config.apply({"project_key": "ACME", "tracker": "youtrack", "tracker_access": "api",
                               "tracker_url": "https://acme.youtrack.cloud"}, lambda: svc)
    assert "tracker_access=mcp" in out["applied"] and "tracker_token" not in out["missing"]
    assert svc.get_project("ACME").settings["tracker"]["access"] == "mcp"
    config.set_secret("youtrack", "t")  # with a token, api stays api
    out = plugin_config.apply({"project_key": "ACME", "tracker": "youtrack", "tracker_access": "api",
                               "tracker_url": "https://acme.youtrack.cloud"}, lambda: svc)
    assert "tracker_access=mcp" not in out["applied"]
    assert svc.get_project("ACME").settings["tracker"]["access"] == "api"


def test_mcp_servers_are_found_in_claude_json_mcp_json_and_plugins(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude" / "plugins").mkdir(parents=True)
    (home / ".claude.json").write_text(json.dumps({
        "mcpServers": {"tracker": {"type": "http", "url": "https://acme.youtrack.cloud/mcp"}},
        "projects": {"/x": {"mcpServers": {"pw": {"command": "npx @playwright/mcp"}}}}}))
    (home / ".claude" / "plugins" / "installed_plugins.json").write_text(json.dumps(
        {"plugins": {"atlassian@claude-plugins": [{}]}}))
    work = tmp_path / "work"
    work.mkdir()
    (work / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"url": "https://x.test"}}}))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(plugin_config, "_mcp_servers", REAL_MCP_SERVERS)
    monkeypatch.chdir(work)
    names = {n for n, _ in plugin_config._mcp_servers()}
    assert names == {"tracker", "pw", "other", "atlassian@claude-plugins"}
    assert plugin_config.tracker_mcp_available("youtrack") and plugin_config.tracker_mcp_available("jira")
    (home / ".claude.json").write_text("{}")
    assert not plugin_config.tracker_mcp_available("youtrack")


def test_setup_check_offers_the_tracker_mcp_instead_of_a_token(run_cli, monkeypatch):
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("project", "set", "ACME", "tracker.type", "youtrack", "--base-version", 1)
    assert run_cli("setup", "check")["tracker"] == "missing_token"
    monkeypatch.setattr(plugin_config, "_mcp_servers", lambda: [("youtrack", "https://acme.youtrack.cloud/mcp")])
    out = run_cli("setup", "check")
    assert out["tracker"] == "mcp_available"
    assert any("tracker.access mcp" in h for h in out["hints"]) and not any("secret set" in h for h in out["hints"])


# --- reinstalling keeps existing data and asks before changing it -----------------------------------

OLD = dict(tracker="youtrack", tracker_url="https://yt.example.test", tracker_token="old-token", project_key="ACME",
           browser_driver="cli", environments="staging=https://s.example.test", database_url="")
NEW = dict(tracker="youtrack", tracker_url="https://yt2.example.test", tracker_token="new-token", project_key="BETA",
           browser_driver="mcp", environments="staging=https://s2.example.test,local=http://localhost:3000")


def _old_install(svc):
    opts = {k: v for k, v in OLD.items() if v}
    plugin_config.apply(opts, lambda: svc)
    return opts


def test_resolved_pending_changes_drop_the_stashed_token(qa_home, svc):
    opts = _old_install(svc)
    plugin_config.apply(NEW, lambda: svc)
    plugin_config.save_options(NEW)  # the different token is stashed
    assert config.secret("pending-youtrack-token") == "new-token"
    assert (qa_home / "state" / "pending-changes.json").exists()
    plugin_config.apply(opts, lambda: svc)  # the answers match the saved ones again: nothing pending
    assert not (qa_home / "state" / "pending-changes.json").exists()
    assert config.secret("pending-youtrack-token") is None


def test_check_reports_existing_install(qa_home, svc, run_cli):
    assert "existing_install" not in run_cli("setup", "check")
    _old_install(svc)
    out = run_cli("setup", "check")
    found = out["existing_install"]
    assert found["projects"] == [{"key": "ACME", "tests": 0, "runs": 0}]
    assert found["config_from"] == str(qa_home / "config.yml") and found["database"]


def test_apply_does_not_overwrite_differing_settings(qa_home, svc):
    _old_install(svc)
    out = plugin_config.apply(NEW, lambda: svc)
    s = svc.get_project("ACME").settings
    assert s["tracker"]["base_url"] == "https://yt.example.test" and s["environments"] == {
        "staging": "https://s.example.test"}
    cfg = config.load()
    assert cfg["browser_driver"] == "cli" and cfg["active_project"] == "ACME"
    assert config.secret("youtrack") == "old-token"
    assert set(out["pending"]) == {"browser_driver", "tracker_token", "active_project"}
    # BETA does not exist yet, so it was created with the new answers; ACME's settings were not touched.
    assert svc.get_project("BETA").settings["tracker"]["base_url"] == "https://yt2.example.test"


def test_apply_differing_project_settings_are_pending_not_applied(qa_home, svc):
    _old_install(svc)
    out = plugin_config.apply({**NEW, "project_key": "ACME", "tracker_email": "a@b.test"}, lambda: svc)
    s = svc.get_project("ACME").settings
    assert s["tracker"]["base_url"] == "https://yt.example.test" and s["tracker"]["email"] == "a@b.test"
    assert s["environments"] == {"staging": "https://s.example.test", "local": "http://localhost:3000"}
    assert {"tracker_url", "environments.staging"} <= set(out["pending"])
    saved = (qa_home / "state" / "pending-changes.json").read_text()
    assert "old-token" not in saved and "new-token" not in saved and "tracker_url" in saved
    assert "new-token" not in json.dumps(out)


def test_apply_applies_new_and_same(qa_home, svc):
    opts = _old_install(svc)
    out = plugin_config.apply({**opts, "browser_driver": "cli", "tracker_email": "a@b.test"}, lambda: svc)
    assert "pending" not in out and not (qa_home / "state" / "pending-changes.json").exists()
    assert svc.get_project("ACME").settings["tracker"]["email"] == "a@b.test"


def test_reuse_keep_drops_pending(qa_home, svc, run_cli, monkeypatch):
    _old_install(svc)
    plugin_config.apply(NEW, lambda: svc)
    plugin_config.save_options(NEW)  # a different token is stashed, not written over the saved one
    assert config.secret("youtrack") == "old-token"
    for k, v in opts_env(**NEW).items():
        monkeypatch.setenv(k, v)
    out = run_cli("setup", "reuse", "--keep")
    assert "tracker_token" in out["kept"]
    assert not (qa_home / "state" / "pending-changes.json").exists()
    assert config.secret("youtrack") == "old-token" and config.secret("pending-youtrack-token") is None
    assert config.load()["browser_driver"] == "cli"
    assert "pending_changes" not in run_cli("setup", "check")


def test_reuse_replace_applies_and_backs_up(qa_home, svc, run_cli, monkeypatch):
    _old_install(svc)
    plugin_config.apply(NEW, lambda: svc)
    plugin_config.save_options(NEW)
    out = run_cli("setup", "reuse", "--replace")  # no hook environment: the kept answers apply, token from the stash
    backup = Path(out["backup"])
    assert backup.parent == qa_home / "backups"
    assert "old-token" in (backup / "secrets.yml").read_text() and "cli" in (backup / "config.yml").read_text()
    assert json.loads((backup / "projects.json").read_text())["ACME"]["settings"]["tracker"]["base_url"] == (
        "https://yt.example.test")
    assert backup.stat().st_mode & 0o777 == 0o700 and (backup / "secrets.yml").stat().st_mode & 0o777 == 0o600
    cfg = config.load()
    assert cfg["browser_driver"] == "mcp" and cfg["active_project"] == "BETA"
    assert config.secret("youtrack") == "new-token" and config.secret("pending-youtrack-token") is None
    assert not (qa_home / "state" / "pending-changes.json").exists()
    assert "new-token" not in json.dumps(out)
    run_cli("setup", "reuse", "--keep", ok=False)  # nothing pending any more
    run_cli("setup", "reuse", ok=False)  # one of the two is required


def test_replace_keeps_an_environments_exploration_flag(qa_home, svc):
    svc.create_project("ACME", "Acme", {"environments": {"staging": {"url": "https://s.example.test",
                                                                      "exploration": "allowed"}}})
    plugin_config.apply({"project_key": "ACME", "tracker_access": "mcp",
                         "environments": "staging=https://s2.example.test"}, lambda: svc, replace=True)
    assert svc.get_project("ACME").settings["environments"]["staging"] == {
        "url": "https://s2.example.test", "exploration": "allowed"}


def test_session_start_message_when_pending(qa_home, svc, monkeypatch):
    monkeypatch.setattr(plugin_config, "bootstrap_needed", lambda: False)
    monkeypatch.setattr(hooks, "_default_backend", lambda: svc)
    _old_install(svc)
    msg = hooks.session_start(env={})
    assert "found your existing data" not in msg
    msg = hooks.session_start(env=opts_env(**NEW))
    assert ("Assay found your existing data (2 project(s): ACME, BETA). Some install answers differ from your saved "
            "settings; run /assay:setup to keep or replace them.") in msg
    assert "new-token" not in msg


def test_fresh_install_unchanged(qa_home, svc, monkeypatch):
    monkeypatch.setattr(plugin_config, "bootstrap_needed", lambda: False)
    monkeypatch.setattr(hooks, "_default_backend", lambda: svc)
    env = opts_env(**{k: v for k, v in OLD.items() if v})
    msg = hooks.session_start(env=env)
    assert msg.startswith(hooks.MOVED_NOTICE)  # the last Assay release names the move first
    msg = msg[len(hooks.MOVED_NOTICE):].lstrip("\n")
    assert msg.startswith("Assay: project ACME, browser driver cli, database ok") and "existing data" not in msg
    assert config.secret("youtrack") == "old-token" and config.load()["browser_driver"] == "cli"
    assert not (qa_home / "state" / "pending-changes.json").exists()
    assert svc.get_project("ACME").settings["environments"] == {"staging": "https://s.example.test"}


# --- a form saved with only some answers (Claude Code lost the rest; Assay kept its own copy) -----------------------

SAVED = {"tracker": "jira", "tracker_access": "mcp", "tracker_url": "https://acme.atlassian.net",
         "project_key": "ACME", "browser_driver": "cli", "environments": "https://dev1.acme.test"}


def test_a_partly_filled_form_is_laid_over_the_saved_answers():
    """Claude Code's form can come up empty while Assay still has the answers. Filling in one field then changes
    that field only: the others keep their saved values, and a field Claude Code filled with its default is not an
    answer."""
    form = {"tracker": "youtrack", "tracker_access": "api", "browser_driver": "mcp",  # the form's defaults, untouched
            "environments": "dev1=https://dev1.acme.test"}
    assert plugin_config.merged_options(form, SAVED) == {**SAVED, "environments": "dev1=https://dev1.acme.test"}


def test_a_full_form_replaces_the_saved_answers_as_before():
    full = {**SAVED, "tracker": "youtrack", "tracker_access": "api", "browser_driver": "mcp",
            "tracker_url": "https://yt.acme.test"}  # every saved field answered: back to the defaults on purpose
    assert plugin_config.merged_options(full, SAVED) == full
    assert plugin_config.merged_options(full, {}) == full  # nothing saved yet: the form is all there is
    assert plugin_config.merged_options({}, SAVED) == {}  # no form answers at all: callers fall back themselves


def test_session_start_keeps_saved_answers_when_the_form_gave_only_one(qa_home, monkeypatch):
    from assay import hooks
    plugin_config.save_options(SAVED)
    seen = {}
    monkeypatch.setattr(plugin_config, "bootstrap_needed", lambda: False)
    monkeypatch.setattr(plugin_config, "options_changed", lambda o: seen.setdefault("opts", o) and False)
    monkeypatch.setattr(hooks, "import_legacy_marker", lambda f: None)
    hooks.session_start({"CLAUDE_PLUGIN_OPTION_TRACKER": "youtrack", "CLAUDE_PLUGIN_OPTION_BROWSER_DRIVER": "mcp",
                         "CLAUDE_PLUGIN_OPTION_ENVIRONMENTS": "dev1=https://dev1.acme.test"})
    assert plugin_config.saved_options() == {**SAVED, "environments": "dev1=https://dev1.acme.test"}
    assert seen["opts"]["tracker"] == "jira"


# --- a "Test environments" answer Assay cannot read must not fail the install step on every session -----------------

BASE = {"tracker": "youtrack", "tracker_access": "mcp", "project_key": "ACME"}


def test_an_environment_given_as_a_bare_url_the_project_already_has_is_fine(qa_home, svc):
    svc.create_project("ACME", "Acme", {"environments": {"dev1": "https://dev1.acme.test/sales", "dev7": {
        "url": "https://dev7.acme.test/sales/", "exploration": "allowed"}}})
    out = plugin_config.apply({**BASE, "environments": "https://dev1.acme.test/sales/, https://dev7.acme.test/sales"},
                              lambda: svc)
    assert "problems" not in out and "pending" not in out
    assert svc.get_project("ACME").settings["environments"]["dev1"] == "https://dev1.acme.test/sales"


def test_an_unreadable_environment_is_left_out_named_and_the_rest_is_applied(qa_home, svc):
    svc.create_project("ACME", "Acme", {"environments": {"dev1": "https://dev1.acme.test"}})
    out = plugin_config.apply({**BASE, "tracker_url": "https://yt.acme.test",
                               "environments": "https://new.acme.test, qa1=https://qa1.acme.test, bad name=https://x.test, local=nohttp"},
                              lambda: svc)
    settings = svc.get_project("ACME").settings
    assert settings["environments"] == {"dev1": "https://dev1.acme.test", "qa1": "https://qa1.acme.test"}
    assert settings["tracker"]["base_url"] == "https://yt.acme.test"  # the other answers went in
    assert len(out["problems"]) == 3
    assert "name=https://new.acme.test" in out["problems"][0] and "assay env" not in out["problems"][0]
    assert "bad name" in out["problems"][1] and "local" in out["problems"][2]


def test_session_start_reports_an_unreadable_environment_once(qa_home, svc, monkeypatch):
    from assay import hooks
    svc.create_project("ACME", "Acme", {"environments": {"dev1": "https://dev1.acme.test"}})
    monkeypatch.setattr(plugin_config, "bootstrap_needed", lambda: False)
    monkeypatch.setattr(hooks, "_default_backend", lambda: svc)
    env = {"CLAUDE_PLUGIN_OPTION_TRACKER": "youtrack", "CLAUDE_PLUGIN_OPTION_TRACKER_ACCESS": "mcp",
           "CLAUDE_PLUGIN_OPTION_PROJECT_KEY": "ACME", "CLAUDE_PLUGIN_OPTION_ENVIRONMENTS": "https://new.acme.test"}
    first = hooks.session_start(env)
    assert "name=https://new.acme.test" in first and "could not apply" not in first
    assert "new.acme.test" not in hooks.session_start(env)  # said once; not again on every session
