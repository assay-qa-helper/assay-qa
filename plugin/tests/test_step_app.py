import json
from datetime import datetime, timezone

import pytest

from assay.errors import Invalid
from assay.models import Step


@pytest.fixture(autouse=True)
def acme(run_cli, svc, project):
    run_cli("project", "use", "ACME")
    run_cli("app", "add", "client", "--kind", "desktop", "--base-version", 1)


def _draft(run_cli, tmp_path, steps):
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"title": "Share", "steps": steps, "story_ref": "ACME-1"}))
    return run_cli("test", "draft", "--file", f)


def test_step_without_app_unchanged_json():
    assert Step("Share", "Shared").to_dict() == {"action": "Share", "expected": "Shared", "basis": "rule",
                                                 "citation": None}
    assert Step("Share", "Shared", app="client").to_dict()["app"] == "client"


def test_draft_file_accepts_app(svc, run_cli, tmp_path):
    out = _draft(run_cli, tmp_path, [{"action": "Create notebook", "expected": "Created", "app": "client"},
                                     {"action": "Open shared", "expected": "Listed", "app": "web"}])
    steps = svc.get_test(out["test"]["key"]).steps
    assert [s.app for s in steps] == ["client", "web"]


def test_step_app_must_exist(svc):
    with pytest.raises(Invalid) as e:
        svc.draft_test("ACME", "Share", "", [Step("Share", "Shared", app="mobile")], story_ref="ACME-1")
    assert "mobile" in e.value.message and "client" in e.value.message


def test_ui_edit_accepts_app():
    from assay.ui.api import _edit_steps
    out = _edit_steps({"steps": [{"action": "A", "expected": "B", "app": "client"}, {"action": "C", "expected": "D"}]})
    assert out[0]["app"] == "client" and "app" not in out[1]


def test_export_shows_app_prefix(svc):
    from assay.export_md import _test_text
    t = svc.draft_test("ACME", "Share", "", [Step("Share it", "Shared", app="client"), Step("Look", "Seen")],
                       story_ref="ACME-1")
    text = _test_text(svc, svc.get_test(t.key), datetime.now(timezone.utc))[1]
    assert "| 1 | [client] Share it |" in text and "| 2 | Look |" in text


def test_unknown_step_keys_are_ignored_on_read():
    from assay.service.tests import step_from
    s = step_from({"action": "A", "expected": "B", "basis": "rule", "citation": None, "app": "web", "later": 1})
    assert (s.action, s.app) == ("A", "web")


def test_steps_with_app_need_a_newer_client(svc):
    from assay.bundle import transforms
    from assay.storage import migrate
    latest = max(n for n, _, _ in migrate._migrations())
    assert latest >= 37 and 37 in transforms.NO_TRANSFORM_NEEDED
