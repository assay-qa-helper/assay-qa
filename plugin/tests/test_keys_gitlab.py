import re

from assay.trackers.keys import GitLabKeys, KeyContext

K = GitLabKeys()
CTX = KeyContext(default_repo="acme/notes", base_url="https://gitlab.com")


def test_parse_forms_give_one_key():
    for raw in ("Acme/Notes#5", "acme/notes#5", "#5", "5",
                "https://gitlab.com/Acme/Notes/-/issues/5", "https://gitlab.com/acme/notes/-/work_items/5/"):
        assert K.parse(raw, CTX) == "acme/notes#5"
    assert K.parse("acme/sub/notes#05", CTX) == "acme/sub/notes#5"
    assert K.parse("#5", KeyContext()) is None
    assert K.parse("acme/notes!5", CTX) is None
    assert K.parse("https://gitlab.com/acme/notes/-/merge_requests/5", CTX) is None


def test_parse_refuses_what_is_not_a_key():
    for raw in ("notes#5", "acme/notes#", "acme/notes#5x", "PROJ-12", "-acme/notes#5", "acme//notes#5", ""):
        assert K.parse(raw, CTX) is None, raw
    assert K.parse("#5", KeyContext(kind="pr", repo="acme/web", default_repo="acme/notes")) == "acme/web#5"


def test_pr_text_expands_with_the_pr_repo():
    ctx = KeyContext(kind="pr", repo="acme/web", default_repo="acme/notes", repo_host="gitlab")
    assert [m.key for m in K.find("Closes #12 and acme/notes#3", ctx)] == ["acme/web#12", "acme/notes#3"]


def test_short_number_in_a_pr_is_expanded_only_on_gitlab():
    """#12 in a GitHub pull request is GitHub's own item, never a GitLab issue; an unknown host expands nothing."""
    for host in ("github", "azure", None):
        ctx = KeyContext(kind="pr", repo="acme/web", default_repo="acme/notes", repo_host=host)
        assert [m.key for m in K.find("Fixes #12", ctx)] == [], host
        assert [m.key for m in K.find("Fixes #12, see acme/notes#3", ctx)] == ["acme/notes#3"], host
    gitlab = KeyContext(kind="pr", repo="acme/web", repo_host="gitlab")
    assert [m.key for m in K.find("Fixes #12", gitlab)] == ["acme/web#12"]


def test_gitlab_find_false_positives():
    p = KeyContext(kind="prompt", default_repo="acme/notes", base_url="https://gitlab.com")
    long = "Open the form, see the #12 heading and !12, then PROJ-T12 and a&#39;b, https://x.test/a/b#3 twice."
    assert K.find(long, p) == []
    assert [m.key for m in K.find("story #12", p)] == ["acme/notes#12"]
    assert [m.key for m in K.find("check acme/notes#12 please, it is long enough to be prose", p)] == ["acme/notes#12"]
    assert K.find("story #12", KeyContext(kind="prompt")) == []          # no default repo: no key


def test_find_short_prompts_text_and_urls():
    p = KeyContext(kind="prompt", default_repo="acme/notes", base_url="https://gitlab.com")
    for prompt in ("#12", " 12 ", "analyse 12", "Groom #12", "review #12"):
        assert [m.key for m in K.find(prompt, p)] == ["acme/notes#12"], prompt
    assert K.find("#12", KeyContext(kind="text", default_repo="acme/notes")) == []
    assert K.find("PR #12", KeyContext(kind="pr")) == []                  # no PR repo: dropped
    url = "see https://gitlab.com/Acme/Notes/-/issues/7#note_1, and -acme/notes#3 or acme/notes#3x"
    assert [m.key for m in K.find(url, p)] == ["acme/notes#7"]


def test_at_start_and_display():
    assert K.at_start("  Acme/Notes#5 fix it") == "acme/notes#5"
    assert K.at_start("#5 fix it") is None and K.at_start("fix acme/notes#5") is None
    assert K.display("acme/notes#5") == "acme/notes#5"


