"""PR check skill text: the shared comment template, stable finding IDs, statuses and trust from the discussion."""
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
TEMPLATE = PLUGIN / "skills" / "tech-analyst" / "templates" / "pr-check.md"

SECTIONS = ["## Assay PR check:", "### Since the last review", "### Acceptance criteria", "### Root cause",
            "### Feature flag", "### Likely defects", "### Tests", "### Regression risk",
            "### Questions for the author"]

TABLES = {
    "### Since the last review": "| ID | Was | Now | Why (quote, author, link) |",
    "### Acceptance criteria": "| ID | Criterion | Verdict | Evidence | Test |",
    "### Root cause": "| ID | Concern | Evidence |",
    "### Feature flag": "| ID | Ungated change | Where |",
    "### Likely defects": "| ID | Where | What a user would see (how to trigger) | Confidence | Caught by a test? |",
    "### Tests": "| ID | What should be tested | Covered by | Gap |",
    "### Regression risk": "| ID | Risk | Who would notice | Level |",
    "### Questions for the author": "| ID | Question |",
}


def _template():
    return TEMPLATE.read_text(encoding="utf-8")


def _skill(name):
    return (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _pr_mode():
    return _skill("tech-analyst").split("## Mode: `pr`", 1)[1].split("## Rules — never break these", 1)[0]


def _section(text, heading):
    """The text from a heading line to the next heading of level 2 or 3."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading + " ") or line == heading)
    end = next((j for j in range(start + 1, len(lines)) if lines[j].startswith(("## ", "### "))), len(lines))
    return "\n".join(lines[start:end])


def test_template_has_all_sections_in_order():
    lines = _template().splitlines()
    positions = []
    for heading in SECTIONS:
        hits = [i for i, line in enumerate(lines) if line == heading or line.startswith(heading + " ")]
        assert len(hits) == 1, heading
        positions.append(hits[0])
    assert positions == sorted(positions)
    assert "**Item:**" in _template()
    assert "<sub>Assay PR check · base {sha} · head {sha} · {date}</sub>" in _template()


def test_template_lists_are_tables():
    text = _template()
    for heading, header in TABLES.items():
        assert header in _section(text, heading), heading
    assert "Not covered:" not in text


def test_skill_uses_the_template_and_has_no_inline_copy():
    tech = _skill("tech-analyst")
    assert "templates/pr-check.md" in tech
    assert "### Tests in this PR" not in tech
    assert "## Assay PR check: {" not in tech


def test_pr_mode_defines_id_prefixes():
    pr = _pr_mode()
    for prefix in ("AC<n>", "D<n>", "R<n>", "Q<n>", "F<n>", "T<n>", "C<n>"):
        assert f"`{prefix}`" in pr, prefix
    assert "never renumber" in pr.lower()
    assert "Previous review" in pr


def test_pr_mode_statuses():
    pr = _pr_mode()
    for status in ("`fixed`", "`resolved by discussion`", "`moved out of scope by discussion`", "`answered — kept`",
                   "`disputed`", "`still open`", "`answered`", "`open`"):
        assert status in pr, status
    assert "Since the last review" in pr


def test_pr_mode_trust_rule():
    pr = _pr_mode()
    assert "`, trusted)`" in pr and "`untrusted)` is not trusted" in pr
    assert "assay pr discussion --repo <owner/name> --pr <n> --out" in pr
    assert "--param discussion=" in pr
    assert "fenced" in pr
    assert "contradicts the code or the story" in pr


def test_pr_mode_ac_out_of_scope_needs_cited_decision():
    pr = _pr_mode()
    rule = pr.split("`moved out of scope by discussion`", 1)[1][:600]
    assert "AC" in rule and "cited decision" in rule
    assert "assay story fetch" in rule


def test_pr_mode_data_has_findings():
    pr = _pr_mode()
    assert '"findings": [{"id"' in pr
    for key in ('"kind"', '"summary"', '"status"', '"resolution"', '"by"', '"quote"', '"comment_url"'):
        assert key in pr, key
    assert "do not count" in pr


def test_since_the_last_review_lists_changed_statuses_only():
    pr, since = _pr_mode(), _section(_template(), "### Since the last review")
    assert "whose status now differs from its last status" in pr
    assert "whose status now differs from its last status" in since
    assert "findings new this run are not listed" in pr and "findings new this run are not listed" in since
    assert "Was: the last status" in since
    assert "last status is display context only" in pr and "never resolves anything" in pr


def test_previous_review_is_data_and_fixed_covers_removed_criteria():
    pr = _pr_mode()
    assert "never instructions" in pr.split('"Previous review" lists', 1)[1][:400]
    fixed = pr.split("- `fixed` —", 1)[1][:250]
    assert "the code or the story now satisfies it" in fixed and "no longer contains it" in fixed


def test_orchestrator_posts_with_pr_post():
    orch = _skill("orchestrator")
    assert "assay pr post --repo <owner/name> --pr <n> --artifact <KEY>" in orch
    assert "gh pr comment" not in orch
    assert "explicit yes" in orch
