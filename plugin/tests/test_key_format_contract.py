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
    assert not re.search(r"[#!?]", tail) and "a/b" not in tail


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
