"""Skills and agents must only name commands that exist, and stay vendor-neutral."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
DOCS = sorted([*PLUGIN.glob("skills/**/*.md"), *PLUGIN.glob("agents/*.md")])
SPAN = re.compile(r"```.*?```|`[^`\n]+`", re.S)
QA_CMD = re.compile(r"(?:^|[\s\"'/(])assay\s+([a-z][a-z-]*)(?:\s+([a-z][a-z-]*))?")
DRIVER_REFS = {"driver-mcp.md", "driver-cli.md"}


@pytest.fixture(scope="module")
def commands():
    out = subprocess.run([sys.executable, "-m", "assay", "--help-json"], cwd=PLUGIN, capture_output=True,
                         text=True, check=True).stdout
    return set(json.loads(out)["commands"])


def test_skills_exist():
    names = {p.parent.name for p in PLUGIN.glob("skills/*/SKILL.md")}
    assert {"setup", "orchestrator", "knowledge"} <= names


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(PLUGIN)))
def test_every_qa_command_in_skills_exists(doc, commands):
    text = doc.read_text(encoding="utf-8")
    bad = []
    for span in SPAN.findall(text):
        for group, name in QA_CMD.findall(span):
            if f"{group} {name}" in commands or group in commands:
                continue
            bad.append(f"assay {group} {name}".strip())
    assert not bad, f"unknown assay commands: {sorted(set(bad))}"


@pytest.mark.parametrize("doc", [d for d in DOCS if d.name == "SKILL.md" or d.parent.name == "agents"],
                         ids=lambda p: str(p.relative_to(PLUGIN)))
def test_frontmatter_valid(doc):
    text = doc.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    front = text.split("---", 2)[1]
    name = re.search(r"^name:\s*(\S+)", front, re.M)
    desc = re.search(r"^description:\s*(.+)", front, re.M)
    assert name and desc and desc.group(1).strip()
    expected = doc.parent.name if doc.name == "SKILL.md" else doc.stem
    assert name.group(1) == expected


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(PLUGIN)))
def test_no_vendor_specific_tools_named(doc):
    text = doc.read_text(encoding="utf-8")
    # Jira is reachable through the Atlassian MCP (tracker access mcp); test-management tools are not
    # supported yet, so skills must not tell the agent to use them.
    for word in ("xray", "testrail", "zephyr"):
        assert word not in text.lower(), f"{doc.name} mentions {word}"
    if doc.name not in DRIVER_REFS:
        assert not re.search(r"\bbrowser_(?!driver\b)[a-z_]+\b", text), f"{doc.name} names an MCP browser tool"


def test_driver_references_cover_same_operations():
    refs = PLUGIN / "skills" / "test-executor" / "references"
    headings = {}
    for name in DRIVER_REFS:
        text = (refs / name).read_text(encoding="utf-8")
        headings[name] = [h for h in re.findall(r"^## (.+)$", text, re.M)]
    expected = ["Open", "Resize", "Snapshot", "Act", "Screenshot to evidence", "Video and failure evidence",
                "Saved sessions", "Close"]
    assert headings["driver-mcp.md"] == expected
    assert headings["driver-cli.md"] == expected


def test_browser_skills_exist():
    assert (PLUGIN / "skills" / "explorer" / "SKILL.md").is_file()
    assert (PLUGIN / "skills" / "test-executor" / "SKILL.md").is_file()
    assert (PLUGIN / "agents" / "explorer.md").is_file()


def test_driver_refs_cover_saved_sessions():
    refs = PLUGIN / "skills" / "test-executor" / "references"
    for name in ("driver-cli.md", "driver-mcp.md"):
        text = (refs / name).read_text(encoding="utf-8")
        assert "## Saved sessions" in text, name
        assert "state-path" in text or "one role per exploration" in text, name


def test_no_skill_mentions_single_agent_limit():
    banned = ["One subagent at a time", "Only one browser agent", "the marker stays", "stale marker",
              "share one browser"]
    files = [*PLUGIN.glob("skills/**/*.md"), *PLUGIN.glob("assay/templates/**/*.md"),
             *PLUGIN.glob("agents/*.md")]
    hits = [f"{p.relative_to(PLUGIN)}: {b}" for p in files
            for b in banned if b.lower() in p.read_text(encoding="utf-8").lower()]
    assert not hits, hits


def test_orchestrator_uses_agent_run_id():
    text = (PLUGIN / "skills/orchestrator/SKILL.md").read_text(encoding="utf-8")
    assert "dispatch done <agent_run_id>" in text
    assert "dispatch abort <agent_run_id>" in text


@pytest.mark.parametrize("name", ["explorer", "test-executor", "tech-analyst", "test-reviewer"])
def test_agent_skill_binds_first_and_passes_agent_run(name):
    text = (PLUGIN / f"skills/{name}/SKILL.md").read_text(encoding="utf-8")
    assert "dispatch bind" in text and "--agent-run" in text


def test_cli_driver_session_comes_from_prompt():
    text = (PLUGIN / "skills/test-executor/references/driver-cli.md").read_text(encoding="utf-8")
    assert "browser session" in text and "qa-<run_id>" not in text


@pytest.mark.parametrize("path", sorted((PLUGIN / "assay/templates/dispatch").glob("*.md")), ids=lambda p: p.name)
def test_every_template_starts_with_bind(path):
    text = path.read_text(encoding="utf-8")
    body = text.split("---", 2)[2].strip()
    assert "assay dispatch bind {agent_run_id}" in body.splitlines()[0]


EXECUTOR = PLUGIN / "skills" / "test-executor"


def test_executor_skill_records_steps():
    text = (EXECUTOR / "SKILL.md").read_text(encoding="utf-8")
    assert "assay run step" in text and "--kind page_html" in text
    assert "missing_prerequisite" in text and "--credential" in text


def test_driver_cli_uses_secret_fill():
    text = (EXECUTOR / "references" / "driver-cli.md").read_text(encoding="utf-8")
    assert "assay secret fill" in text and "assay secret env" in text and "outerHTML" in text


def test_driver_mcp_page_html_and_no_secret_fill():
    text = (EXECUTOR / "references" / "driver-mcp.md").read_text(encoding="utf-8")
    assert "outerHTML" in text and "filename" in text
    assert "no `secret fill`" in text and "ask the user to log in" in text


def test_no_skill_writes_or_reads_state_artifacts():
    for doc in [*DOCS, *PLUGIN.glob("assay/templates/**/*.md")]:
        text = doc.read_text(encoding="utf-8")
        assert "artifacts.analysis" not in text, doc.name
        assert not re.search(r"session set[^\n]*artifacts\.", text), doc.name


def _skill(name):
    return (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def test_analyst_saves_artifact():
    text = _skill("feature-analyst")
    assert "assay artifact save --session <W> --kind analysis" in text
    assert "agents.analyst=done" in text
    assert "source add --kind document" not in text


def test_pr_check_records_post():
    tech = _skill("tech-analyst")
    assert "assay artifact save --session <W> --kind pr_check" in tech
    orch = _skill("orchestrator")
    assert "assay artifact posted <KEY> --version <v> --file" in orch
    assert "assay artifact save --artifact <KEY> --file <new>" in orch
    assert "assay artifact approve <KEY> --version <v>" in orch
    assert "--kind handoff_spec" in _skill("automation-handoff")


def test_no_skill_types_secret_values():
    for doc in DOCS:
        text = doc.read_text(encoding="utf-8")
        assert "type the alias's value" not in text, doc.name
        assert not re.search(r"\b(fill|type)\b[^\n]*\"<(password|secret|token)", text, re.I), doc.name


def test_handoff_and_reanalysis_save_new_versions_of_the_same_artifact(run_cli, project, tmp_path):
    """The documented command shapes: step 0 finds the spec through `artifact list --kind handoff_spec` and
    `artifact show` (data.test_version); a regenerated spec and a re-analysis use --artifact."""
    handoff, analyst = _skill("automation-handoff"), _skill("feature-analyst")
    assert "assay artifact list --kind handoff_spec" in handoff and "source find --origin scenario-spec" not in handoff
    assert "--artifact <A>" in handoff and "--artifact <KEY>" in analyst
    s = run_cli("session", "init", "ACME-1", "--project", "ACME", "--flow", "A", "--mode", "analysis")["session"]["key"]
    f1, f2 = tmp_path / "a.md", tmp_path / "b.md"
    f1.write_text("spec one"), f2.write_text("spec two")
    first = run_cli("artifact", "save", "--project", "ACME", "--session", s, "--kind", "handoff_spec",
                    "--title", "Scenario spec ACME-T1", "--data", '{"test":"ACME-T1","test_version":1}',
                    "--file", str(f1))["artifact"]["key"]
    listed = run_cli("artifact", "list", "--project", "ACME", "--kind", "handoff_spec")["artifacts"]
    [found] = [a for a in listed if a["title"] == "Scenario spec ACME-T1"]
    assert found["key"] == first
    assert run_cli("artifact", "show", first)["version"]["data"]["test_version"] == 1
    again = run_cli("artifact", "save", "--project", "ACME", "--artifact", first, "--data", '{"test":"ACME-T1","test_version":2}',
                    "--file", str(f2))
    assert (again["artifact"]["key"], again["version"]) == (first, 2)
    assert len(run_cli("artifact", "list", "--project", "ACME", "--kind", "handoff_spec")["artifacts"]) == 1
