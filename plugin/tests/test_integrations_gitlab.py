"""The GitLab MCP server's catalog entries, and the tracker map shapes they need: composite project + iid key
arguments, URL key arguments, and a tool that is a scope write unless it names a work item."""
import json
from pathlib import Path

import pytest

from assay import _yaml, config, integrations
from assay.errors import Invalid
from assay.trackers import active
from assay.trackers.keys import GitLabKeys

FIXTURE = Path(__file__).parent / "fixtures" / "mcp" / "gitlab-mcp-19.7.json"
SERVER = "mcp__GitLab__"
HINT = GitLabKeys.unreadable_hint
PROJECT_IID = {"project": "project_id", "iid": "work_item_iid", "group": "group_id"}


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _gitlab(server_id="gitlab-mcp") -> dict:
    (s,) = [s for s in integrations.servers("trackers", "gitlab") if s["id"] == server_id]
    return s


def _raw_gitlab() -> dict:
    raw = _yaml.yaml.safe_load((Path(integrations.__file__).parent / "catalog.yml").read_text(encoding="utf-8"))
    (s,) = [s for s in raw["trackers"]["gitlab"]["servers"] if s["id"] == "gitlab-mcp"]
    return s


@pytest.fixture
def gitlab(qa_home):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "gitlab", "acme/notes")


def c(tool, **tool_input):
    return integrations.tracker_classify(SERVER + tool, tool_input, "gitlab")


# --- the catalog entries -------------------------------------------------------------------------------------------

def test_gitlab_entry_matches_the_frozen_fixture():
    fx = _fixture()
    listed = {t["name"]: t for t in fx["tools"]}
    superseded = {t["name"]: t for t in fx["superseded"]}
    assert len(listed) == 49 and len(superseded) == 10
    every = set(listed) | set(superseded)
    s = _gitlab()
    assert s["level"] == "recommended" and s["official"] is True and s["label"] == "GitLab MCP server"
    assert s["recognise"] == ["gitlab", "/api/v4/mcp"]
    assert s["verified_version"] == "19.7" and s["verified_min"] == "19.5"
    # reads: every get_, list_ and search name (listed or superseded), semantic_search and validate_ci_file
    reads = {n for n in every if n.startswith(("get_", "list_", "search"))} | {"semantic_search", "validate_ci_file"}
    assert set(s["read_tools"]) == reads
    assert {"get_issue", "get_workitem_notes", "get_merge_request_notes", "get_pipeline_jobs"} <= reads
    assert s["read_actions"] == {}
    assert s["key_args"] == {
        "save_note": [{"url": "url"}, PROJECT_IID],
        "save_work_item": [{"url": "url"}, PROJECT_IID, "parent_id"],
        "link_work_items": [{"url": "url"}, PROJECT_IID,
                            {"project": "project_id", "iid": "work_items_ids[]", "group": "group_id"}],
    }
    # no superseded write names an issue: create_issue's id is the project, manage_pipeline's a pipeline's
    assert not set(superseded) & set(s["key_args"])
    assert s["create_tools"] == {"save_work_item": [], "create_issue": []}
    assert set(s["scope_tools"]) == {
        "save_note", "accept_merge_request", "add_branch", "add_commit", "apply_suggestion", "delete_pipeline",
        "fork_repository", "save_merge_request", "save_merge_request_review", "save_pipeline", "save_pipeline_job",
        "save_project", "save_todo", "manage_pipeline"}
    # every one of the 59 tools is classified; a read is nothing else; every other tool is a key, create or scope
    writes = set(s["key_args"]) | set(s["create_tools"]) | set(s["scope_tools"])
    assert every - (reads | writes) == set(), "unclassified fixture tools: a new server version needs a decision"
    assert not reads & writes
    # every tool the map names is the server's (listed, or superseded and still callable)
    assert (reads | writes | set(s["tools"].values())) - every == set()
    # a listed write that takes a work item iid is a key write
    for name, t in listed.items():
        if name not in reads and "work_item_iid" in t["args"]:
            assert name in s["key_args"], name
    assert s["tools"] == {"fetch_issue": "get_work_item", "search": "list_work_items", "add_comment": "save_note",
                          "add_tag": "save_work_item", "create_issue": "save_work_item",
                          "list_projects": "list_projects"}
    assert set(s["capabilities"]) == set(integrations.CONTRACTS["trackers"])
    assert s["unlisted_tools"] == sorted(superseded)