def test_from_url_needs_the_tracker_host_and_handles_a_relative_root():
    assert K.from_url("https://evil.test/acme/notes/-/issues/5", CTX) is None
    sub = KeyContext(base_url="https://gl.corp/gitlab")
    assert K.from_url("https://gl.corp/gitlab/acme/notes/-/issues/5", sub) == "acme/notes#5"
    assert K.from_url("https://gitlab.com/acme/notes/issues/5", CTX) is None     # the pre-/-/ form is not read


def test_from_url_edges():
    assert K.from_url("https://GitLab.com/acme/notes/-/issues/5?x=1#note_2") == "acme/notes#5"   # no ctx: gitlab.com
    assert K.from_url("http://gitlab.com/acme/notes/-/issues/5") == "acme/notes#5"
    assert K.from_url("https://gitlab.com.evil.test/acme/notes/-/issues/5") is None
    assert K.from_url("https://gl.corp/gitlabx/acme/notes/-/issues/5", KeyContext(base_url="https://gl.corp/gitlab")) is None
    assert K.from_url("https://gitlab.com/notes/-/issues/5") is None                 # one segment: not a project
    assert K.from_url("https://gitlab.com/acme/notes/-/issues/5/edit") is None
    assert K.from_url("/acme/notes/-/issues/5") is None                               # a path alone has no host


def test_foreign_url_is_narrow():
    assert K.foreign_url("https://gitlab.com/acme/notes/-/merge_requests/7", CTX)
    assert K.foreign_url("https://gitlab.com/groups/acme/-/epics/2", CTX) and K.foreign_url("https://gitlab.com/acme/notes", CTX)
    assert not K.foreign_url("https://gitlab.com/acme/notes/issues/5", CTX)
    assert not K.foreign_url("https://evil.test/acme/notes/-/merge_requests/7", CTX)
    assert not K.foreign_url("https://gitlab.com/acme/notes/-/issues/5", CTX)
    assert not K.foreign_url("https://gitlab.com/acme/notes/-/pipelines/5", CTX)
    assert not K.foreign_url("https://gitlab.com/acme/notes/Issues/5", CTX)         # segments compared lower-cased
    assert not K.foreign_url("https://gitlab.com/acme/notes/WORK_ITEMS/5", CTX)


def test_group_work_items_are_not_project_issues():
    for url in ("https://gitlab.com/groups/acme/-/work_items/5", "https://gitlab.com/groups/acme/sub/-/work_items/5/"):
        assert K.from_url(url, CTX) is None and K.parse(url, CTX) is None
        assert K.foreign_url(url, CTX)
    assert K.from_url("https://gitlab.com/Groups/acme/-/issues/5", CTX) is None
    assert K.find("see https://gitlab.com/groups/acme/-/work_items/5", CTX) == []


def test_url_and_gitlab_quoting():
    assert K.url("https://gitlab.com/", "acme/sub/notes#5") == "https://gitlab.com/acme/sub/notes/-/issues/5"
    assert not re.search(r"[#!?]", K.url("https://gitlab.com", "a/b#c!d?e")[len("https://gitlab.com"):])
    assert K.url(None, "acme/notes#5") == "https://gitlab.com/acme/notes/-/issues/5"


def test_in_repo():
    assert K.in_repo("acme/notes#5", "Acme/Notes") and K.in_repo("acme/sub/notes#5", "acme%2Fsub%2Fnotes")
    assert not K.in_repo("acme/notes#5", "acme/web")


def test_branch_and_commit_patterns():
    assert K.branch_pattern("acme/notes#12").search("12-fix-login")
    assert not K.branch_pattern("acme/notes#12").search("112-x") and not K.branch_pattern("acme/notes#12").search("feature/12")
    assert K.commit_pattern("acme/notes#12", "github", "o/r").search("Fix Acme/Notes#12")
    assert not K.commit_pattern("acme/notes#12", "gitlab", "acme/web").search("Fixes #12")
    assert K.commit_pattern("acme/notes#12", "gitlab", "Acme/Notes").search("Fixes #12")
    assert not K.commit_pattern("acme/notes#12", "gitlab", "acme/notes").search("Fixes #123")
    assert K.commit_needle("acme/notes#12") == "#12"


