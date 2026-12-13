"""Properties every registered key format, plus the conftest fake, must hold."""
import re
import types

import pytest

from assay import connectors, trackers
from assay.errors import Invalid

@pytest.mark.parametrize("name", trackers.names())
def test_url_quotes_unsafe_characters(name):
    base = "https://h.example/org"
    url = trackers.get(name).keys.url(base, "a/b#c!d?e")
    tail = url[len(base):]
    assert not re.search(r"[#!?]", tail)
    if not getattr(trackers.get(name).keys, "path_keys", False):  # GitLab's URL holds the project path
        assert "a/b" not in tail


@pytest.mark.parametrize("name", trackers.names())
def test_commit_needle_is_in_every_match(name):
    keys = trackers.get(name).keys
    key = "4521" if name == "azure" else "ACME-12"
    for host in (None, "github", "azure"):
        pat, needle = keys.commit_pattern(key, host, "o/r"), keys.commit_needle(key)
        for msg in (f"Fix AB#{key}", f"fix ab#{key} now", f"Fixes #{key}", f"closes {key}", f"{key.lower()}: x",
                    f"({key})", f"see {key}."):
            if pat.search(msg):
                assert needle.lower() in msg.lower(), (name, host, msg, needle)


def test_commit_needle_is_in_every_match_fake(fake_tracker_hash_keys_format):
    keys = fake_tracker_hash_keys_format
    key = "o/r#12"
    pat, needle = keys.commit_pattern(key, "github", "o/r"), keys.commit_needle(key)
    matched = [m for m in ("Fix #12", "12", "fixes 12.", "o/r#12", "#12 done", "x 123") if pat.search(m)]
    assert matched
    for msg in matched:
        assert needle.lower() in msg.lower(), (msg, needle)


def test_for_project_refuses_a_tracker_without_api():
    trackers.register(trackers.TrackerType(
        name="noapi", label="NoApi", default_token_alias="noapi", default_base_url=None, needs_email=False,
        mcp_hints=(), keys=trackers.DEFAULT_KEYS, make_connector=lambda s, t: None, api=False))
    try:
        p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "noapi", "base_url": "https://x"}})
        with pytest.raises(Invalid, match="NoApi has no API connector in Assay; set tracker.access to mcp"):
            connectors.for_project(p)
    finally:
        trackers.unregister("noapi")


def test_normalise_key_explains_the_shape():
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "azure", "base_url": "https://x"}})
    with pytest.raises(Invalid, match=r"\(expected #1234\)"):
        connectors.normalise_key(p, "BAD-1")
    assert connectors.normalise_key(p, " AB#7 ") == "7"


def test_unparsed_key_message_is_unchanged_outside_azure(qa_home, fake_tracker_hash_keys):
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "faketr"}})
    with pytest.raises(Invalid) as exc:
        connectors.normalise_key(p, "garbage")
    assert str(exc.value) == "'garbage' is not a Fake issue key"
    j = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "jira", "base_url": "https://x"}})
    assert connectors.normalise_key(j, "#12") == "#12"  # Jira passes unparsed text through, no error


def test_normalise_key_wraps_a_raising_format():
    class Boom:
        def parse(self, raw, ctx=None):
            raise ValueError("secret detail")

    trackers.register(trackers.TrackerType(
        name="boomtr", label="Boom", default_token_alias="b", default_base_url=None, needs_email=False,
        mcp_hints=(), keys=Boom(), make_connector=lambda s, t: None))
    try:
        p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "boomtr"}})
        with pytest.raises(Invalid, match=r"'x' is not a Boom key \(expected PROJ-123\)"):
            connectors.normalise_key(p, "x")
    finally:
        trackers.unregister("boomtr")


def test_parse_bug_link_treats_a_raising_format_as_unparsed():
    from assay.service.bugs import parse_bug_link

    class Boom:
        def parse(self, raw, ctx=None):
            raise ValueError("x")

        def from_url(self, url):
            raise ValueError("x")

    with pytest.raises(Invalid, match="not a tracker link or key"):
        parse_bug_link("https://h/x", Boom())


def test_gitlab_url_quotes_every_path_segment():
    url = trackers.get("gitlab").keys.url("https://h.example/org", "a b/c%d#e!f?g")
    assert url == "https://h.example/org/a%20b/c%25d/-/issues/e%21f%3Fg"


@pytest.mark.parametrize("name", trackers.names())
def test_every_format_names_an_example(name):
    assert isinstance(trackers.get(name).keys.example, str) and trackers.get(name).keys.example


