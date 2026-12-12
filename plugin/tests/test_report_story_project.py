import pytest

from assay import config, report
from assay.errors import Invalid


def test_project_for_azure_story_comes_from_its_session(svc, project):
    svc.open_session("ACME", "4521", "A", "analysis")
    assert report._project_for_story(svc, "4521") == "ACME"


def test_project_for_jira_story_unchanged(svc, project):
    assert report._project_for_story(svc, "ACME-12") == "ACME"


def test_project_for_unknown_prefix_uses_active_project(svc, project):
    config.set_value("active_project", "ACME")
    assert report._project_for_story(svc, "ZZZ-1") == "ACME"
    assert report._project_for_story(svc, "9999") == "ACME"  # no session: the active project


def test_project_for_story_without_any_project_is_an_error(svc, project, qa_home):
    with pytest.raises(Invalid):
        report._project_for_story(svc, "9999")
