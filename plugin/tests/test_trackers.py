import types

import pytest

from assay import connectors, plugin_config, trackers
from assay.errors import Invalid
from assay.trackers.keys import JiraStyleKeys, KeyContext, ASSAY_KEY_RE, slug

JIRA = JiraStyleKeys("/browse/{key}")
YT = JiraStyleKeys("/issue/{key}")


def test_jira_find_in_text_order_and_ignores_assay_keys():
    ms = JIRA.find("rerun ACME-T5 from ACME-E7 for BAD-12 and RND-3")
    assert [(m.raw, m.key) for m in ms] == [("BAD-12", "BAD-12"), ("RND-3", "RND-3")]
    assert ms[0].start == len("rerun ACME-T5 from ACME-E7 for ")


def test_jira_ignores_hash_numbers_and_bare_numbers():
    assert JIRA.find("run step 3 and see #12 or 1234") == []


def test_jira_at_start_matches_old_hook_regex():
    assert JIRA.at_start("BAD-12 please") == "BAD-12"
    assert JIRA.at_start("please BAD-12") is None


def test_parse_and_from_url():
    assert JIRA.parse("BAD-12") == "BAD-12" and JIRA.parse("BAD-12 x") is None and JIRA.parse("ACME-T1") is None
    assert JIRA.from_url("https://x.atlassian.net/browse/BAD-12") == "BAD-12"
    assert YT.from_url("https://yt.example.com/issue/BAD-12/some-title") == "BAD-12"
    assert JIRA.from_url("https://github.com/o/r/pull/3") is None


def test_parse_is_permissive_about_underscores():
    assert JIRA.parse("A_B-12") == "A_B-12"


def test_url_matches_old_issue_url():
    assert JIRA.url("https://x.atlassian.net/", "BAD-12") == "https://x.atlassian.net/browse/BAD-12"
    assert YT.url("https://yt.example.com", "BAD-12") == "https://yt.example.com/issue/BAD-12"


def test_branch_pattern_matches_old_key_pattern():
    p = JIRA.branch_pattern("ACME-12")
    assert p.search("feature/acme_12-cart") and p.search("ACME 12") and not p.search("ACME-123") \
        and not p.search("XACME-12")


def test_cli_key_finds_first_key():
    assert JIRA.cli_key("assay story comment BAD-12 --body-file f") == "BAD-12"


def test_assay_key_re_and_slug():
    assert ASSAY_KEY_RE.findall("ACME-T1 ACME-W3 BAD-12") == ["ACME-T1", "ACME-W3"]
    assert slug("o/r#12") == "o-r-12" and slug("BAD-12") == "BAD-12"


def test_key_context_defaults():
    ctx = KeyContext()
    assert (ctx.kind, ctx.repo, ctx.default_repo) == ("text", None, None)


@pytest.mark.skip(reason="superseded by a registry-independent test (Azure DevOps plan)")
def test_registry_lists_builtin_trackers():
    assert trackers.names() == ("youtrack", "jira") and trackers.api_names() == ("youtrack", "jira")
    assert plugin_config.SUPPORTED_TRACKERS == trackers.names()
    assert trackers.get("jira").needs_email and not trackers.get("youtrack").needs_email
    assert trackers.get("jira").mcp_hints == ("atlassian", "jira")


def test_plugin_json_tracker_options_match_registry():
    import json
    import pathlib
    manifest = json.loads((pathlib.Path(plugin_config.PLUGIN_ROOT) / ".claude-plugin" / "plugin.json").read_text())
    assert tuple(manifest["userConfig"]["tracker"]["options"]) == trackers.names()


@pytest.mark.skip(reason="superseded by a registry-independent test (Azure DevOps plan)")
def test_unknown_tracker_message_unchanged():
    with pytest.raises(Invalid, match=r"tracker type 'linear' is not supported yet \(supported: youtrack, jira\)"):
        trackers.get("linear")


def test_summary_lookup_returns_issue_title(monkeypatch):
    class C:  # fake connector
        def fetch_issue(self, key):
            return types.SimpleNamespace(title="Cart total wrong")
    monkeypatch.setattr(connectors, "for_project", lambda p: C())
    assert connectors.summary_lookup(object())("BAD-1") == "Cart total wrong"


