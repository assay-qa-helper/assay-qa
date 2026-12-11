"""PR check skill text: the compact shared comment template, stable finding IDs, statuses and trust from the
discussion, open questions in their own comment."""
import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
TEMPLATE = PLUGIN / "skills" / "tech-analyst" / "templates" / "pr-check.md"

# Visible sections, shown only when they have problems, in this order.
VISIBLE = ["### Since the last review", "### Defects", "### Not verified", "### Regression risk", "### Feature flag",
           "### Root cause", "### Missing tests"]

# Visible sections whose findings are one bold-numbered line each ("**{n}.** …").
NUMBERED = ["### Defects", "### Not verified", "### Regression risk", "### Feature flag", "### Root cause",
            "### Missing tests"]

# Full-review sections listing every finding, one line each.
DETAILS_LISTS = ["#### Acceptance criteria", "#### Tests", "#### Likely defects", "#### Regression risk"]


def _template():
    return TEMPLATE.read_text(encoding="utf-8")


def _comment():
    """The layout itself: the template below its `---` line."""
    return _template().split("\n---\n", 1)[1]


def _skill(name):
    return (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _pr_mode():
    return _skill("tech-analyst").split("## Mode: `pr`", 1)[1].split("## Rules — never break these", 1)[0]


def _section(text, heading):
    """The text from a heading line to the next heading or the Full review block."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == heading)
    end = next((j for j in range(start + 1, len(lines))
                if lines[j].startswith(("## ", "### ", "#### ", "<details>"))), len(lines))
    return "\n".join(lines[start:end])


def _visible_and_details():
    comment = _comment()
    return comment.split("<details><summary>Full review</summary>", 1)


def test_template_headline_and_tally():
    comment = _comment()
    first = comment.strip().splitlines()[0]
    assert first.startswith("## {✅ Ready — no QA needed | ⚪ Ready with concerns | ❌ Needs QA or changes} — ")
    tally = [line for line in comment.strip().splitlines() if line.strip()][1]
    assert "3 of 7 criteria met · 5 defects (4 criteria not met, 1 other) · 7 tests missing" in tally
    assert "only the non-zero parts" in tally and "tested or not" in tally and "recomputes this line" in tally
    assert "all {N} criteria met · no findings" in _template()
    assert "## Assay PR check:" not in _template()


def test_template_has_no_tables():
    comment = _comment()
    assert not [line for line in comment.splitlines() if line.lstrip().startswith("|")]
    assert "**No tables.**" in _template()


def test_template_never_writes_a_hash_before_a_number():
    # GitHub autolinks "#1" to issue 1: only the rule that warns about it may show the pattern
    text = _template()
    rule_start = text.index("- **Never write `#` followed by a number.**")
    rule = text[rule_start:text.index("- **Names, not codes.**")]
    assert "`#`" in rule
    assert not re.search(r"#[0-9n]", text.replace(rule, ""))


def test_template_names_findings_and_numbers_them_in_bold():
    rules = _template().split("\n---\n", 1)[0]
    for name in ("Criterion n", "Defect n", "Risk n", "Flag gap n", "Test n", "Root cause n", "Question n"):
        assert name in rules, name
    assert "never as a Markdown numbered list" in rules
    visible, _ = _visible_and_details()
    for heading in NUMBERED:
        assert "**{n}.**" in _section(visible, heading), heading


def test_template_links_sit_on_words():
    rules = _template().split("\n---\n", 1)[0]
    assert "**Links on words, never bare URLs.**" in rules
    since = _section(_comment(), "### Since the last review")
    assert "[disputed](comment URL) by @login" in since and "[resolved](comment URL) by @login" in since
    assert "{comment link}" not in _comment()


def test_template_visible_sections_in_order():
    visible, _ = _visible_and_details()
    lines = visible.splitlines()
    positions = [lines.index(h) for h in VISIBLE]
    assert positions == sorted(positions)
    assert "Not covered:" not in _template()
    missing = _section(visible, "### Missing tests")
    assert "Up to 5: one line" in missing and "**1.** unpin · **4.** pin limit" in missing
    assert "only `medium` and `high`" in _section(visible, "### Regression risk")
    defects = _section(visible, "### Defects")
    assert "**Criteria not met**" in defects and "**Other**" in defects
    assert "`partial`, `differs` or `not found`" in defects and "never repeated" in defects
    assert "`not code-visible` or `unclear" in _section(visible, "### Not verified")
    assert "### Not met" not in visible


def test_template_omits_empty_sections():
    rules = _template().split("\n---\n", 1)[0]
    assert "only when it has something to report" in rules and "left out" in rules
    assert "none found" not in _comment()


def test_template_full_review_holds_the_rest():
    visible, details = _visible_and_details()
    assert "</details>" in details and "**Item:**" in details
    for heading in DETAILS_LISTS:
        assert heading in details and heading not in visible, heading
    assert "met ones too" in details and "low ones too" in details
    assert details.index("</details>") < details.index("<sub>Assay PR check · base {sha} · head {sha} · {date}</sub>")


def test_template_questions_go_to_their_own_comment():
    text = _template()
    assert "### Questions for the author" not in text and "| ID | Question |" not in text
    assert "{N} open question(s) → see the questions comment below" in text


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


def test_pr_mode_data_has_findings_and_open_questions():
    pr = _pr_mode()
    assert '"findings": [{"id"' in pr
    for key in ('"kind"', '"summary"', '"status"', '"resolution"', '"by"', '"quote"', '"comment_url"'):
        assert key in pr, key
    assert '"questions": [{"id": "Q1", "text"' in pr and '"status": "answered", "answered_by"' in pr
    assert "do not count" in pr


def test_pr_mode_data_saves_the_reviewed_head_sha():
    # `assay pr post` posts against the commit the review analysed, not a head that moved since
    pr = _pr_mode()
    assert '"head_sha": "<the head SHA you reviewed>"' in pr
    assert "`head_sha`: the full head SHA" in pr


def test_pr_mode_questions_are_a_separate_comment():
    pr = _pr_mode()
    assert "separate comment" in pr and "Questions asked last time" in pr and "carry it forward" in pr


def test_since_the_last_review_lists_changed_statuses_only():
    pr, since = (" ".join(t.split()) for t in (_pr_mode(), _section(_comment(), "### Since the last review")))
    assert "whose status now differs from its last status" in pr
    assert "whose status now differs from its last status" in since
    assert "findings new this run are not listed" in pr and "findings new this run are not listed" in since
    assert '`- Defect 2 → [resolved](comment URL) by @login: "{short deciding quote}"`' in since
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
    assert "data.questions" in orch
    assert "assay artifact save --artifact <KEY> --file <new> --data '<version v's data, unchanged>'" in orch