def test_cli_key():
    assert K.cli_key("glab issue note 12 -R Acme/Notes -m hi", KeyContext()) == "acme/notes#12"
    assert K.cli_key("glab issue close 12", CTX) == "acme/notes#12"
    assert K.cli_key("glab issue close 12", KeyContext()) is None and K.cli_key("glab mr note 12 -m x", CTX) is None
    assert K.cli_key("glab issue update 12 --repo=acme/web --label x", CTX) == "acme/web#12"
    assert K.cli_key("glab issue view 12 --repo acme/web", CTX) == "acme/web#12"


def test_cli_key_reads_alias_verbs():
    assert K.cli_key("glab issue comment 12 -R Acme/Notes -m hi", KeyContext()) == "acme/notes#12"
    assert K.cli_key("glab issue del 12", CTX) == "acme/notes#12"
    assert K.cli_key("glab issue del 12 --repo acme/web", CTX) == "acme/web#12"
    assert K.cli_key("glab issue open 12 -R acme/web", CTX) == "acme/web#12"
    assert K.cli_key("glab incident close 5 -R acme/notes", KeyContext()) == "acme/notes#5"
    assert K.cli_key("glab incident del 5", CTX) == "acme/notes#5"


def test_cli_key_reads_flags_before_the_verb():
    for cmd in ("glab issue -R acme/web note 12 -m x", "glab issue --repo=acme/web close 12",
                "glab issue --repo acme/web close 12", "glab issue -Racme/web close 12",
                "glab incident -R acme/web close 12"):
        assert K.cli_key(cmd, CTX) == "acme/web#12", cmd


def test_cli_key_skips_flags_and_their_values_before_the_number():
    for cmd in ("glab issue note -m hi 12", "glab issue update -l bug 12", 'glab issue note --message "x" 12',
                'glab issue note -m "fix 13" 12', "glab issue update --unassign 12", "glab issue update --weight 3 12",
                "glab issue update --due-date 2026-12-01 12", "glab issue update --milestone 4 12",
                "glab issue update -a bob -u old 12", "glab issue update --custom=9 12", "glab issue close --yes 12",
                "glab issue update -t 'Title 7' -d 'see 8' 12"):
        assert K.cli_key(cmd, CTX) == "acme/notes#12", cmd
    for cmd in ("glab issue close 12 13", "glab issue close", "glab issue note -m 12", "glab issue note -m hi"):
        assert K.cli_key(cmd, CTX) is None, cmd
    # a separator inside a quote is part of the value: the issue is 99, never 12
    assert K.cli_key('glab issue note -m "see 12; then" 99', CTX) == "acme/notes#99"
    assert K.cli_key('glab issue note -m "unbalanced 12', CTX) is None


def test_cli_key_reads_the_line_as_the_shell_does():
    for cmd in ('glab issue -m "hello world" note 12', 'glab issue --message="x view b" note 12',
                'glab issue -m="x view y" close 12', 'glab issue -l "a b" update 12', 'glab incident -m "a b" note 12',
                "glab -R acme/notes issue close 12", "glab --repo acme/notes issue note 12 -m hi",
                "glab issue -R acme/notes -- close 12", 'glab issue note 12 -m "it is #13"',
                "glab issue close 12 | cat", "/usr/local/bin/glab issue close 12"):
        assert K.cli_key(cmd, CTX) == "acme/notes#12", cmd
    assert K.cli_key("glab -R other/repo issue close 12", CTX) == "other/repo#12"
    assert K.cli_key("glab issue view 12 && glab issue close 13", CTX) == "acme/notes#13"
    for cmd in ("glab issue note 12 -m ok && glab issue close 13", "glab issue note 12 -m ok; glab issue close 13",
                "glab issue close 12\nglab issue close 13", "GITLAB_REPO=acme/x glab issue close 12",
                "glab issue -x 5 close 12", 'git log --grep "glab issue close 12"', "glab issue list --label open"):
        assert K.cli_key(cmd, CTX) is None, cmd


