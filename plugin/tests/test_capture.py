"""`assay run step … --capture`: Assay takes and attaches a step's evidence from the Playwright CLI session itself."""
import os

import pytest

from assay.models import Step
from conftest import PNG_1X1, start_video


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """A playwright-cli that writes each capture's file; FAKE_FAIL=<command> makes that command fail."""
    png = tmp_path / "shot.png"
    png.write_bytes(PNG_1X1)
    calls = tmp_path / "calls.txt"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "playwright-cli"
    fake.write_text(f"""#!/bin/sh
echo "$*" >> "{calls}"
cmd="$2"
[ "$FAKE_FAIL" = "$cmd" ] && exit 1
case "$cmd" in
  screenshot) cp "{png}" "${{3#--filename=}}" ;;
  snapshot) echo "- button \\"Allow\\"" > "${{3#--filename=}}" ;;
  eval) echo "<html><body>page</body></html>" > "$5" ;;
  requests) echo "1. [GET] https://app.test/ => [200] OK" ;;
  console) echo "Error: boom" ;;
esac
exit 0
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:" + os.environ["PATH"])
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    return calls


def _run(svc, settings=None):
    svc.create_project("DEMO", "Demo", {"evidence": settings or {}})
    t = svc.draft_test("DEMO", "t", "", [Step("open the team", "Allow is shown"), Step("press Allow", "text gone")])
    svc.approve_test(t.key, 1)
    run = svc.start_run(t.key, 1, "local")
    start_video(svc, run.id)
    return run


def kinds(svc, run_id, step):
    return sorted(e.kind for e in svc.get_run(run_id).evidence if e.step == step)


def test_passed_step_light_gets_screenshot_and_network_list(svc, run_cli, fake_cli):
    run = _run(svc)
    out = run_cli("run", "step", run.id, 1, "--status", "passed", "--actual", "Allow button is shown",
                  "--capture", "--session", "assay-1", "--label", "team admin page")
    assert out["step"]["status"] == "passed"
    assert out["evidence"] == [{"kind": "screenshot", "label": "step 1: team admin page"}]
    assert "not_captured" not in out
    assert kinds(svc, run.id, 1) == ["screenshot"]
    from assay import capture
    assert (capture.step_dir(run.id) / "net" / "step-01.txt").read_text().startswith("1. [GET]")  # for run network
    assert "-s=assay-1 eval" not in fake_cli.read_text()  # light: no page HTML on a passed step


def test_full_setting_adds_page_html_and_network_off_skips_the_list(svc, run_cli, fake_cli):
    run = _run(svc, {"steps": "full", "network": "off"})
    run_cli("run", "step", run.id, 1, "--status", "passed", "--actual", "Allow button is shown",
            "--capture", "--session", "assay-1")
    assert kinds(svc, run.id, 1) == ["page_html", "screenshot"]
    assert "requests" not in fake_cli.read_text()


def test_failing_step_gets_full_failure_evidence(svc, run_cli, fake_cli):
    run = _run(svc)
    out = run_cli("run", "step", run.id, 2, "--status", "assertion_failed", "--actual", "text still shown",
                  "--reason", "prohibition text did not go away", "--capture", "--session", "assay-1")
    assert out["step"]["status"] == "assertion_failed"
    assert kinds(svc, run.id, 2) == ["a11y", "console", "page_html", "screenshot"]


def test_failing_step_keeps_what_could_be_captured(svc, run_cli, fake_cli, monkeypatch):
    run = _run(svc)
    monkeypatch.setenv("FAKE_FAIL", "console")
    out = run_cli("run", "step", run.id, 2, "--status", "blocked", "--reason", "dialog never opened",
                  "--capture", "--session", "assay-1")
    assert out["step"]["status"] == "blocked" and out["not_captured"] == ["console errors"]


def test_passed_step_without_screenshot_is_not_recorded(svc, run_cli, fake_cli, monkeypatch):
    run = _run(svc)
    monkeypatch.setenv("FAKE_FAIL", "screenshot")
    out = run_cli("run", "step", run.id, 1, "--status", "passed", "--actual", "Allow button is shown",
                  "--capture", "--session", "assay-1", ok=False)
    assert "could not take the screenshot" in out["error"]["message"]
    assert not svc.get_run(run.id).steps


def test_capture_needs_a_session_and_skipped_steps_capture_nothing(svc, run_cli, fake_cli):
    run = _run(svc)
    out = run_cli("run", "step", run.id, 1, "--status", "passed", "--actual", "x", "--capture", ok=False)
    assert "--session" in out["error"]["message"]
    out = run_cli("run", "step", run.id, 1, "--status", "skipped", "--reason", "not needed",
                  "--capture", "--session", "assay-1")
    assert out["evidence"] == [] and not fake_cli.exists()


def test_step_capture_fetches_request_details_while_the_browser_still_has_them(svc, run_cli, fake_cli):
    """Bodies are fetched with the step, not at the end of the run: a browser drops a response body once the page has
    moved on. Each request is fetched once."""
    from assay import capture, network
    run = _run(svc)
    run_cli("run", "step", run.id, 1, "--status", "passed", "--actual", "Allow button is shown",
            "--capture", "--session", "assay-1")
    calls = fake_cli.read_text().splitlines()
    net = capture.step_dir(run.id) / "net"
    assert f"-s=assay-1 request 1 --filename {net / '1.txt'}" in calls
    assert f"-s=assay-1 response-body 1 --filename {net / '1.response'}" in calls
    assert not any(" request-body 1 " in c for c in calls)  # a GET sends no body
    run_cli("run", "step", run.id, 2, "--status", "passed", "--actual", "the prohibition text is no longer shown",
            "--capture", "--session", "assay-1")
    (net / "1.txt").write_text("x")  # as the real driver would have written it
    before = len(fake_cli.read_text().splitlines())
    network.fetch_with_cli(net, "assay-1")
    after = fake_cli.read_text().splitlines()[before:]
    assert not any(" request 1 " in c for c in after)  # already fetched with its step