def test_issue_url_without_known_tracker_keeps_issue_path():
    for settings in ({"tracker": {"base_url": "https://x/"}}, {"tracker": {"type": "linear", "base_url": "https://x/"}}):
        p = types.SimpleNamespace(key="ACME", settings=settings)
        assert connectors.issue_url(p, "BAD-1") == "https://x/issue/BAD-1"
    j = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "jira", "base_url": "https://x"}})
    assert connectors.issue_url(j, "BAD-1") == "https://x/browse/BAD-1"


def test_normalise_key_uses_project_format():
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "jira", "base_url": "https://x"}})
    assert connectors.normalise_key(p, " BAD-12 ") == "BAD-12"
    assert connectors.normalise_key(p, "#12") == "#12"  # Jira-style formats pass what they cannot parse through


def test_normalise_key_passes_jira_forms_through():
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "youtrack", "base_url": "https://x"}})
    assert connectors.normalise_key(p, " bad-1 ") == "bad-1"
    assert connectors.normalise_key(p, "2-123") == "2-123"


def test_normalise_key_strict_format_raises(qa_home, fake_tracker_hash_keys):
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "faketr"}})
    assert connectors.normalise_key(p, "#12") == "o/r#12"
    with pytest.raises(Invalid, match="is not a Fake issue key"):
        connectors.normalise_key(p, "garbage")


def test_active_format_falls_back_without_project_or_cache(qa_home):
    from assay.trackers import active, DEFAULT_KEYS
    assert active.active_format() is DEFAULT_KEYS


def test_active_format_survives_corrupt_cache(qa_home, monkeypatch):
    from assay import config
    from assay.trackers import active, DEFAULT_KEYS
    config.set_value("active_project", "ACME")
    (qa_home / "state").mkdir(parents=True, exist_ok=True)
    (qa_home / "state" / "tracker-types.json").write_text("{not json")
    assert active.active_format() is DEFAULT_KEYS


def test_remember_then_active_tracker(qa_home):
    from assay import config
    from assay.trackers import active
    config.set_value("active_project", "ACME")
    active.remember("ACME", "youtrack")
    assert active.active_tracker().name == "youtrack"
    assert active.active_format() is trackers.get("youtrack").keys