def test_cli_key_drops_redirections_and_reads_w():
    for cmd in ("glab issue close 12 2>&1", "glab issue note 12 -m hi 2>/dev/null", "glab issue close 12 >/dev/null 2>&1",
                "glab issue close 12 >> log.txt", "glab issue close 12 &>out", "glab issue close 12 < /dev/null",
                'glab issue note 12 -m "a > 3"', "glab issue update -w 5 12", 'glab issue -m "x\ny" note 12'):
        assert K.cli_key(cmd, CTX) == "acme/notes#12", cmd
    assert K.cli_key("glab issue close 12>out", CTX) is None          # the shell reads 12> as a file descriptor


def test_cli_key_reads_git_url_repo_values():
    for repo in ("git@gitlab.com:acme/notes.git", "https://gitlab.com/acme/notes.git", "https://gitlab.com/acme/notes",
                 "ssh://git@gitlab.com/acme/notes.git"):
        assert K.cli_key(f"glab issue close 5 -R {repo}", CTX) == "acme/notes#5", repo
    assert K.cli_key("glab issue close 5 -R git@gitlab.com:acme/sub/notes.git", CTX) == "acme/sub/notes#5"
    assert K.cli_key("glab issue close 5 -R git@gitlab.com:", CTX) is None


def test_cli_key_repo_flag_forms():
    for cmd in ("glab issue close 12 -Racme/web", "glab issue close 12 -R=acme/web",
                "glab issue close 12 -R gitlab.example.com/acme/web", "glab issue close -R https://gitlab.com/acme/web 12",
                "glab issue close 12 --repo 'Acme/Web'"):
        assert K.cli_key(cmd, CTX) == "acme/web#12", cmd
    assert K.cli_key("glab issue close 12 -R gitlab.example.com/acme/sub/web", CTX) == "acme/sub/web#12"
    for cmd in ("glab issue close 12 -R web", "glab issue close 12 -R", "glab issue close 12 --repo=",
                "glab issue close 12 -R https://gitlab.com/web", "glab issue close 12 -R a$b/c"):
        assert K.cli_key(cmd, CTX) is None, cmd                       # a repo flag never falls back to default_repo


def test_walk_keys():
    assert K.walk_keys({"project_id": "Acme/Notes", "issue_iid": 5}, KeyContext()) == (["acme/notes#5"], False)
    assert K.walk_keys({"id": "90257082", "issue_iid": 5}, KeyContext()) == ([], True)
    assert K.walk_keys({"issue_iid": 5}, CTX) == (["acme/notes#5"], False)
    assert K.walk_keys({"group_id": "acme", "work_item_iid": 2}, KeyContext()) == ([], False)
    assert K.walk_keys({"project_id": "acme/notes", "merge_request_iid": 7}, KeyContext()) == ([], False)


def test_walk_keys_reads_strings_too():
    assert K.walk_keys({"issue_iid": 5}, KeyContext()) == ([], True)                 # no project, no default
    keys, unreadable = K.walk_keys({"body": "see acme/web#3", "url": "https://gitlab.com/acme/notes/-/issues/4"}, CTX)
    assert (sorted(keys), unreadable) == (["acme/notes#4", "acme/web#3"], False)
    assert K.unreadable_hint == "pass project_id as the project path (group/project), not its numeric ID"


def test_walk_keys_without_text_reads_only_iid_arguments():
    body = {"body": "see acme/web#3", "url": "https://gitlab.com/acme/notes/-/issues/4"}
    assert K.walk_keys(body, CTX, text=False) == ([], False)
    assert K.walk_keys({"project_id": "Acme/Notes", "issue_iid": 5, **body}, CTX, text=False) == (["acme/notes#5"],
                                                                                                  False)
    assert K.walk_keys({"project_id": "90257082", "issue_iid": 5, **body}, CTX, text=False) == ([], True)
    assert K.walk_keys({"issue_iid": 5}, KeyContext(), text=False) == ([], True)
    assert K.walk_keys({"issue_iid": 5}, CTX, text=False) == (["acme/notes#5"], False)
    assert K.walk_keys({"group_id": "acme", "work_item_iid": 2, **body}, CTX, text=False) == ([], False)


