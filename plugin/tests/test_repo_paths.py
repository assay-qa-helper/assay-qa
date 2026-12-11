import copy

from assay import repo_paths


def _settings():
    return {"code": {"repos": {"app": {"path": "/laptop/app", "remote": "o/app"},
                               "other": {"path": "/laptop/other", "remote": "o/other"}}}}


def test_override_replaces_path_by_remote():
    repos = repo_paths.effective_repos(_settings(), {"repo_paths": {"o/app": "/runner/app"}})
    assert repos["app"] == {"path": "/runner/app", "remote": "o/app"}
    assert repos["other"]["path"] == "/laptop/other"


def test_unmatched_override_is_added_as_local_repo():
    repos = repo_paths.effective_repos(_settings(), {"repo_paths": {"o/new": "/runner/new"}})
    assert repos["new"] == {"path": "/runner/new", "remote": "o/new", "local": True}
    assert repos["app"]["path"] == "/laptop/app"


def test_override_matches_remote_case_insensitively():
    repos = repo_paths.effective_repos(_settings(), {"repo_paths": {"O/App": "/runner/app"}})
    assert repos["app"] == {"path": "/runner/app", "remote": "o/app"}
    assert len(repos) == 2


def test_local_entry_never_overwrites_a_shared_repo_of_the_same_name():
    repos = repo_paths.effective_repos(_settings(), {"repo_paths": {"fork/app": "/runner/fork-app"}})
    assert repos["app"] == {"path": "/laptop/app", "remote": "o/app"}
    added = [k for k, r in repos.items() if r.get("remote") == "fork/app"]
    assert added and added[0] != "app"
    assert repos[added[0]] == {"path": "/runner/fork-app", "remote": "fork/app", "local": True}


def test_no_override_returns_stored_repos():
    assert repo_paths.effective_repos(_settings(), {}) == _settings()["code"]["repos"]
    assert repo_paths.effective_repos({}, {}) == {}


def test_effective_repos_does_not_mutate_settings():
    settings, cfg = _settings(), {"repo_paths": {"o/app": "/runner/app", "o/new": "/x"}}
    before_s, before_c = copy.deepcopy(settings), copy.deepcopy(cfg)
    repo_paths.effective_repos(settings, cfg)
    assert settings == before_s and cfg == before_c


def test_project_show_merges_override(run_cli, svc, project):
    settings = {"code": {"repos": {"app": {"path": "/laptop/app", "remote": "o/app"}}}}
    svc.update_project_settings(project.key, project.settings_version, settings)
    run_cli("config", "set", "repo_paths.o/app", "/runner/app")
    shown = run_cli("project", "show", project.key)["project"]
    assert shown["settings"]["code"]["repos"]["app"]["path"] == "/runner/app"
    assert svc.get_project(project.key).settings["code"]["repos"]["app"]["path"] == "/laptop/app"