def test_hooks_survive_a_broken_registry(qa_home, monkeypatch):
    from assay import hooks
    from assay.trackers import active

    def boom(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(active, "active_format", boom)
    monkeypatch.setattr(active, "active_tracker", boom)
    assert hooks.issue_key({"tool_name": "mcp__x__y", "tool_input": {"issue": "see BAD-12"}}) == "BAD-12"
    assert "BAD-12" in hooks.user_prompt_submit({"prompt": "BAD-12"})


def test_hooks_survive_a_raising_key_format(qa_home, monkeypatch):
    from assay import config, hooks
    from assay.trackers import active

    class Broken:
        def find(self, *a, **k):
            raise RuntimeError("broken")

        at_start = find

    fake = trackers.TrackerType(
        name="brokentr", label="Broken", default_token_alias="b", default_base_url=None, needs_email=False,
        mcp_hints=(), keys=Broken(), make_connector=lambda s, t: None)
    trackers.register(fake)
    try:
        config.set_value("active_project", "ACME")
        active.remember("ACME", "brokentr")
        assert hooks.issue_key({"tool_name": "mcp__x__y", "tool_input": {"issue": "BAD-12"}}) == "BAD-12"
        assert "BAD-12" in hooks.user_prompt_submit({"prompt": "BAD-12"})
    finally:
        trackers.unregister("brokentr")


def test_remember_with_unwritable_home_does_not_raise(tmp_path, monkeypatch):
    from assay.trackers import active
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("ASSAY_HOME", str(blocker))  # state/ cannot be created under a file
    active.remember("ACME", "jira")


def test_hook_uses_registered_mcp_extractor(qa_home):
    from assay import config, hooks
    from assay.trackers import active
    fake = trackers.TrackerType(
        name="faketr", label="Fake", default_token_alias="faketr", default_base_url=None, needs_email=False,
        mcp_hints=(), keys=JiraStyleKeys("/x/{key}"), make_connector=lambda s, t: None,
        mcp_issue_key=lambda ti: str(ti.get("id")) if ti.get("id") else None)
    trackers.register(fake)
    try:
        config.set_value("active_project", "ACME")
        active.remember("ACME", "faketr")
        assert hooks.issue_key({"tool_name": "mcp__x__update_work_item", "tool_input": {"id": 4521}}) == "4521"
    finally:
        trackers.unregister("faketr")
    assert "faketr" not in trackers.names()


def test_route_orders_assay_and_tracker_keys_by_position(qa_home):
    from assay import route
    r = route.route("rerun ACME-T5 from ACME-E7 for BAD-12")
    assert r["keys"] == ["ACME-T5", "ACME-E7", "BAD-12"] and r["key"] == "ACME-T5"


def test_route_keeps_repeated_keys(qa_home):
    from assay import route
    assert route.route("rerun ACME-T5 and ACME-T5")["keys"] == ["ACME-T5", "ACME-T5"]
    assert route.route("analyse BAD-12 then BAD-12")["keys"] == ["BAD-12", "BAD-12"]


def test_route_uses_tracker_format_when_registered(qa_home, fake_tracker_hash_keys):
    from assay import route
    assert route.route("analyse #12")["keys"] == ["o/r#12"]


def test_route_survives_a_broken_format(qa_home, monkeypatch):
    from assay import route
    from assay.trackers import active

    def boom(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(active, "active_format", boom)
    assert route.route("analyse BAD-12 and ACME-T5")["keys"] == ["BAD-12", "ACME-T5"]


@pytest.fixture
def jira_acme(svc):
    return svc.create_project("ACME", "Acme Notes", {"tracker": {"type": "jira", "base_url": "https://j.example.test",
                                                                  "token_alias": "jira"}})


def test_story_keys_from_text_file(run_cli, svc, jira_acme, tmp_path):
    f = tmp_path / "pr.txt"
    f.write_text("Fix cart (BAD-12)\nbranch bad-13-x\nSee ACME-T1, BAD-12")
    assert run_cli("story", "keys", "--text-file", str(f), "--project", "ACME")["keys"] == ["BAD-12"]


def test_story_keys_in_text_order_unique(run_cli, svc, jira_acme, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("BAD-2 then BAD-1 then BAD-2")
    assert run_cli("story", "keys", "--text-file", str(f), "--repo", "o/r", "--project", "ACME")["keys"] == [
        "BAD-2", "BAD-1"]


def test_story_keys_gives_the_display_form_jira(run_cli, svc, jira_acme, tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("BAD-2 then BAD-1")
    out = run_cli("story", "keys", "--text-file", str(f), "--project", "ACME")
    assert out["display"] == ["BAD-2", "BAD-1"]
    assert out["urls"] == ["https://j.example.test/browse/BAD-2", "https://j.example.test/browse/BAD-1"]


def test_story_keys_gives_the_display_form_azure(run_cli, svc, tmp_path):
    svc.create_project("AZT", "Azure", {"tracker": {"type": "azure", "base_url": "https://dev.azure.com/o",
                                                    "token_alias": "azure", "project": "P"}})
    f = tmp_path / "pr.txt"
    f.write_text("Rename notebooks AB#1\nbranch rename-notebook")
    out = run_cli("story", "keys", "--text-file", str(f), "--repo", "P/r", "--project", "AZT")
    assert out["keys"] == ["1"]
    assert out["display"] == ["#1"]
    assert out["urls"] == ["https://dev.azure.com/o/_workitems/edit/1"]


def test_story_commands_normalise_the_key(run_cli, svc, jira_acme):
    run_cli("story", "snapshot", " BAD-1 ", "--title", "t", "--url", "u", "--content-file", __file__,
            "--project", "ACME")
    assert svc.find_sources("ACME", "u")[0].metadata["key"] == "BAD-1"
    run_cli("story", "snapshot", "bad-2", "--title", "t", "--url", "u2", "--content-file", __file__,
            "--project", "ACME")  # unparsed Jira-style input passes through unchanged
    assert svc.find_sources("ACME", "u2")[0].metadata["key"] == "bad-2"


def test_keys_for_settings_defaults_to_jira_style(fake_tracker_hash_keys):
    from assay import trackers
    assert trackers.keys_for_settings(None) is trackers.DEFAULT_KEYS
    assert trackers.keys_for_settings({"tracker": {"type": "nope"}}) is trackers.DEFAULT_KEYS
    assert trackers.keys_for_settings({"tracker": {"type": "faketr"}}) is fake_tracker_hash_keys


def test_parse_bug_link_unchanged_for_jira():
    from assay.service.bugs import parse_bug_link
    assert parse_bug_link("BAD-12") == ("tracker", "BAD-12")
    assert parse_bug_link("ACME-B3") == ("assay", "ACME-B3")
    assert parse_bug_link("https://yt.example.com/issue/BAD-12/title") == ("tracker", "BAD-12")


def test_parse_bug_link_with_other_format(fake_tracker_hash_keys_format):
    from assay.errors import Invalid
    from assay.service.bugs import parse_bug_link
    assert parse_bug_link("o/r#12", fake_tracker_hash_keys_format) == ("tracker", "o/r#12")
    assert parse_bug_link("ACME-B3", fake_tracker_hash_keys_format) == ("assay", "ACME-B3")
    with pytest.raises(Invalid):
        parse_bug_link("BAD-12", fake_tracker_hash_keys_format)


def test_snapshot_title_parse_by_format(fake_tracker_hash_keys_format):
    from assay import trackers
    from assay.service.bugs import parse_snapshot_title
    jira = trackers.DEFAULT_KEYS
    assert parse_snapshot_title("SHOP-7: Coupon gives no discount", jira) == ("SHOP-7", "Coupon gives no discount")
    assert parse_snapshot_title("  SHOP-7 :  Coupon  ", jira) == ("SHOP-7", "Coupon")
    assert parse_snapshot_title("SHOP-7:", jira) is None
    assert parse_snapshot_title("no key: here", jira) is None
    assert parse_snapshot_title(None, jira) is None
    assert parse_snapshot_title("o/r#12: Broken cart", fake_tracker_hash_keys_format) == ("o/r#12", "Broken cart")
    assert parse_snapshot_title("SHOP-7: Broken cart", fake_tracker_hash_keys_format) is None


def test_item_line_reads_the_projects_format(svc, fake_tracker_hash_keys):
    svc.create_project("ACME", "Acme", {"tracker": {"type": "faketr"}})
    story = svc.open_session("ACME", "o/r#12", "A", "analysis")
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check",
                      body_md="## Assay PR check: Ready\n\n**Item:** o/r#12, Share (feature)\n", data={"verdict": "Ready"})
    assert [str(r["to_id"]) for r in svc.refs_from("session", pr.id) if r["rel"] == "relates_to"] == [str(story.id)]


@pytest.mark.parametrize("token,story_key", [
    ("ACME-12-foo", "ACME-12"), ("ACME-12)", "ACME-12"), ("ACME-12—title", "ACME-12"), ("ACME-12,", "ACME-12"),
    ("MY_PROJ-12)", "MY_PROJ-12"), ("MY_PROJ-12.", "MY_PROJ-12"), ("A-1)", "A-1"), ("ACME-123abc", "ACME-123"),
    ("ABCDEFGHIJKLMNOPQ-5", "ABCDEFGHIJKLMNOPQ-5")])
def test_item_line_prefix_matches_like_before(svc, token, story_key):
    import re
    old = re.compile(r"\*\*Item:\*\*\s*([A-Z][A-Z0-9_]*-\d+)")  # the Item line pattern before key formats
    assert old.search(f"**Item:** {token} Share").group(1) == story_key
    svc.create_project("ACME", "Acme", {})
    story = svc.open_session("ACME", story_key, "A", "analysis")
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check",
                      body_md=f"## Assay PR check: Ready\n\n**Item:** {token} Share\n", data={"verdict": "Ready"})
    assert [str(r["to_id"]) for r in svc.refs_from("session", pr.id) if r["rel"] == "relates_to"] == [str(story.id)]


def test_item_line_no_linked_item_relates_nothing(svc):
    svc.create_project("ACME", "Acme", {})
    svc.open_session("ACME", "ACME-12", "A", "analysis")
    pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
    svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check",
                      body_md="## Assay PR check: Ready\n\n**Item:** no linked item: judged against the PR description\n",
                      data={"verdict": "Ready"})
    assert not svc.refs_from("session", pr.id)


def test_branch_search_uses_the_formats_branch_pattern(tmp_path, fake_tracker_hash_keys_format):
    import os
    import subprocess

    from assay import branches

    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}

    def git(*args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)

    origin, work = tmp_path / "origin.git", tmp_path / "work"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("clone", "-q", str(origin), str(work))
    (work / "a.txt").write_text("a")
    git("add", ".", cwd=work)
    git("commit", "-qm", "init", cwd=work)
    for b in ("main", "12-cart", "112-x"):
        git("push", "-q", "origin", f"HEAD:refs/heads/{b}", cwd=work)
    found = branches.search_repos("o/r#12", {"web": {"path": str(work)}}, use_gh=False,
                                  keys=fake_tracker_hash_keys_format)
    assert [c["branch"] for c in found] == ["12-cart"]