def test_key_project():
    assert K.key_project("group/sub/project#5") == "group/sub/project"
    assert K.key_project(K.parse("Acme/Notes#7")) == "acme/notes"


def test_key_context_url_agrees_with_the_client():
    from assay.trackers.keys import _gitlab_root
    from assay.vendors.gitlab import instance_url

    for url in (None, "", "https://gitlab.com/", "https://gl.corp/gitlab/", " https://x.test "):
        assert _gitlab_root(url) == instance_url(url)


def test_cli_key_finds_glab_however_the_executable_is_written():
    for exe in ('"glab"', "'glab'", "GLAB", "Glab", "glab.exe", "g\\lab", "gl''ab", "/opt/homebrew/bin/glab", "./glab",
                "glab \\\n", "command glab", "sudo glab", "sudo -u root glab"):
        assert K.cli_key(f"{exe} issue close 12 -R acme/web", CTX) == "acme/web#12", exe
    # an assignment can redirect glab, and xargs adds issues from its input: never read
    for exe in ("env X=1 glab", "X=1 glab", "xargs glab", "echo 13 | xargs glab"):
        assert K.cli_key(f"{exe} issue close 12 -R acme/web", CTX) is None, exe


def test_cli_key_joins_continued_lines():
    """A backslash-newline joins the lines: the -R on the next line is this command's project."""
    assert K.cli_key("glab issue close 12 \\\n  -R acme/web", CTX) == "acme/web#12"
    assert K.cli_key("glab issue note 12 -m 'a \\\n b'", CTX) == "acme/notes#12"


def test_cli_key_reads_work_items():
    for cmd in ("glab work-items update 42 -R acme/web --title x", "glab work-items delete 42 -R acme/web",
                "glab work-items update --iteration 123 42 -R acme/web", "glab work-items update 42 --parent 40 -R acme/web",
                "glab work-items update -F json --status done 42 --repo=acme/web",
                "glab work-items update --description-file d.md --duedate 2026-12-01 --startdate 2026-11-01 42 "
                "-R acme/web", "glab work-items update 42 --attach 7 -R acme/web"):
        assert K.cli_key(cmd, CTX) == "acme/web#42", cmd
    assert K.cli_key("glab work-items update 42", CTX) == "acme/notes#42"
    # a group's work item is not a project issue; a create or a list names no issue
    for cmd in ("glab work-items update 42 --group acme", "glab work-items delete 42 -g acme",
                "glab work-items update 42 --group=acme", "glab work-items create --title x",
                "glab work-items list -R acme/web"):
        assert K.cli_key(cmd, CTX) is None, cmd


def test_cli_key_reads_issue_flags_that_take_values():
    for cmd in ("glab issue update --estimate 3 12", "glab issue update --spend 2 12", "glab issue note --attach 4 12",
                "glab issue update --description-file 5 12"):
        assert K.cli_key(cmd, CTX) == "acme/notes#12", cmd