def test_gitlab_entry_validates_against_its_tool_list():
    names = [t["name"] for t in _fixture()["tools"]]
    raw = _raw_gitlab()
    integrations._server("trackers", "gitlab", {**raw, "tool_list_fixture": names})
    bad = {**raw, "key_args": {**raw["key_args"], "update_issue": ["id"]}, "tool_list_fixture": names}
    with pytest.raises(Invalid, match="update_issue"):
        integrations._server("trackers", "gitlab", bad)


def test_gitlab_install_text_and_the_known_server():
    s = _gitlab()
    for part in ("claude mcp add -s user --transport http GitLab https://<host>/api/v4/mcp", "/mcp",
                 "top-level group", "instance", "OAuth", "fine-grained"):
        assert part in s["install"], part
    z = _gitlab("zereight-gitlab-mcp")
    assert z["level"] == "known" and z["recognise"] == ["mcp-gitlab", "zereight"]
    assert "@zereight/mcp-gitlab" in z["install"] and "read-only" in z["install"]
    assert z["tools"] == {} and z["read_tools"] == [] and z["key_args"] == {} and z["create_tools"] == {}
    assert z["scope_tools"] == [] and z["unlisted_tools"] == []


def test_mapped_tracker_types_include_gitlab():
    """Replaces test_tracker_mcp_gate's ["azure"] pin: the GitLab entry has a map too."""
    assert integrations.mapped_tracker_types() == ["azure", "gitlab"]


@pytest.mark.parametrize("tool", ["jira", "youtrack"])
def test_save_custom_still_refuses_a_type_without_a_catalog_map(qa_home, tool):
    with pytest.raises(Invalid, match=r"only for trackers with a catalog map \(azure, gitlab\)"):
        integrations.save_custom("trackers", tool, "my-server", {"fetch_issue": "get_issue"}, ["get_issue"])
    assert "trackers" not in ((config.load().get("integrations") or {}).get("custom") or {})


# --- composite and URL key arguments -------------------------------------------------------------------------------

def test_composite_key_from_project_and_iid(gitlab):
    assert c("save_note", project_id="Acme/Notes", work_item_iid=5, body="x") == {
        "kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp"}
    assert c("save_work_item", project_id="acme/notes", work_item_iid="5", title="t")["keys"] == ["acme/notes#5"]
    assert c("save_note", project_id="acme/notes", work_item_iid=5.0)["keys"] == ["acme/notes#5"]


def test_numeric_project_is_unreadable_with_the_hint(gitlab):
    for project in ("90257082", 90257082):
        assert c("save_note", project_id=project, work_item_iid=5, body="x") == {
            "kind": "write", "keys": [], "server": "gitlab-mcp", "unreadable": True, "hint": HINT}, project
    # an iid that is not a number is unreadable, and the project hint does not apply
    for iid in (True, 5.5, "five", {"x": 1}):
        assert c("save_note", project_id="acme/notes", work_item_iid=iid) == {
            "kind": "write", "keys": [], "server": "gitlab-mcp", "unreadable": True}, iid


def test_group_level_item_is_a_keyless_write(gitlab):
    for tool in ("save_note", "save_work_item", "link_work_items"):
        assert c(tool, group_id="acme", work_item_iid=5, body="x") == {
            "kind": "write", "keys": [], "server": "gitlab-mcp"}, tool


def test_iid_alone_uses_default_repo_or_is_unreadable(gitlab):
    assert c("save_note", work_item_iid=5, body="x")["keys"] == ["acme/notes#5"]
    active.remember("ACME", "gitlab")  # no default repository
    found = c("save_note", work_item_iid=5, body="x")
    assert found["kind"] == "write" and found["unreadable"] is True and found["hint"] == HINT
    config.set_value("active_project", None)  # no active project: no default repository either
    assert c("save_note", work_item_iid=5)["unreadable"] is True


def test_another_trackers_default_repo_is_not_used(gitlab):
    active.remember("ACME", "azure", "acme/notes")
    assert c("save_note", work_item_iid=5)["unreadable"] is True