def test_session_hint_quotes_a_hash_key_for_the_shell(svc, project):
    from assay.errors import NotFound
    with pytest.raises(NotFound) as e:
        svc.get_session("o/r#12")
    assert "assay session init 'o/r#12' --flow A" in str(e.value)


def test_closed_story_session_hint_quotes_a_hash_key(run_cli, svc, project):
    from assay import config
    config.set_value("active_project", "ACME")
    run_cli("session", "init", "o/r#12", "--flow", "A", "--mode", "analysis")
    run_cli("session", "close", "o/r#12")
    out = run_cli("dispatch", "start", "explorer", "o/r#12", ok=False)
    assert "reopen it with: assay session init 'o/r#12' --flow" in out["error"]["message"]


def test_url_quotes_a_key_in_the_path():
    assert JIRA.url("https://x.atlassian.net", "A/B#1") == "https://x.atlassian.net/browse/A%2FB%231"


# --- final review fixes ------------------------------------------------------------------------------------

def test_project_create_set_and_use_refresh_the_tracker_cache(run_cli):
    from assay.trackers import active
    run_cli("project", "create", "ACME", "--name", "Acme")
    assert active.entry("ACME") == {"type": None, "default_repo": None}
    run_cli("project", "set", "ACME", "tracker.type", "youtrack", "--base-version", 1)
    assert active.tracker_type("ACME") == "youtrack"
    run_cli("project", "set", "ACME", "tracker.default_repo", "o/r", "--base-version", 2)
    assert active.default_repo("ACME") == "o/r"
    active._cache_file().unlink()
    run_cli("project", "use", "ACME")
    assert active.entry("ACME") == {"type": "youtrack", "default_repo": "o/r"}