API_WRITES = (
    "glab api -X POST projects/acme%2Fweb/issues/12/notes -f body=x",
    "glab api --method PUT projects/acme%2Fweb/issues/12 -f state_event=close",
    "glab api projects/acme%2Fweb/issues/12/notes -f body=x",
    "glab api projects/acme%2Fweb/issues/12/notes -F body=x",
    "glab api projects/acme%2Fweb/issues/12/notes --raw-field body=x",
    "glab api projects/acme%2Fweb/issues/12/notes --field=body=x",
    "glab api projects/acme%2Fweb/issues/12/notes -fbody=x",
    "glab api projects/acme%2Fweb/issues/12/notes --input body.json",
    "glab api projects/acme%2Fweb/issues/12/notes --form body=x",
    "glab api -XDELETE projects/acme%2Fweb/issues/12",
    "glab api --method=patch projects/acme%2fweb/issues/12",
    "glab api -X=PUT projects/acme%2Fweb/issues/12 -H 'X-A: b'",
    'glab api -X PUT "projects/Acme%2FWeb/issues/12"',
    "glab api -X PUT /projects/acme%2Fweb/issues/12?x=1",
    "glab api -X PUT api/v4/projects/acme%2Fweb/issues/12",
    "glab api -X POST projects/acme%2Fweb/issues/12/links -f target_project_id=1 -f target_issue_iid=3",
    "GLAB api -X PUT projects/acme%2Fweb/issues/12",
    'glab api -X PUT projects/acme%2Fweb/issues/12 -f "title=issue: close"',
)


def test_cli_key_reads_glab_api_issue_writes():
    for cmd in API_WRITES:
        assert K.cli_key(cmd, CTX) == "acme/web#12", cmd


def test_cli_key_does_not_read_a_glab_word_behind_echo_as_the_glab_run():
    for cmd in ("echo glab issue view 12; gl$'a'b issue close 13",
                "echo glab issue view 12 -R acme/notes; gl$'a'b issue close 13 -R acme/notes"):
        assert K.cli_key(cmd, CTX) in (None, "acme/notes#13"), cmd


def test_cli_key_reads_combined_short_flags_and_quoted_executables():
    for cmd in ("glab api -iX DELETE projects/acme%2Fweb/issues/12", "glab api -if body=x projects/acme%2Fweb/issues/12/notes",
                "glab api -iXPUT projects/acme%2Fweb/issues/12", "/usr/bin/env glab issue close 12 -R acme/web",
                "timeout -s KILL 30s glab issue close 12 -R acme/web", "stdbuf -oL glab issue close 12 -R acme/web"):
        assert K.cli_key(cmd, CTX) == "acme/web#12", cmd
    assert K.cli_key("glab api -i projects/acme%2Fweb/issues/12", CTX) is None
    # a glab the shell splitter cannot see (ANSI-C quoting) never lets another glab's issue stand for the line
    for cmd in ("gl$'a'b issue close 12 -R acme/web", "glab issue view 12 && gl$'a'b issue close 13",
                "$'glab' issue close 12", '$"glab" issue close 12'):
        assert K.cli_key(cmd, CTX) is None, cmd


def test_cli_key_refuses_glab_api_writes_it_cannot_read():
    for cmd in ("glab api -X PUT projects/:fullpath/issues/12", "glab api -X PUT projects/:id/issues/12",
                "glab api -X PUT projects/90257082/issues/12", "glab api -X PUT projects/acme%2Fweb/issues/:iid",
                "glab api -X PUT projects/acme/web/issues/12", "glab api -X POST projects/acme%2Fweb/issues -f title=x",
                "glab api graphql -f query='mutation { updateIssue(input: {iid: \"12\"}) { errors } }'",
                "glab api -X PUT projects/acme%2Fweb/issues/12 && glab issue close 13",
                "X=1 glab api -X PUT projects/acme%2Fweb/issues/12"):
        assert K.cli_key(cmd, CTX) is None, cmd


def test_cli_key_ignores_glab_api_reads_and_other_writes():
    """An api read or a merge request write is not an issue write: the line's issue command decides."""
    for api in ("glab api projects/acme%2Fweb/issues/12", "glab api -X GET projects/acme%2Fweb/issues -f state=opened",
                "glab api --method get projects/acme%2Fweb/issues/12/notes -F per_page=5",
                "glab api -X POST projects/acme%2Fweb/merge_requests/7/notes -f body=x",
                "glab api graphql -f query='query { project(fullPath: \"a/b\") { issues { nodes { iid } } } }'"):
        assert K.cli_key(api, CTX) is None, api
        assert K.cli_key(api + " && glab issue close 13", CTX) == "acme/notes#13", api
