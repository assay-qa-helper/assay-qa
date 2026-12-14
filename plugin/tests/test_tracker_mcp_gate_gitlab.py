"""The tracker MCP gate for GitLab's MCP server, and the glab command-line rules: a key write needs the story's
tracker_write gate, creates and scope writes pass in the main session and never for a subagent, and a write whose
issue cannot be read is refused with the fix."""
import re

import pytest

from assay import agent_bindings, config, hooks
from assay.errors import Unavailable
from assay.trackers import active

POLICY = hooks.load_policy()
SUB = {"agent_id": "a1", "agent_type": "general-purpose"}
SERVER = "mcp__GitLab__"
LABEL_DENY = "writing to GitLab is reserved for the main session: return the request to it"
KEY = "acme/notes#5"
APPROVE = "assay gate approve acme/notes#5 tracker_write"
MR_URL = "https://gitlab.com/acme/notes/-/merge_requests/7"
ISSUE_URL = "https://gitlab.com/acme/notes/-/issues/5"


def mcp(tool, **tool_input):
    return {"tool_name": SERVER + tool, "tool_input": tool_input}


def bash(cmd, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **extra}


def decide(payload, svc=None, unavailable=False):
    def factory():
        if unavailable:
            raise Unavailable("local database could not start")
        if svc is None:
            raise AssertionError("this call needs no database")
        return svc
    return hooks.pre_tool_use(payload, POLICY, factory)


@pytest.fixture
def gitlab(qa_home):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "gitlab", "acme/notes")