def test_url_argument_forms(gitlab):
    for url in ("https://gitlab.com/acme/notes/-/issues/5", "https://gitlab.com/Acme/Notes/-/work_items/5"):
        assert c("save_work_item", url=url, title="t") == {
            "kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp"}, url
    for url in ("https://gitlab.com/acme/notes/-/merge_requests/7", "https://gitlab.com/groups/acme/-/epics/3",
                "https://gitlab.com/groups/acme/-/work_items/3"):
        assert c("save_note", url=url, body="x") == {"kind": "scope", "keys": [], "server": "gitlab-mcp"}, url
    # a project URL: a create, never unreadable
    assert c("save_work_item", url="https://gitlab.com/acme/notes", title="Bug", type_name="Issue") == {
        "kind": "create", "keys": [], "server": "gitlab-mcp"}
    # the tracker's own instance
    active.remember("ACME", "gitlab", "acme/notes", "https://gitlab.example.com")
    assert c("save_note", url="https://gitlab.example.com/acme/notes/-/issues/9")["keys"] == ["acme/notes#9"]


def test_url_argument_unknown_shape_is_unreadable(gitlab):
    for url in ("https://other.example/acme/notes/-/issues/5", "https://gitlab.com/acme/notes/issues/5",
                "not a url", 5.5):
        assert c("save_note", url=url, body="x") == {  # no project hint: the URL is the fault
            "kind": "write", "keys": [], "server": "gitlab-mcp", "unreadable": True}, url


def test_scope_tool_with_a_key_is_a_write(gitlab):
    assert c("save_note", project_id="acme/notes", merge_request_iid=7, body="x") == {
        "kind": "scope", "keys": [], "server": "gitlab-mcp"}
    assert c("save_note", url="https://gitlab.com/acme/notes/-/merge_requests/7", body="x")["kind"] == "scope"
    assert c("save_note", project_id="acme/notes", work_item_iid=5, body="x") == {
        "kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp"}
    assert c("save_note", url="https://gitlab.com/acme/notes/-/issues/5", body="x")["kind"] == "write"
    assert c("accept_merge_request", project_id="acme/notes", merge_request_iid=7)["kind"] == "scope"


def test_mapped_tools_read_no_keys_from_free_text(gitlab):
    """A mapped tool whose key arguments are empty never takes a key from free text: a mention is not a write."""
    assert c("save_note", project_id="acme/notes", merge_request_iid=7, body="fixes acme/notes#12") == {
        "kind": "scope", "keys": [], "server": "gitlab-mcp"}
    assert c("save_work_item", project_id="acme/notes", title="Bug", description="see acme/notes#12") == {
        "kind": "create", "keys": [], "server": "gitlab-mcp"}
    # an unmapped tool (no key_args at all) still reads text
    integrations.save_custom("trackers", "gitlab", "zgl", {"fetch_issue": "get_issue"}, read_tools=["get_issue"])
    found = integrations.tracker_classify("mcp__zgl__post_comment", {"body": "see acme/notes#12"}, "gitlab")
    assert found == {"kind": "write", "keys": ["acme/notes#12"], "server": "zgl"}


def test_create_becomes_a_write_with_an_iid(gitlab):
    assert c("save_work_item", project_id="acme/notes", title="Bug", type_name="Issue") == {
        "kind": "create", "keys": [], "server": "gitlab-mcp"}
    assert c("save_work_item", project_id="acme/notes", work_item_iid=5, state="close") == {
        "kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp"}
    assert c("save_work_item", project_id="90257082", work_item_iid=5)["unreadable"] is True
    assert c("create_issue", id="acme/notes", title="Bug") == {"kind": "create", "keys": [], "server": "gitlab-mcp"}


def test_link_targets_are_keys_and_global_ids_unreadable(gitlab):
    found = c("link_work_items", project_id="acme/notes", work_item_iid=5, work_items_ids=[7, "8"],
              link_type="relates_to")
    assert found == {"kind": "write", "keys": ["acme/notes#5", "acme/notes#7", "acme/notes#8"],
                     "server": "gitlab-mcp"}
    found = c("link_work_items", project_id="acme/notes", work_item_iid=5, work_items_ids=["gid://gitlab/WorkItem/9"])
    assert found["keys"] == ["acme/notes#5"] and found["unreadable"] is True and "hint" not in found