def test_session_start_status_line_refreshes_the_tracker_cache(svc, monkeypatch):
    from assay import config, hooks
    from assay.trackers import active
    svc.create_project("ACME", "Acme", {"tracker": {"type": "jira", "default_repo": "o/r"}})
    config.set_value("active_project", "ACME")
    monkeypatch.setattr(hooks, "_default_backend", lambda: svc)
    assert hooks._status_line().startswith("Assay: project ACME")
    assert active.entry("ACME") == {"type": "jira", "default_repo": "o/r"}


def test_plugin_config_apply_refreshes_the_tracker_cache(qa_home, svc):
    from assay.trackers import active
    plugin_config.apply({"tracker": "youtrack", "tracker_url": "https://yt.example.test", "project_key": "ACME"},
                        lambda: svc)
    assert active.tracker_type("ACME") == "youtrack"


def test_tracker_cache_reads_old_plain_values(qa_home):
    import json
    from assay import config
    from assay.trackers import active
    (qa_home / "state").mkdir(parents=True, exist_ok=True)
    (qa_home / "state" / "tracker-types.json").write_text(json.dumps({"ACME": "youtrack", "BAD": 7}))
    config.set_value("active_project", "ACME")
    assert active.tracker_type() == "youtrack" and active.default_repo() is None
    assert active.entry("ACME") == {"type": "youtrack", "default_repo": None}
    assert active.tracker_type("BAD") is None and active.default_repo("BAD") is None
    active.remember("ACME", "jira", "o/r")
    assert active.entry("ACME") == {"type": "jira", "default_repo": "o/r"}