def test_save_note_on_an_issue_needs_the_gate(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    call = mcp("save_note", project_id="acme/notes", work_item_iid=5, body="hi")
    d = decide(call, svc)
    assert not d.allow and APPROVE in d.message
    svc.approve_gate(KEY, "tracker_write")
    assert decide(call, svc).allow


def test_numeric_project_id_is_refused_with_the_fix(gitlab):
    d = decide(mcp("save_note", project_id="90257082", work_item_iid=5, body="hi"), unavailable=True)
    assert not d.allow
    assert ("could not read the issue in mcp__GitLab__save_note: pass project_id as the project path (group/project), "
            "not its numeric ID") in d.message


def test_project_path_in_any_case_is_gated_on_the_key(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    d = decide(mcp("save_note", project_id="Acme/Notes", work_item_iid=5, body="hi"), svc)
    assert not d.allow and APPROVE in d.message


def test_save_note_on_a_merge_request_is_a_scope_write(gitlab):
    for call in (mcp("save_note", project_id="acme/notes", merge_request_iid=7, body="hi"),
                 mcp("save_note", url=MR_URL, body="hi")):
        assert decide(call).allow  # a scope write needs no database
        d = decide({**call, **SUB})
        assert not d.allow and LABEL_DENY in d.message


def test_an_issue_url_beside_a_merge_request_url_needs_the_gate(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    d = decide(mcp("save_note", url=ISSUE_URL, body="hi"), svc)
    assert not d.allow and APPROVE in d.message


def test_save_work_item_create_by_project_url(gitlab):
    call = mcp("save_work_item", url="https://gitlab.com/acme/notes", title="Bug", type_name="Issue")
    assert decide(call).allow  # a create: no database, never "unreadable"
    d = decide({**call, **SUB})
    assert not d.allow and LABEL_DENY in d.message


def test_save_work_item_update_needs_the_gate(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    for call in (mcp("save_work_item", project_id="acme/notes", work_item_iid=5, state="close"),
                 mcp("save_work_item", url=ISSUE_URL, title="New title")):
        d = decide(call, svc)
        assert not d.allow and APPROVE in d.message, call
    svc.approve_gate(KEY, "tracker_write")
    assert decide(mcp("save_work_item", project_id="acme/notes", work_item_iid=5, state="close"), svc).allow


def test_every_linked_issue_is_gated(gitlab, svc, project):
    svc.open_session("ACME", "acme/notes#7", "A", "analysis")
    call = mcp("link_work_items", project_id="acme/notes", work_item_iid=5, work_items_ids=[7], link_type="relates_to")
    d = decide(call, svc)
    assert not d.allow and "assay gate approve acme/notes#7 tracker_write" in d.message


def test_group_level_write_main_ok_subagent_denied(gitlab):
    call = mcp("save_note", group_id="acme", work_item_iid=5, body="hi")
    assert decide(call).allow
    d = decide({**call, **SUB})
    assert not d.allow and LABEL_DENY in d.message


def test_reads_pass(gitlab):
    """No database call, and no glob rule denies a GitLab read: the glob rules read keys with no GitLab context."""
    for tool in ("get_work_item", "list_work_items", "search"):
        call = mcp(tool, project_id="acme/notes", work_item_iid=5, query="acme/notes#5")
        assert decide(call).allow, tool
        assert decide({**call, **SUB}).allow, tool


def test_the_mcp_gate_decides_not_the_glob_rules(gitlab, svc, project):
    """hooks.issue_key (the glob-rule path) finds keys with no context. For a GitLab write the MCP gate refuses
    first, with its own message: a session for another issue does not gate this call, and a gated one is not
    reported by a glob rule."""
    svc.open_session("ACME", "acme/notes#9", "A", "analysis")
    assert decide(mcp("save_note", project_id="acme/notes", work_item_iid=5, body="see acme/notes#9"), svc).allow
    svc.open_session("ACME", KEY, "A", "analysis")
    d = decide(mcp("save_note", project_id="acme/notes", work_item_iid=5, body="see acme/notes#9"), svc)
    assert not d.allow and APPROVE in d.message and "acme/notes#9" not in d.message.replace(APPROVE, "")


def test_key_case_is_one_story(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    d = decide(mcp("save_note", project_id="Acme/Notes", work_item_iid=5, body="hi"), svc)
    assert not d.allow and APPROVE in d.message
    svc.approve_gate(KEY, "tracker_write")
    assert decide(mcp("save_note", project_id="Acme/Notes", work_item_iid=5, body="hi"), svc).allow


def test_superseded_create_issue_is_a_create(gitlab, svc, project):
    """create_issue is also a tracker_write glob (the older rule): it reads the database to look for a key, finds
    none in a create, and passes in main."""
    call = mcp("create_issue", id="acme/notes", title="Bug")
    assert decide(call, svc).allow
    assert not decide({**call, **SUB}).allow  # denied by the glob group's own message


def test_database_down_blocks_gitlab_writes(gitlab):
    call = mcp("save_note", project_id="acme/notes", work_item_iid=5, body="hi")
    d = decide(call, unavailable=True)
    assert not d.allow and "local database could not start" in d.message
    # a read and a create need no database
    assert decide(mcp("get_work_item", project_id="acme/notes", work_item_iid=5), unavailable=True).allow
    assert decide(mcp("save_work_item", project_id="acme/notes", title="t"), unavailable=True).allow


def test_jira_and_azure_projects_unchanged(qa_home):
    """A project whose tracker is not GitLab: a GitLab server's save_note is not a tracker write for main (no map
    applies to the project's type), and a subagent is still refused."""
    config.set_value("active_project", "ACME")
    for ttype in ("jira", "azure"):
        active.remember("ACME", ttype)
        call = mcp("save_note", project_id="acme/notes", work_item_iid=5, body="hi")
        assert decide(call).allow, ttype
        assert not decide({**call, **SUB}).allow, ttype


def test_glab_cli_rules(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    d = decide(bash("glab issue note 5 -R acme/notes -m hi"), svc)
    assert not d.allow and APPROVE in d.message
    svc.approve_gate(KEY, "tracker_write")
    assert decide(bash("glab issue note 5 -R acme/notes -m hi"), svc).allow
    # a create goes through bug triage, before any database call
    d = decide(bash("glab issue create -t Bug -R acme/notes"))
    assert not d.allow and "Create issues through bug triage" in d.message
    # reads are untouched, for main and for a subagent
    assert decide(bash("glab mr view 7")).allow
    assert decide(bash("glab issue view 5 -R acme/notes", **SUB)).allow
    # a subagent never writes
    assert not decide(bash("glab issue close 5 -R acme/notes", **SUB)).allow
    assert not decide(bash("glab issue create -t x", **SUB)).allow
    agent_bindings.write("ta1", {"agent_run_id": "r-" + "0" * 34, "agent": "tech-analyst", "item": "ACME-12",
                                 "mode": None, "project": "ACME"})
    ta = {"agent_id": "ta1", "agent_type": "assay:tech-analyst"}
    assert not decide(bash("glab mr create --title x", **ta)).allow
    assert decide(bash("glab mr view 7", **ta)).allow
    assert decide(bash("glab ci list", **ta)).allow


def test_glab_aliases_are_gated(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    # `comment` and `del` are `note` and `delete`: gated on the issue's tracker_write
    for cmd in ("glab issue comment 5 -R acme/notes -m hi", "glab issue del 5 -R acme/notes"):
        d = decide(bash(cmd), svc)
        assert not d.allow and APPROVE in d.message, cmd
    # `new` is `create`: through bug triage, before any database call
    d = decide(bash("glab issue new -t Bug -R acme/notes"))
    assert not d.allow and "Create issues through bug triage" in d.message
    svc.approve_gate(KEY, "tracker_write")
    assert decide(bash("glab issue comment 5 -R acme/notes -m hi"), svc).allow
    # a subagent never writes, under any name
    for cmd in ("glab issue comment 5 -R acme/notes -m hi", "glab issue new -t x", "glab issue del 5 -R acme/notes",
                "glab issue note 5 -R acme/notes -m hi", "glab issue delete 5 -R acme/notes"):
        assert not decide(bash(cmd, **SUB)).allow, cmd


def test_glab_open_alias_and_incident_commands_are_gated(gitlab, svc, project):
    svc.open_session("ACME", KEY, "A", "analysis")
    for cmd in ("glab issue open 5 -R acme/notes", "glab incident close 5 -R acme/notes",
                "glab incident open 5 -R acme/notes", "glab incident del 5 -R acme/notes"):
        d = decide(bash(cmd), svc)
        assert not d.allow and APPROVE in d.message, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd
    svc.approve_gate(KEY, "tracker_write")
    assert decide(bash("glab incident comment 5 -R acme/notes -m hi"), svc).allow
    # incident reads are not on the read list: tech-analyst and CI stay denied
    agent_bindings.write("ta1", {"agent_run_id": "r-" + "0" * 34, "agent": "tech-analyst", "item": "ACME-12",
                                 "mode": None, "project": "ACME"})
    ta = {"agent_id": "ta1", "agent_type": "assay:tech-analyst"}
    assert not decide(bash("glab incident view 5", **ta)).allow


def test_glab_repo_flag_decides_the_issue(gitlab, svc, project):
    """The default repo is acme/notes, but `-R other/repo` names another project's issue 5."""
    svc.open_session("ACME", "other/repo#5", "A", "analysis")
    d = decide(bash("glab issue close 5 -R other/repo"), svc)
    assert not d.allow and "assay gate approve other/repo#5 tracker_write" in d.message
    d = decide(bash("glab issue comment 5 --repo other/repo -m hi"), svc)
    assert not d.allow and "other/repo#5" in d.message


def test_glab_read_aliases_stay_allowed_for_tech_analyst(gitlab):
    agent_bindings.write("ta1", {"agent_run_id": "r-" + "0" * 34, "agent": "tech-analyst", "item": "ACME-12",
                                 "mode": None, "project": "ACME"})
    ta = {"agent_id": "ta1", "agent_type": "assay:tech-analyst"}
    for cmd in ("glab issue show 5 -R acme/notes", "glab issue ls", "glab mr ls", "glab mr show 7", "glab ci ls"):
        assert decide(bash(cmd, **ta)).allow, cmd
    assert not decide(bash("glab mr create --title x", **ta)).allow


def test_glab_cli_rules_in_a_jira_project(qa_home):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "jira")
    assert decide(bash("glab issue create -t Bug")).allow
    assert decide(bash("glab issue note 5 -R acme/notes -m hi")).allow


def test_glab_close_without_a_repo_is_keyed_to_the_default_repo(gitlab, svc, project):
    """Known limit: with no -R the issue is taken to be in the project's default repository."""
    svc.open_session("ACME", KEY, "A", "analysis")
    d = decide(bash("glab issue close 5"), svc)
    assert not d.allow and APPROVE in d.message


FLAGS_FIRST = ("glab issue -R acme/notes note 12 -m x", "glab issue --repo=acme/notes close 12",
               "glab issue --repo acme/notes update 12 -l bug", "glab issue -Racme/notes reopen 12",
               "glab incident -R acme/notes close 12")
GLAB_API_WRITES = ("glab api -X POST projects/acme%2Fnotes/issues/12/notes -f body=x",
                   "glab api --method PUT projects/acme%2Fnotes/issues/12 -f state_event=close")
SUBAGENT_PROFILES = [p for p in POLICY["profiles"] if p != "main" and not p.startswith("_")]
KEY12 = "acme/notes#12"
APPROVE12 = "assay gate approve acme/notes#12 tracker_write"
NEED_KEY = ("could not read which issue this command writes to: give the issue number and -R group/project (or set "
            "tracker.default_repo), then approve with assay gate approve <KEY> tracker_write")


def test_glab_flags_before_the_verb_are_gated_on_the_issue(gitlab, svc, project):
    svc.open_session("ACME", KEY12, "A", "analysis")
    for cmd in FLAGS_FIRST:
        d = decide(bash(cmd), svc)
        assert not d.allow and APPROVE12 in d.message, cmd
    svc.approve_gate(KEY12, "tracker_write")
    for cmd in FLAGS_FIRST:
        assert decide(bash(cmd), svc).allow, cmd


def test_glab_writes_with_flags_first_or_through_the_api_are_denied_to_every_subagent():
    for profile in SUBAGENT_PROFILES:
        rules = hooks.effective_rules(POLICY, profile)
        for cmd in FLAGS_FIRST + GLAB_API_WRITES + ("glab issue -R acme/notes create -t x",):
            assert any(re.search(p, cmd) for p in rules["deny_bash"]), (profile, cmd)
        for cmd in ("glab issue view 12 -R acme/notes", "glab issue -R acme/notes view 12", "glab mr view 7",
                    "glab issue --repo=acme/notes list"):
            assert not any(re.search(p, cmd) for p in rules["deny_bash"]), (profile, cmd)


def test_glab_writes_through_hooks_are_denied_to_a_subagent(gitlab):
    agent_bindings.write("ex1", {"agent_run_id": "r-" + "1" * 34, "agent": "explorer", "item": "ACME-12",
                                 "mode": None, "project": "ACME"})
    explorer = {"agent_id": "ex1", "agent_type": "assay:explorer"}
    for cmd in FLAGS_FIRST + GLAB_API_WRITES:
        assert not decide(bash(cmd, **explorer)).allow, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd


def test_glab_flags_before_the_number_are_gated_on_the_issue(gitlab, svc, project):
    svc.open_session("ACME", KEY12, "A", "analysis")
    for cmd in ("glab issue note -m hi 12", "glab issue update -l bug 12", 'glab issue note --message "x" 12',
                'glab issue note -m "fix 13" 12'):
        d = decide(bash(cmd), svc)
        assert not d.allow and APPROVE12 in d.message, cmd


def test_glab_write_whose_issue_cannot_be_read_is_refused(gitlab, svc, project):
    for cmd in ("glab issue close 12 13", "glab issue close", "glab issue note -m hi", "glab issue close 12 -R web"):
        d = decide(bash(cmd), svc)
        assert not d.allow and NEED_KEY in d.message, cmd
    # with the database down it is refused all the same
    assert not decide(bash("glab issue close 12 13"), unavailable=True).allow


def test_glab_write_without_a_default_repo_or_repo_flag_is_refused(qa_home, svc, project):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "gitlab")
    d = decide(bash("glab issue close 12"), svc)
    assert not d.allow and NEED_KEY in d.message


def test_azure_cli_rule_without_a_readable_key_still_passes_for_main(qa_home, svc, project):
    """Only the glab rule carries need_key: an Azure command whose work item cannot be read passes as before."""
    config.set_value("active_project", "ACME")
    active.remember("ACME", "azure")
    assert decide(bash("a" + "z boards work-item update --title x"), svc).allow
    assert [r for r in POLICY["profiles"]["main"]["require"] if r.get("need_key")] == [
        r for r in POLICY["profiles"]["main"]["require"] if r.get("trackers") == ["gitlab"]
        and r.get("predicate") == "gate_present"]


def test_ci_profile_denies_glab_writes(gitlab, monkeypatch):
    monkeypatch.setenv("ASSAY_CI", "1")
    assert not decide(bash("glab mr note 7 -m hi")).allow
    assert decide(bash("glab mr view 7")).allow


# --- second fix: coarse patterns, the parser decides ------------------------------------------------------------------

QUOTED_FLAG_WRITES = ('glab mr --message="a view" note 7', 'glab issue --message="x view b" note 12',
                      'glab issue -m="x view y" close 12', 'glab ci -f="x list" run',
                      'glab issue -m="x view y" note 12')
SPACED_VALUE_WRITES = ('glab issue -m "hello world" note 12', 'glab issue -l "a b" update 12',
                       'glab incident -m "a b" note 12')
FLAGS_BEFORE_ISSUE = ("glab -R acme/notes issue close 12", "glab --repo acme/notes issue note 12 -m hi")
CHAINED = ("glab issue note 12 -m ok && glab issue close 13", "glab issue view 12 && glab issue close 13")
ALL_WRITES = QUOTED_FLAG_WRITES + SPACED_VALUE_WRITES + FLAGS_BEFORE_ISSUE + CHAINED
PLAIN_READS = ("glab issue view 12", "glab issue list", "glab mr view 7", "glab mr diff 7", "glab mr ls",
               "glab issue -R acme/notes view 12", "glab ci status")


def _bind(agent_id, agent):
    agent_bindings.write(agent_id, {"agent_run_id": "r-" + agent_id.ljust(34, "0")[:34], "agent": agent,
                                    "item": "ACME-12", "mode": None, "project": "ACME"})
    return {"agent_id": agent_id, "agent_type": "assay:" + agent}


def test_every_write_form_is_denied_to_every_subagent_profile():
    for profile in SUBAGENT_PROFILES:
        rules = hooks.effective_rules(POLICY, profile)
        for cmd in ALL_WRITES:
            assert any(re.search(p, cmd) for p in rules["deny_bash"]), (profile, cmd)


def test_every_write_form_is_denied_through_the_hook_to_subagents_and_ci(gitlab, monkeypatch):
    agents = [SUB] + [_bind(f"b{i}", name) for i, name in
                      enumerate(("explorer", "test-executor", "tech-analyst", "test-reviewer"))]
    for cmd in ALL_WRITES:
        for who in agents:
            assert not decide(bash(cmd, **who), unavailable=True).allow, (who["agent_id"], cmd)
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in ALL_WRITES:
        assert not decide(bash(cmd), unavailable=True).allow, cmd


def test_plain_reads_pass_for_tech_analyst_and_ci(gitlab, monkeypatch):
    ta = _bind("tr1", "tech-analyst")
    for cmd in PLAIN_READS:
        assert decide(bash(cmd, **ta)).allow, cmd
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in PLAIN_READS:
        assert decide(bash(cmd)).allow, cmd


def test_new_glab_write_denies_everything_the_old_one_denied():
    import subprocess
    from pathlib import Path

    import yaml

    root = Path(hooks.__file__).resolve().parents[2]
    old = yaml.safe_load(subprocess.run(["git", "show", "fa5a323:plugin/assay/policy/gates.yml"], cwd=root,
                                        capture_output=True, text=True, check=True).stdout)["bash_patterns"]["glab_write"]
    new = POLICY["patterns"]["glab_write"]
    commands = ALL_WRITES + PLAIN_READS + (
        "glab mr create --title x", "glab issue note 5 -m hi", "glab issue create -t x", "glab ci run",
        "glab repo clone a/b", "glab api projects", "glab api -X POST projects/1/issues/2/notes",
        "glab issue -R acme/notes note 12 -m x", "glab incident view 5", "glab mr approve 7", "glab mr merge 7",
        "glab issue view 12 -R acme/notes", "glab ci view", "glab ci list", "glab ci ls", "glab repo view",
        "glab auth status", "glab auth login", "glab mr show 7", "glab issue ls", "glab --help",
        "glab issue --label x view 12", 'glab issue -R "acme/notes" view 12')
    widened = {"glab issue -R acme/notes view 12"}  # the one read form the ruling adds: [R] before the read verb
    for cmd in commands:
        if re.search(old, cmd) and cmd not in widened:
            assert re.search(new, cmd), cmd
    assert not re.search(new, "glab issue -R acme/notes view 12")
    for cmd in QUOTED_FLAG_WRITES:
        assert re.search(new, cmd), cmd
    assert re.search(new, "glab issue view 12 && glab issue close 13")   # every glab in the line is judged


def test_main_session_gates_each_readable_form_on_its_issue(gitlab, svc, project):
    for key in (KEY12, "other/repo#12", "acme/notes#13"):
        svc.open_session("ACME", key, "A", "analysis")
    expected = {cmd: KEY12 for cmd in QUOTED_FLAG_WRITES[1:3] + QUOTED_FLAG_WRITES[4:] + SPACED_VALUE_WRITES
                + FLAGS_BEFORE_ISSUE}
    expected.update({"glab -R other/repo issue close 12": "other/repo#12",
                     "glab issue view 12 && glab issue close 13": "acme/notes#13"})
    for cmd, key in expected.items():
        d = decide(bash(cmd), svc)
        assert not d.allow and f"assay gate approve {key} tracker_write" in d.message, cmd


def test_main_session_refuses_what_it_cannot_read(gitlab, svc, project):
    for cmd in ("glab issue note 12 -m ok && glab issue close 13", "glab issue close 12 13",
                "GITLAB_REPO=acme/x glab issue close 12", "glab issue -x 5 close 12"):
        d = decide(bash(cmd), svc)
        assert not d.allow and NEED_KEY in d.message, cmd


def test_mentions_inside_other_commands(gitlab, svc, project):
    """`xglab` is not glab; a glab write quoted inside another command is refused in a GitLab project (it cannot be
    read as a glab run): accepted over-matching."""
    assert decide(bash("echo xglab issue close 5"), svc).allow
    d = decide(bash('git log --grep "glab issue close"'), svc)
    assert not d.allow and NEED_KEY in d.message


QUOTED_SEPARATORS = {'glab issue -m "a;b" note 12': KEY12, 'glab issue -l "x|y" update 12': KEY12,
                     'glab issue --message="a;b" note 12': KEY12, 'glab issue -m "a & b" note 12': KEY12,
                     'glab -R a/b issue -m "a&b" note 12': "a/b#12", 'glab issue -m "x\ny" note 12': KEY12,
                     "glab issue close 12 2>&1": KEY12, "glab issue note 12 -m hi 2>/dev/null": KEY12,
                     "glab issue close 12 >/dev/null 2>&1": KEY12, "glab issue update -w 5 12": KEY12}


def test_separators_inside_quotes_and_redirections_are_read(gitlab, svc, project):
    for key in set(QUOTED_SEPARATORS.values()):
        svc.open_session("ACME", key, "A", "analysis")
    for cmd, key in QUOTED_SEPARATORS.items():
        d = decide(bash(cmd), svc)
        assert not d.allow and f"assay gate approve {key} tracker_write" in d.message, cmd
    d = decide(bash('glab issue -t "a;b" create'))
    assert not d.allow and "Create issues through bug triage" in d.message


def test_a_read_alone_still_passes_and_an_unrelated_verb_elsewhere_is_gated(gitlab, svc, project):
    assert decide(bash("glab issue view 12")).allow
    assert decide(bash("glab issue view 12 | head -5")).allow
    # accepted over-match: a write verb elsewhere in the line brings the rule in; the parser reads the view's issue
    svc.open_session("ACME", KEY12, "A", "analysis")
    d = decide(bash("glab issue view 12; echo close it"), svc)
    assert not d.allow and APPROVE12 in d.message


def test_main_glab_rules_do_not_apply_to_jira_or_azure(qa_home, monkeypatch):
    config.set_value("active_project", "ACME")
    for ttype in ("jira", "azure"):
        active.remember("ACME", ttype)
        for cmd in ALL_WRITES + ("glab issue create -t Bug",):
            assert decide(bash(cmd)).allow, (ttype, cmd)
        ta = _bind("tj1", "tech-analyst")
        for cmd in ("glab mr create --title x", "glab api projects", "glab issue note 5 -m hi"):
            assert not decide(bash(cmd, **ta)).allow, (ttype, cmd)
    monkeypatch.setenv("ASSAY_CI", "1")
    assert not decide(bash("glab mr note 7 -m hi")).allow


# --- glab api and glab work-items (task 13) ---------------------------------------------------------------------------

BUG_TRIAGE = "Create issues through bug triage"
API_ISSUE_WRITES = (
    "glab api -X POST projects/acme%2Fnotes/issues/12/notes -f body=x",
    "glab api --method PUT projects/acme%2Fnotes/issues/12 -f state_event=close",
    "glab api projects/acme%2Fnotes/issues/12/notes -f body=x",
    "glab api projects/acme%2Fnotes/issues/12/notes --raw-field body=x",
    "glab api projects/acme%2Fnotes/issues/12/notes --field body=x",
    "glab api projects/acme%2Fnotes/issues/12/notes -F body=x",
    "glab api projects/acme%2Fnotes/issues/12/notes --input body.json",
    "glab api projects/acme%2Fnotes/issues/12/notes --form body=x",
    "glab api -XDELETE projects/acme%2Fnotes/issues/12",
    "glab api --method=patch projects/acme%2fnotes/issues/12",
    'glab api -X "PUT" "projects/Acme%2FNotes/issues/12"',
    'glab api -X PUT projects/acme%2Fnotes/issues/12 -H "X-A: a;b" -f "title=issue: close"',
)
API_UNREADABLE = (
    "glab api -X PUT projects/:fullpath/issues/12", "glab api -X PUT projects/:id/issues/12 -f title=x",
    "glab api -X PUT projects/90257082/issues/12", "glab api -X PUT projects/acme%2Fnotes/issues/:iid",
    "glab api graphql -f query='mutation { updateIssue(input: {iid: \"12\"}) { errors } }'",
    "glab api graphql -f query='mutation { workItemUpdate(input: {}) { errors } }'",
    "glab api graphql -F query=@x.graphql -f q='MUTATION createNote'",
)
API_CREATES = ("glab api -X POST projects/acme%2Fnotes/issues -f title=Bug", "glab api projects/:fullpath/issues -f title=x",
               "glab api --method post 'projects/acme%2Fnotes/issues?confidential=true'")
API_NOT_TRACKER_WRITES = (
    "glab api projects/acme%2Fnotes/issues/12", "glab api projects/acme%2Fnotes/issues --paginate",
    "glab api -X GET projects/acme%2Fnotes/issues -f state=opened",
    "glab api --method get projects/acme%2Fnotes/issues/12/notes -F per_page=5",
    "glab api -X POST projects/acme%2Fnotes/merge_requests/7/notes -f body=x",
    "glab api -X POST projects/acme%2Fnotes/pipeline -f ref=main",
    "glab api graphql -f query='query { project(fullPath: \"acme/notes\") { issues { nodes { iid } } } }'",
    "glab api graphql -f query='mutation { mergeRequestSetLabels(input: {}) { errors } }'",
)


def test_glab_api_issue_writes_need_the_issue_gate(gitlab, svc, project):
    svc.open_session("ACME", KEY12, "A", "analysis")
    for cmd in API_ISSUE_WRITES:
        d = decide(bash(cmd), svc)
        assert not d.allow and APPROVE12 in d.message, cmd
    svc.approve_gate(KEY12, "tracker_write")
    for cmd in API_ISSUE_WRITES:
        assert decide(bash(cmd), svc).allow, cmd


def test_glab_api_writes_whose_issue_cannot_be_read_are_refused(gitlab, svc, project):
    for cmd in API_UNREADABLE:
        d = decide(bash(cmd), svc)
        assert not d.allow and NEED_KEY in d.message, cmd


def test_glab_api_issue_create_goes_through_bug_triage(gitlab):
    for cmd in API_CREATES:
        d = decide(bash(cmd))  # refused before any database call
        assert not d.allow and BUG_TRIAGE in d.message, cmd


def test_other_glab_api_calls_pass_in_the_main_session(gitlab):
    for cmd in API_NOT_TRACKER_WRITES:
        assert decide(bash(cmd)).allow, cmd  # no database call: not a tracker write


UNENCODED_API_WRITES = (
    "glab api -X PUT projects/acme/web/issues/12", "glab api -X PUT projects/acme/notes/issues/1",
    "glab api -X PUT projects/a/b/c/issues/1", "glab api -X PUT projects/acme%2Fnotes/-/issues/1",
    "glab api -X PUT https://gitlab.com/api/v4/projects/acme/notes/issues/1",
    "glab api --input body.json projects/acme/notes/issues/1", "glab api -X POST projects/acme/notes/issues -f title=x",
    "glab api -X POST projects/a/b/issues -f title=x", "glab api projects/acme/notes/issues -f title=x",
    "glab api -f title=x projects/acme/notes/issues",
)


def test_glab_api_writes_with_an_unencoded_project_path_are_refused(gitlab, svc, project):
    """GitLab wants the project path encoded (acme%2Fnotes); a path with slashes cannot be read, so it is refused."""
    for cmd in UNENCODED_API_WRITES:
        d = decide(bash(cmd), svc)
        assert not d.allow and (NEED_KEY in d.message or BUG_TRIAGE in d.message), cmd


def test_a_glab_run_hidden_behind_echo_is_not_read_as_the_issue(gitlab, svc, project):
    svc.open_session("ACME", KEY12, "A", "analysis")
    svc.approve_gate(KEY12, "tracker_write")
    for cmd in ("echo glab issue view 12; gl$'a'b issue close 13",
                "echo glab issue view 12 -R acme/notes; gl$'a'b issue close 13 -R acme/notes"):
        d = decide(bash(cmd), svc)
        assert not d.allow, cmd
        assert NEED_KEY in d.message or "acme/notes#13" in d.message, (cmd, d.message)


def test_glab_api_combined_short_flags_are_read(gitlab, svc, project):
    """`-i` (--include) is a boolean: pflag reads `-iX DELETE` and `-if body=x` as -i plus -X / -f."""
    key = "acme/notes#1"
    svc.open_session("ACME", key, "A", "analysis")
    for cmd in ("glab api -iX DELETE projects/acme%2Fnotes/issues/1",
                "glab api -if body=x projects/acme%2Fnotes/issues/1/notes"):
        d = decide(bash(cmd), svc)
        assert not d.allow and "assay gate approve acme/notes#1 tracker_write" in d.message, cmd
    assert decide(bash("glab api -i projects/acme%2Fnotes/issues/1")).allow  # a read: no database call


def test_glab_api_is_denied_to_subagents_and_ci(gitlab, monkeypatch):
    ta = _bind("api1", "tech-analyst")
    for cmd in API_ISSUE_WRITES + API_UNREADABLE + API_CREATES + API_NOT_TRACKER_WRITES:
        assert not decide(bash(cmd, **ta), unavailable=True).allow, cmd
        assert not decide(bash(cmd, **SUB), unavailable=True).allow, cmd
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in API_ISSUE_WRITES + API_NOT_TRACKER_WRITES:
        assert not decide(bash(cmd), unavailable=True).allow, cmd


def test_glab_api_rules_do_not_apply_to_jira_or_azure(qa_home):
    config.set_value("active_project", "ACME")
    for ttype in ("jira", "azure", "youtrack"):
        active.remember("ACME", ttype)
        for cmd in API_ISSUE_WRITES + API_UNREADABLE + API_CREATES:
            assert decide(bash(cmd)).allow, (ttype, cmd)


def test_glab_work_items_writes_are_gated_like_issue_writes(gitlab, svc, project):
    key = "acme/notes#42"
    svc.open_session("ACME", key, "A", "analysis")
    cmds = ("glab work-items update 42 --title x", "glab work-items delete 42 -R acme/notes",
            "glab work-items -R acme/notes update 42 -d y", "glab work-items update --iteration 9 42 --repo=acme/notes")
    for cmd in cmds:
        d = decide(bash(cmd), svc)
        assert not d.allow and "assay gate approve acme/notes#42 tracker_write" in d.message, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd
    svc.approve_gate(key, "tracker_write")
    for cmd in cmds:
        assert decide(bash(cmd), svc).allow, cmd
    for cmd in ("glab work-items update 42 --group acme", "glab work-items delete 42 43"):
        d = decide(bash(cmd), svc)
        assert not d.allow and NEED_KEY in d.message, cmd
    for cmd in ("glab work-items create --type issue --title Bug", "glab work-items create -t x -R acme/notes"):
        d = decide(bash(cmd))
        assert not d.allow and BUG_TRIAGE in d.message, cmd
        assert not decide(bash(cmd, **SUB)).allow, cmd


def test_glab_work_items_list_is_a_read(gitlab, monkeypatch):
    ta = _bind("wi1", "tech-analyst")
    for cmd in ("glab work-items list", "glab work-items list -R acme/notes", "glab work-items -R acme/notes list",
                "glab work-items list --type issue -g acme"):
        assert decide(bash(cmd)).allow, cmd
        assert decide(bash(cmd, **ta)).allow, cmd
        assert decide(bash(cmd, **SUB)).allow, cmd
    for cmd in ("glab work-items update 42 --title x", "glab work-items create --title x", "glab work-items delete 42"):
        assert not decide(bash(cmd, **ta), unavailable=True).allow, cmd
    monkeypatch.setenv("ASSAY_CI", "1")
    assert decide(bash("glab work-items list -R acme/notes")).allow
    assert not decide(bash("glab work-items update 42 --title x"), unavailable=True).allow


# The command lines glab 1.138.0 ran against a real project (exit code 0), with acme/notes in place of the project.
REAL_READS = ("glab issue view 1 -R acme/notes", "glab issue -R acme/notes view 1", "glab -R acme/notes issue view 1",
              "glab issue --repo=acme/notes view 1", "glab issue -R=acme/notes view 1",
              "glab issue show 1 -R acme/notes", "glab work-items list -R acme/notes",
              "glab issue view https://gitlab.com/acme/notes/-/issues/1", "GLAB issue view 1 -R acme/notes",
              '"glab" issue view 1 -R acme/notes')
# Reads glab accepted that a helper agent is still refused: known over-matches (not in the plain read forms, or the raw
# text `glab \` matches the write pattern), kept refused on purpose for now; they may become allowed later.
REAL_READS_REFUSED = ("glab issue -Racme/notes view 1", "glab incident list -R acme/notes",
                      "glab \\\n issue view 1 -R acme/notes")
REAL_WRITES = {
    "glab issue note -m 'glab live check: flag before the number' 1 -R acme/notes": "acme/notes#1",
    "glab issue comment 1 -m 'glab live check: comment alias' -R acme/notes": "acme/notes#1",
    "glab issue -R acme/notes note 1 -m 'glab live check: -R before the verb'": "acme/notes#1",
    "glab issue close 2 -R acme/notes": "acme/notes#2",
    "glab issue open 2 -R acme/notes": "acme/notes#2",
    "glab issue update 2 -l assay-check -R acme/notes": "acme/notes#2",
    "glab issue update -l 'a label with spaces' 2 -R acme/notes": "acme/notes#2",
}


def test_real_glab_command_lines(gitlab, svc, project, monkeypatch):
    from assay.trackers.keys import GitLabKeys, KeyContext

    keys, ctx = GitLabKeys(), KeyContext(default_repo="acme/notes")
    for key in set(REAL_WRITES.values()):
        svc.open_session("ACME", key, "A", "analysis")
    agents = [SUB, _bind("rl1", "tech-analyst"), _bind("rl2", "explorer")]
    for cmd, key in REAL_WRITES.items():
        assert keys.cli_key(cmd, ctx) == key, cmd
        d = decide(bash(cmd), svc)
        assert not d.allow and f"assay gate approve {key} tracker_write" in d.message, cmd
        for who in agents:
            assert not decide(bash(cmd, **who), unavailable=True).allow, (who["agent_id"], cmd)
    # `close 2 1 … --help` names two issues: refused in the main session
    d = decide(bash("glab issue close 2 1 -R acme/notes --help"), svc)
    assert not d.allow and NEED_KEY in d.message
    for cmd in REAL_READS:
        assert decide(bash(cmd, **agents[1])).allow, cmd
        assert decide(bash(cmd), svc).allow, cmd
    for cmd in REAL_READS_REFUSED:
        assert not decide(bash(cmd, **agents[1])).allow, cmd
    # `glab issues` is not a glab command: refused to helper agents, not gated in the main session
    assert not decide(bash("glab issues view 1 -R acme/notes", **agents[1])).allow
    assert decide(bash("glab issues view 1 -R acme/notes")).allow
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in REAL_WRITES:
        assert not decide(bash(cmd), unavailable=True).allow, cmd
