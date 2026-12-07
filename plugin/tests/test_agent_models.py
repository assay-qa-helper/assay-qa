from pathlib import Path

import pytest

from assay import agent_models as am
from assay.errors import Invalid


@pytest.mark.parametrize("agent,model,effort", [
    ("tech-analyst", "opus", None), ("explorer", "sonnet", "high"),
    ("test-reviewer", "sonnet", None), ("test-executor", "sonnet", "medium")])
def test_defaults(agent, model, effort):
    assert am.defaults(agent) == {"model": model, "effort": effort}


def test_project_overrides_default():
    assert am.resolve("explorer", {"explorer": {"model": "opus"}}, None)["model"] == "opus"


def test_personal_beats_project():
    r = am.resolve("explorer", {"explorer": {"model": "opus"}}, {"explorer": {"model": "haiku"}})
    assert r["model"] == "haiku"


def test_fields_resolve_independently():
    r = am.resolve("explorer", {"explorer": {"model": "opus"}}, {"explorer": {"effort": "low"}})
    assert r == {"model": "opus", "effort": "low"}


@pytest.mark.parametrize("field,value", [("model", "gpt-4"), ("effort", "extreme")])
def test_invalid_value_lists_allowed(field, value):
    with pytest.raises(Invalid) as e:
        am.resolve("explorer", {"explorer": {field: value}}, None)
    allowed = am.MODELS if field == "model" else am.EFFORTS
    assert all(a in str(e.value) for a in allowed)


def test_non_mapping_override_is_invalid():
    with pytest.raises(Invalid, match=r"agents\.explorer\.model"):
        am.resolve("explorer", {"explorer": "opus"}, None)


def test_attempts_for_opus_steps_down_then_session():
    assert am.attempts("tech-analyst", "opus", None) == [
        {"subagent_type": "assay:tech-analyst", "model": "opus", "effort": None},
        {"subagent_type": "assay:tech-analyst", "model": "sonnet", "effort": None},
        {"subagent_type": "general-purpose", "model": None, "effort": None}]


def test_attempts_for_sonnet_ends_with_session():
    assert am.attempts("explorer", "sonnet", "high") == [
        {"subagent_type": "assay:explorer", "model": "sonnet", "effort": "high"},
        {"subagent_type": "general-purpose", "model": None, "effort": "high"}]


def test_attempts_for_fable_steps_through_opus():
    assert [a["model"] for a in am.attempts("tech-analyst", "fable", None)] == ["fable", "opus", "sonnet", None]


def test_attempts_for_haiku_does_not_step_up():
    assert [a["model"] for a in am.attempts("explorer", "haiku", None)] == ["haiku", None]


def test_agents_setting_not_a_mapping_is_invalid():
    with pytest.raises(Invalid, match="agents must be a mapping"):
        am.resolve("explorer", "opus", None)


@pytest.mark.parametrize("agent", ["explorer", "tech-analyst", "test-executor", "test-reviewer"])
def test_every_dispatch_prompt_names_its_skill_first(agent):
    from assay import dispatch

    _, body = dispatch._template(agent)
    first, second = body.split("\n\n", 1)[0], body.split("\n\n", 2)[1]
    assert first.startswith("Your first action, before anything else: run `assay dispatch bind {agent_run_id}`")
    assert second.startswith(f"Invoke the assay:{agent} skill with the Skill tool first")


def test_defaults_do_not_need_the_plugin_folder(monkeypatch):
    """The package is installed as a copy (pip install <plugin>), without plugin/agents beside it."""
    monkeypatch.setattr(am, "AGENTS_DIR", Path("/nonexistent"), raising=False)
    assert am.defaults("explorer") == {"model": "sonnet", "effort": "high"}


@pytest.mark.parametrize("agent", ["explorer", "tech-analyst", "test-executor", "test-reviewer"])
def test_agent_files_match_dispatch_defaults(agent):
    from assay._yaml import yaml

    text = (Path(__file__).resolve().parent.parent / "agents" / f"{agent}.md").read_text(encoding="utf-8")
    meta = yaml.safe_load(text.split("---", 2)[1])
    assert {"model": meta.get("model"), "effort": meta.get("effort")} == am.defaults(agent)