def test_parent_work_item_is_an_unreadable_write(gitlab):
    """Setting a parent changes the parent work item; parent_id is a global ID, never a group/project#n key."""
    for parent in (9, "gid://gitlab/WorkItem/9"):
        assert c("save_work_item", project_id="acme/notes", title="t", parent_id=parent) == {
            "kind": "write", "keys": [], "server": "gitlab-mcp", "unreadable": True}, parent
        assert c("save_work_item", project_id="acme/notes", work_item_iid=5, parent_id=parent) == {
            "kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp", "unreadable": True}, parent


def test_project_less_iids_follow_the_url_project(gitlab):
    # the work items GitLab resolves in the URL's project, never in the default repository
    assert c("link_work_items", url="https://gitlab.com/other/proj/-/work_items/5", work_items_ids=[7]) == {
        "kind": "write", "keys": ["other/proj#5", "other/proj#7"], "server": "gitlab-mcp"}
    # a url value that gives no key leaves a project-less iid unreadable
    for url in ("https://gitlab.com/other/proj", "https://gitlab.com/other/proj/-/merge_requests/3", "junk"):
        found = c("save_work_item", url=url, work_item_iid=5)
        assert found["kind"] == "write" and found["unreadable"] is True and found["keys"] == [], url
        assert "hint" not in found, url
    # a project given beside the url wins for its own iid
    assert c("link_work_items", url="https://gitlab.com/other/proj/-/work_items/5", project_id="acme/notes",
             work_items_ids=[7])["keys"] == ["other/proj#5", "acme/notes#7"]
    # unchanged: the URL alone, and an iid alone (no url) in the default repository
    assert c("save_note", url="https://gitlab.com/acme/notes/-/issues/5") == {
        "kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp"}
    assert c("save_note", work_item_iid=5) == {"kind": "write", "keys": ["acme/notes#5"], "server": "gitlab-mcp"}


def test_reads_are_reads(gitlab):
    for tool in ("get_work_item", "list_work_items", "search", "get_issue", "get_workitem_notes", "validate_ci_file"):
        assert c(tool, project_id="90257082", work_item_iid=5) == {"kind": "read", "keys": [],
                                                                   "server": "gitlab-mcp"}, tool


def test_unmapped_tool_uses_walk_keys(gitlab):
    """A tool no map names (a custom zereight server's) is a write with the format's walk: a numeric project is
    unreadable (no hint: the hint is for a composite entry's project only), a project path is a key."""
    integrations.save_custom("trackers", "gitlab", "zgl", {"fetch_issue": "get_issue"}, read_tools=["get_issue"])
    cls = integrations.tracker_classify
    assert cls("mcp__zgl__create_issue_note", {"project_id": "90257082", "issue_iid": 5}, "gitlab") == {
        "kind": "write", "keys": [], "server": "zgl", "unreadable": True}
    assert cls("mcp__zgl__create_issue_note", {"project_id": "acme/notes", "issue_iid": 5, "body": "see other/x#2"},
               "gitlab")["keys"] == ["acme/notes#5", "other/x#2"]
    assert cls("mcp__zgl__get_issue", {"project_id": "1", "issue_iid": 5}, "gitlab")["kind"] == "read"
    # the known catalog entry, recognised by name, has no map: every tool is a write with the walk's keys
    found = cls("mcp__mcp-gitlab__update_issue", {"project_id": "acme/notes", "issue_iid": 5}, "gitlab")
    assert found == {"kind": "write", "keys": ["acme/notes#5"], "server": "zereight-gitlab-mcp"}
    # a mapped tool whose key paths find nothing (a renamed argument) asks the walk too
    assert c("save_note", project_id="acme/notes", issue_iid=5)["keys"] == ["acme/notes#5"]
    assert c("save_note", project_id="1", noteable_iid=5)["unreadable"] is True


# --- map-other, save-custom and compare ----------------------------------------------------------------------------

