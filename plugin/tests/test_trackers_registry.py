import pytest

from assay import plugin_config, trackers
from assay.errors import Invalid


def test_registry_lists_builtin_trackers():
    names = trackers.names()
    assert {"youtrack", "jira", "azure"} <= set(names)
    assert names[:2] == ("youtrack", "jira")
    assert plugin_config.SUPPORTED_TRACKERS == names
    assert set(names) == set(trackers.api_names())
    assert trackers.get("jira").needs_email and not trackers.get("youtrack").needs_email
    assert trackers.get("jira").mcp_hints == ("atlassian", "jira")


@pytest.mark.skip(reason="superseded by test_unknown_tracker_message_lists_gitlab (GitLab plan)")
def test_unknown_tracker_message_lists_every_registered_name():
    supported = ", ".join(trackers.names())
    with pytest.raises(Invalid) as exc:
        trackers.get("linear")
    assert str(exc.value) == f"tracker type 'linear' is not supported yet (supported: {supported})"
    assert "(supported: youtrack, jira, azure)" in str(exc.value)


def test_unknown_tracker_message_lists_gitlab():
    supported = ", ".join(trackers.names())
    with pytest.raises(Invalid) as exc:
        trackers.get("linear")
    assert str(exc.value) == f"tracker type 'linear' is not supported yet (supported: {supported})"
    assert "(supported: youtrack, jira, azure, gitlab)" in str(exc.value)
