"""An exploration carries the thresholds for "slow" and says, when it finishes, which checks the driver could not
make (console, network, timing), so that silence is not read as "clean"."""
import pytest

from assay.errors import Invalid


@pytest.fixture
def proj(svc):
    return svc.create_project("ACME", "Acme", {"environments": {"staging": "https://app.local"},
                                               "roles": {"member": {}}})


def _exploration(svc):
    return svc.approve_exploration(svc.start_exploration("ACME", "staging", ["member"]).id)


def test_slow_thresholds_default_and_project_overrides(svc, proj):
    assert svc.slow_thresholds("ACME") == {"page_ms": 3000, "action_ms": 2000}
    p = svc.get_project("ACME")
    svc.update_project_settings("ACME", p.settings_version, {**p.settings, "exploration": {"slow_page_ms": 5000}})
    assert svc.slow_thresholds("ACME") == {"page_ms": 5000, "action_ms": 2000}


def test_slow_threshold_setting_is_validated(run_cli):
    run_cli("project", "create", "ACME", "--name", "Acme")
    for bad in ("fast", "0", "50", "2.5", "true"):
        err = run_cli("project", "set", "ACME", "exploration.slow_page_ms", bad, "--base-version", 1, ok=False)["error"]
        assert err["code"] == "invalid" and "whole number" in err["message"], bad
    out = run_cli("project", "set", "ACME", "exploration.slow_action_ms", "1500", "--base-version", 1)
    assert out["project"]["settings"]["exploration"]["slow_action_ms"] == 1500


def test_status_gives_the_thresholds(run_cli, svc, proj):
    e = _exploration(svc)
    assert run_cli("explore", "status", e.id)["slow"] == {"page_ms": 3000, "action_ms": 2000}


def test_finish_records_unchecked_checks(svc, proj):
    e = _exploration(svc)
    with pytest.raises(Invalid, match="console, network, timing"):
        svc.finish_exploration(e.id, {"explored": 1}, unchecked=["cookies"])
    done = svc.finish_exploration(e.id, {"explored": 3, "anomalies": 2}, unchecked=["network", "console", "network"])
    assert done.counts == {"explored": 3, "anomalies": 2, "unchecked": ["console", "network"]}


def test_finish_that_does_not_say_keeps_its_counts_as_given(svc, proj):
    assert svc.finish_exploration(_exploration(svc).id, {"explored": 1}).counts == {"explored": 1}
    assert svc.finish_exploration(_exploration(svc).id, {"explored": 1}, unchecked=[]).counts == {
        "explored": 1, "unchecked": []}


def test_finish_cli(run_cli, svc, proj):
    e = _exploration(svc)
    out = run_cli("explore", "finish", e.id, "--counts", '{"explored": 2}', "--unchecked", "console",
                  "--unchecked", "timing")
    assert out["exploration"]["counts"]["unchecked"] == ["console", "timing"]