SCHEMAS = {
    "create_issue_note": {"properties": {"project_id": {"type": "string"}, "issue_iid": {"type": "number"},
                                         "body": {"type": "string"}}},
    "update_work_item": {"properties": {"id": {"type": "string"}, "iid": {"type": "number"},
                                        "group_id": {"type": "string"}, "title": {"type": "string"}}},
    "note_by_url": {"properties": {"url": {"type": "string"}, "body": {"type": "string"}}},
}


def test_map_other_proposes_composites_for_gitlab_only(gitlab):
    want = {"create_issue_note": [{"project": "project_id", "iid": "issue_iid"}],
            "update_work_item": [{"project": "id", "iid": "iid", "group": "group_id"}],
            "note_by_url": [{"url": "url"}]}
    out = integrations.map_other("trackers", "zgl", list(SCHEMAS), SCHEMAS, tracker_type="gitlab")
    assert out["key_args"] == want
    # the active project's tracker by default
    assert integrations.map_other("trackers", "zgl", list(SCHEMAS), SCHEMAS)["key_args"] == want
    # other trackers' proposals are unchanged
    assert integrations.map_other("trackers", "zgl", list(SCHEMAS), SCHEMAS, tracker_type="azure")["key_args"] == {
        "update_work_item": ["id", "iid"]}
    # mapping entries round-trip through save-custom and the gate's reading of the custom entry
    saved = integrations.save_custom("trackers", "gitlab", "zgl", {}, key_args=out["key_args"],
                                     scope_tools=["note_by_url"])
    stored = config.load()["integrations"]["custom"]["trackers"]["zgl"]
    assert stored == saved and saved["key_args"] == want
    assert integrations._custom_tracker_map("zgl", stored)["key_args"] == want
    cls = integrations.tracker_classify
    assert cls("mcp__zgl__create_issue_note", {"project_id": "Acme/Notes", "issue_iid": 3}, "gitlab")["keys"] == [
        "acme/notes#3"]
    assert cls("mcp__zgl__note_by_url", {"url": "https://gitlab.com/acme/notes/-/merge_requests/2"},
               "gitlab")["kind"] == "scope"
    assert cls("mcp__zgl__note_by_url", {"url": "https://gitlab.com/acme/notes/-/issues/2"},
               "gitlab")["keys"] == ["acme/notes#2"]


def test_compare_ignores_unlisted_superseded_tools():
    fx = _fixture()
    listed = [t["name"] for t in fx["tools"]]
    clean = {"missing": [], "extra": [], "required_missing": [], "matches": True}
    assert integrations.compare_tools("trackers", "gitlab-mcp", listed) == clean
    assert integrations.compare_tools("trackers", "gitlab-mcp", listed + [t["name"] for t in fx["superseded"]]) == clean
    out = integrations.compare_tools("trackers", "gitlab-mcp", [n for n in listed if n != "save_pipeline"])
    assert out["missing"] == ["save_pipeline"] and out["matches"] is True


BASE = {"id": "t", "level": "known", "recognise": ["t"], "install": "i"}
MESSAGE = "key_args entries must be a path or {project, iid[, group]} or {url}"


def test_mapping_entry_validation(qa_home):
    for entry in ({"project": "a"}, {"iid": "b", "url": "u"}, {"project": "a", "iid": "b", "x": "c"},
                  {"project": "a[]", "iid": "b"}, {"project": "a", "iid": "b[].c"}, {"url": "u[]"},
                  {"project": "a", "iid": 5}, {"url": "bad path!"}, {}, 5, None, ["a"]):
        with pytest.raises(Invalid, match=MESSAGE.replace("[", r"\[").replace("]", r"\]")):
            integrations._server("trackers", "gitlab", {**BASE, "key_args": {"w": [entry]}})
    ok = integrations._server("trackers", "gitlab", {**BASE, "key_args": {"w": [
        "id", {"project": "a", "iid": "b[]"}, {"project": "a", "iid": "b", "group": "g"}, {"url": "u"}]}})
    assert ok["key_args"]["w"][1] == {"project": "a", "iid": "b[]"}
    # a tool may be a scope tool and a key tool; never a scope tool and a create
    ok = integrations._server("trackers", "gitlab", {**BASE, "key_args": {"w": [{"url": "u"}]}, "scope_tools": ["w"]})
    assert ok["scope_tools"] == ["w"]
    with pytest.raises(Invalid, match="overlap"):
        integrations._server("trackers", "gitlab", {**BASE, "create_tools": {"w": []}, "scope_tools": ["w"]})
    with pytest.raises(Invalid, match="unlisted_tools"):
        integrations._server("trackers", "gitlab", {**BASE, "unlisted_tools": "get_issue"})
    with pytest.raises(Invalid, match=MESSAGE.replace("[", r"\[").replace("]", r"\]")):
        integrations.save_custom("trackers", "gitlab", "zgl", {}, key_args={"w": [{"project": "a"}]})