def test_normalise_key_messages_for_jira_and_azure_unchanged(monkeypatch):
    from assay.trackers.keys import AzureKeys, JiraStyleKeys

    az = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "azure", "base_url": "https://x"}})
    with pytest.raises(Invalid) as exc:
        connectors.normalise_key(az, "BAD-1")
    assert str(exc.value) == "'BAD-1' is not a Azure Boards issue key (expected #1234)"

    def boom(self, raw, ctx=None):
        raise ValueError("secret detail")

    monkeypatch.setattr(AzureKeys, "parse", boom)
    monkeypatch.setattr(JiraStyleKeys, "parse", boom)
    with pytest.raises(Invalid) as exc:
        connectors.normalise_key(az, "x")
    assert str(exc.value) == "'x' is not a Azure Boards key (expected #1234)"
    j = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "jira", "base_url": "https://x"}})
    with pytest.raises(Invalid) as exc:
        connectors.normalise_key(j, "x")
    assert str(exc.value) == "'x' is not a Jira key (expected PROJ-123)"


def test_gitlab_unparsed_message_names_default_repo():
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "gitlab"}})
    with pytest.raises(Invalid) as exc:
        connectors.normalise_key(p, "#5")
    assert str(exc.value) == ("'#5' is not a GitLab issue key "
                              "(expected group/project#123, or #123 with tracker.default_repo set)")
    p.settings["tracker"]["default_repo"] = "Acme/Notes"
    assert connectors.normalise_key(p, "#5") == "acme/notes#5"


def test_key_context_carries_the_tracker_url():
    p = types.SimpleNamespace(key="ACME", settings={"tracker": {"type": "gitlab", "base_url": "https://gl.corp/gitlab",
                                                                "default_repo": "acme/notes"}})
    ctx = connectors.key_context(p, kind="pr", repo="acme/web")
    assert (ctx.kind, ctx.repo, ctx.default_repo, ctx.base_url) == ("pr", "acme/web", "acme/notes",
                                                                   "https://gl.corp/gitlab")
    assert connectors.key_context(types.SimpleNamespace(key="ACME", settings={})).base_url is None
    assert connectors.normalise_key(p, "https://gl.corp/gitlab/acme/notes/-/issues/5") == "acme/notes#5"


def test_cache_entry_keeps_base_url_and_reads_old_entries(qa_home):
    import json

    from assay.trackers import active

    (qa_home / "state").mkdir(parents=True, exist_ok=True)
    (qa_home / "state" / "tracker-types.json").write_text(json.dumps({"OLD": {"type": "gitlab",
                                                                              "default_repo": "acme/notes"}}))
    assert active.entry("OLD").get("base_url") is None
    active.remember("NEW", "gitlab", "acme/notes", "https://gl.corp/gitlab")
    assert active.entry("NEW") == {"type": "gitlab", "default_repo": "acme/notes", "base_url": "https://gl.corp/gitlab"}
    active.remember_settings("SET", {"tracker": {"type": "gitlab", "base_url": "https://gitlab.example"}})
    assert active.entry("SET")["base_url"] == "https://gitlab.example"
    assert active.entry("OLD").get("base_url") is None  # other entries untouched


def test_bug_link_reads_a_gitlab_issue_url():
    from assay.service.bugs import parse_bug_link
    from assay.trackers import context_for_settings, keys_for_settings

    settings = {"tracker": {"type": "gitlab", "base_url": "https://gitlab.com", "default_repo": "acme/notes"}}
    keys, ctx = keys_for_settings(settings), context_for_settings(settings)
    assert parse_bug_link("https://gitlab.com/Acme/Notes/-/issues/5", keys, ctx) == ("tracker", "acme/notes#5")
    assert parse_bug_link("#5", keys, ctx) == ("tracker", "acme/notes#5")
    with pytest.raises(Invalid, match="not a tracker link or key"):
        parse_bug_link("https://evil.test/acme/notes/-/issues/5", keys, ctx)
    # Jira still reads a browse URL by its path alone, as before
    assert parse_bug_link("https://x.atlassian.net/browse/ACME-12?focusedCommentId=1") == ("tracker", "ACME-12")


def test_bug_link_on_other_trackers_reads_the_path_alone():
    from assay.service.bugs import parse_bug_link
    from assay.trackers import context_for_settings, keys_for_settings

    settings = {"tracker": {"type": "jira", "base_url": "https://x"}}
    with pytest.raises(Invalid, match="not a tracker link or key"):
        parse_bug_link("https://x/r?next=/browse/ACME-12/", keys_for_settings(settings), context_for_settings(settings))


def test_gitlab_registration():
    t = trackers.get("gitlab")
    assert (t.label, t.default_token_alias, t.default_base_url, t.needs_email) == ("GitLab", "gitlab",
                                                                                   "https://gitlab.com", False)
    assert "gitlab" in t.mcp_hints and t.mcp_issue_key is None and t.keys.path_keys is True