class _CtxKeys(JiraStyleKeys):
    """Jira keys that record the context they were read with."""

    def __init__(self):
        super().__init__("/browse/{key}")
        self.seen = []

    def parse(self, raw, ctx=KeyContext()):
        self.seen.append(ctx)
        return super().parse(raw, ctx)

    def cli_key(self, command, ctx=KeyContext()):
        self.seen.append(ctx)
        return super().cli_key(command, ctx)


@pytest.fixture
def ctx_tracker(qa_home):
    keys = _CtxKeys()
    trackers.register(trackers.TrackerType(
        name="ctxtr", label="Ctx", default_token_alias="ctxtr", default_base_url=None, needs_email=False,
        mcp_hints=(), keys=keys, make_connector=lambda s, t: None, api=False))
    try:
        yield keys
    finally:
        trackers.unregister("ctxtr")


def test_key_context_comes_from_the_project(ctx_tracker):
    project = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "ctxtr", "default_repo": "o/r"}})
    assert connectors.key_context(project) == KeyContext(kind="text", repo=None, default_repo="o/r")
    assert connectors.key_context(project, kind="pr", repo="a/b") == KeyContext("pr", "a/b", "o/r")
    assert connectors.normalise_key(project, " BAD-1 ") == "BAD-1"
    assert ctx_tracker.seen[-1] == KeyContext(default_repo="o/r")


def test_cli_key_reads_the_default_repo_from_the_cache(ctx_tracker):
    from assay import config, hooks
    from assay.trackers import active
    config.set_value("active_project", "ACME")
    active.remember("ACME", "ctxtr", "o/r")

    class NoDatabase:
        def get_project(self, key):
            raise AssertionError("the cache answers")

    assert hooks._cli_key("tool comment BAD-3", NoDatabase()) == "BAD-3"
    assert ctx_tracker.seen[-1].default_repo == "o/r"


def test_story_keys_uses_the_projects_default_repo(run_cli, svc, ctx_tracker, tmp_path):
    seen = []
    ctx_tracker.find = lambda text, ctx=KeyContext(): seen.append(ctx) or []
    svc.create_project("ACME", "Acme", {"tracker": {"type": "ctxtr", "default_repo": "o/r"}})
    f = tmp_path / "t.txt"
    f.write_text("x")
    run_cli("story", "keys", "--text-file", str(f), "--repo", "a/b", "--project", "ACME")
    assert seen == [KeyContext("pr", "a/b", "o/r")]


def test_shim_key_pattern_matches_the_strict_key_pattern():
    from assay import hooks
    from assay.trackers import keys
    assert hooks._SHIM_KEY.pattern == keys._STRICT_KEY_RE.pattern


def test_a_raising_key_format_never_fails_a_pr_check(svc):
    class Broken(JiraStyleKeys):
        def find(self, *a, **k):
            raise RuntimeError("broken")

        parse = prefix = find

    trackers.register(trackers.TrackerType(
        name="brokentr", label="Broken", default_token_alias="b", default_base_url=None, needs_email=False,
        mcp_hints=(), keys=Broken("/x/{key}"), make_connector=lambda s, t: None))
    try:
        svc.create_project("ACME", "Acme", {"tracker": {"type": "brokentr"}})
        svc.open_session("ACME", "ACME-12", "A", "analysis")
        pr = svc.open_session("ACME", "acme/web#7", "pr", "pr", subject_kind="pr")
        svc.save_artifact("ACME", session=pr.key, kind="pr_check", title="PR check",
                          body_md="## Assay PR check: Ready\n\n**Item:** ACME-12 Share\n", data={"verdict": "Ready"})
        assert not svc.refs_from("session", pr.id)
    finally:
        trackers.unregister("brokentr")


def test_setup_check_defaults_a_jira_token_alias_to_jira(run_cli):
    from assay import secrets
    run_cli("project", "create", "ACME", "--name", "Acme")
    run_cli("project", "use", "ACME")
    run_cli("project", "set", "ACME", "tracker.type", "jira", "--base-version", 1)
    out = run_cli("setup", "check")
    assert out["tracker"] == "missing_token"
    assert any("assay secret set jira" in h for h in out["hints"])
    secrets.provider().set("jira", "t0ken")
    assert run_cli("setup", "check")["tracker"] == "ok"