# --- Azure and Jira: main's results, pinned --------------------------------------------------------------------------

AZ = "mcp__azure-devops__"
AZ_SERVER = "azure-devops-mcp"


def _w(*keys, unreadable=False, kind="write", server=AZ_SERVER):
    out = {"kind": kind, "keys": list(keys), "server": server}
    if unreadable:
        out["unreadable"] = True
    return out


UNRECOGNISED = {"kind": "unrecognised", "keys": [], "server": None}
# (tool, input, tracker type, main's result) for the calls of test_tracker_mcp_gate's Azure cases and
# test_integrations_trackers, and the Jira and YouTrack calls; copied from main at d99c4ad
MAIN_RESULTS = [
    (AZ + "wit_work_item_write", {"action": "update", "id": 4521, "updates": [{"path": "/fields/System.State"}]},
     "azure", _w("4521")),
    (AZ + "wit_work_item_write", {"action": "update", "id": 99}, "azure", _w("99")),
    (AZ + "wit_work_item_write", {"action": "update"}, "azure", _w()),
    (AZ + "wit_work_item_write", {"action": "create", "project": "P", "workItemType": "Bug", "fields": []}, "azure",
     _w(kind="create")),
    (AZ + "wit_work_item_link_write", {"updates": [{"id": 1, "linkToId": 4521, "type": "related"}]}, "azure",
     _w("1", "4521")),
    (AZ + "wit_work_item_write", {"action": "update", "batchUpdates": [{"id": "#1"}, {"id": "4521"}]}, "azure",
     _w("1", "4521")),
    (AZ + "wit_work_item", {"id": 4521}, "azure", _w(kind="read")),
    (AZ + "wit_backlog", {"action": "list", "team": "T"}, "azure", _w(kind="read")),
    (AZ + "wit_backlog", {"action": "reorder", "ids": [4521]}, "azure", _w("4521")),
    (AZ + "repo_pull_request_thread_write", {"action": "create", "pullRequestId": 7, "content": "hi"}, "azure",
     _w("7", kind="scope")),
    (AZ + "repo_pull_request_write", {"action": "create", "repositoryId": "r", "workItems": "4521 77"}, "azure",
     _w("4521", "77")),
    (AZ + "wit_work_item_write", {"action": "update", "id": 4521.0}, "azure", _w("4521")),
    (AZ + "wit_backlog", {"action": "reorder", "ids": [4521.0]}, "azure", _w("4521")),
    (AZ + "wit_work_item_write", {"action": "update", "id": 4521.5}, "azure", _w(unreadable=True)),
    (AZ + "wit_work_item_write", {"action": "update", "id": "abc"}, "azure", _w(unreadable=True)),
    (AZ + "wit_work_item_write", {"action": "update", "id": {"x": 1}}, "azure", _w(unreadable=True)),
    (AZ + "wit_work_item_write", {"action": "update", "id": True}, "azure", _w(unreadable=True)),
    (AZ + "wit_work_item_write", {"action": "update", "id": [[4521]]}, "azure", _w(unreadable=True)),
    (AZ + "wit_work_item_write", {"action": "add_child", "parentId": 4521, "title": "child"}, "azure", _w("4521")),
    (AZ + "wit_get_work_item", {"id": 4521}, "azure", _w("4521")),
    (AZ + "wiki_upsert_page", {"path": "/x"}, "azure", _w(kind="scope")),
    (AZ + "wit_work_item_write", {"action": "update", "id": " #4521 "}, "azure", _w("4521")),
    (AZ + "wit_backlog", {"action": "reorder", "ids": [4521.0, "77"]}, "azure", _w("4521", "77")),
    (AZ + "repo_pull_request_write", {"action": "update", "workItems": "4521, 77"}, "azure", _w("4521", "77")),
    (AZ + "repo_pull_request_write", {"action": "update", "workItems": ""}, "azure", _w()),
    (AZ + "repo_pull_request_write", {"action": "update"}, "azure", _w()),
    (AZ + "wit_work_item_write", {"action": "update", "parentId": "nope", "id": 4521}, "azure",
     _w("4521", unreadable=True)),
    (AZ + "wit_work_item_write", {"action": "update", "batchUpdates": [4521]}, "azure", _w(unreadable=True)),
    (AZ + "repo_pull_request_write", {"action": "update", "workItems": "4521 x"}, "azure",
     _w("4521", unreadable=True)),
    (AZ + "wit_work_item_comment_write", {"workItemIdentifier": 4521, "comment": "fixes #77"}, "azure", _w("4521")),
    (AZ + "wit_work_item_write", {"action": "update", "updates": [{"id": "4521"}]}, "azure", _w("4521")),
    (AZ + "wit_work_item_comment_write", {"workItemId": "abc"}, "azure", _w(unreadable=True)),
    (AZ + "wit_work_item_link_write", {"sourceId": 4521}, "azure", _w("4521")),
    (AZ + "wit_work_item_link_write", {"sourceWorkItemId": 4521}, "azure", _w("4521")),
    (AZ + "wit_work_item_write", {"action": "create", "parentId": 4521, "project": "P"}, "azure", _w("4521")),
    (AZ + "wit_work_item_write", {"action": "create", "project": "P",
                                  "fields": [{"name": "System.Description", "value": "see #77"}]}, "azure",
     _w(kind="create")),
    (AZ + "wit_some_new_tool", {"workItemId": 4521, "text": "see #77"}, "azure", _w("4521", "77")),
    (AZ + "wit_newer_tool", {"workItemId": 4521}, "azure", _w("4521")),
    (AZ + "wit_new_tool", {"id": 4521}, "azure", _w("4521")),
    ("mcp__playwright__browser_click", {}, "azure", UNRECOGNISED),
    ("Bash", {}, "azure", UNRECOGNISED),
    ("mcp__atlassian__createJiraIssue", {"projectKey": "ACME", "summary": "x"}, "jira", _w(server="atlassian-mcp")),
    ("mcp__atlassian__editJiraIssue", {"issueIdOrKey": "ACME-12", "fields": {}}, "jira",
     _w("ACME-12", server="atlassian-mcp")),
    ("mcp__atlassian__getJiraIssue", {"issueIdOrKey": "ACME-12"}, "jira", _w("ACME-12", server="atlassian-mcp")),
    ("mcp__youtrack__update_issue", {"issueId": "ACME-12"}, "jira", UNRECOGNISED),
    (AZ + "wit_work_item_write", {"action": "update", "id": 4521}, "jira", UNRECOGNISED),
    (AZ + "update_work_item", {"id": "ACME-12"}, "jira", UNRECOGNISED),
    ("mcp__atlassian__createJiraIssue", {"projectKey": "ACME", "summary": "x"}, "youtrack", UNRECOGNISED),
    ("mcp__atlassian__editJiraIssue", {"issueIdOrKey": "ACME-12", "fields": {}}, "youtrack", UNRECOGNISED),
    ("mcp__atlassian__getJiraIssue", {"issueIdOrKey": "ACME-12"}, "youtrack", UNRECOGNISED),
    ("mcp__youtrack__update_issue", {"issueId": "ACME-12"}, "youtrack", _w("ACME-12", server="youtrack-mcp")),
    (AZ + "wit_work_item_write", {"action": "update", "id": 4521}, "youtrack", UNRECOGNISED),
    (AZ + "update_work_item", {"id": "ACME-12"}, "youtrack", UNRECOGNISED),
]


def test_azure_and_jira_classification_unchanged(qa_home):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "azure")
    got = [integrations.tracker_classify(tool, tool_input, kind) for tool, tool_input, kind, _ in MAIN_RESULTS]
    assert got == [want for *_, want in MAIN_RESULTS]
