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
