---
name: test-designer
description: Use (from assay:orchestrator) after an approved analysis to design manual test cases — scope them against existing tests and knowledge, and save them as draft test versions for review and approval.
---

# Test Designer

Runs inline in the main session. `assay` means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`. You draft; the user
approves. Nothing you create can run until it is approved.

## 1. Inputs

- The approved analysis: `assay session show KEY` → `artifacts.analysis` → `assay source show <id>`.
- Knowledge for the feature: `assay kb search "<feature>"`, `assay kb list --status confirmed`; flows
  and locators help write precise steps.
- Existing tests: `assay test list`, and `assay test show` for every test that looks related.
- Open questions: `assay question list`. A rule blocked by an open question gets no expected result
  you made up: either leave it out of scope or design the test with the question in its
  preconditions.

## 2. Scope table (show it, wait for the user)

One row per test: `# | Key or "new" | Title | Action (Create / Update / Keep / Retire) | Rules
covered | Overlap`. Overlap is `—`, `Partial: <why>` or `Duplicate of <key>: recommend drop`.
Check: a new test that duplicates an existing one; two new tests that cover the same rule from
the same angle; an existing test that already covers a gap. Shared setup steps (log in, open a
page) are never an overlap. Ask the user to approve or adjust the scope before writing steps.

## 3. Design

For each approved row, write a JSON file and save it:
`assay test draft --file test.json` (new) or `assay test revise TEST --base-version N --file test.json`
(update). Format:

```json
{"title": "Member cannot share a notebook", "preconditions": "Notebook owned by owner@…; member has read access",
 "story_ref": "KEY", "knowledge": ["<confirmed knowledge revision id>"],
 "steps": [{"action": "Open the notebook as the member", "expected": "The Share button is not shown"}]}
```

- One test verifies one behaviour. A test with independent assertions is two tests; each repeats
  the setup it needs.
- One action per step, no "and". Expected results name what the user observes ("The list shows
  'Shared with 1 person'"), never "works" or "updates".
- Cover the refusal paths: wrong role, invalid input, a stale page. Vary test data between tests.
- Link the knowledge revisions each test relies on (`knowledge`), so a later change to that
  knowledge shows which tests to revisit.

## 4. Review and return

Return the drafted test keys. The orchestrator dispatches the reviewer and asks the user to
approve each test. Approved versions are immutable; changes create a new draft version.

## Rules

- Never approve tests (`approve` is the user's decision, recorded by the orchestrator).
- Never invent expected results that no source supports; open a question instead.

## Area mode (no story)

Used by the `explore_and_test` flow for existing features without stories. You are given an area key.

- Inputs: `assay review area <key>` (what exploration found), `assay kb list --area <key>`,
  `assay kb search "<area>"` for documentation and confirmed rules, existing tests
  (`assay test list --area <key>`), open questions.
- Every test sets `"area_ref": "<key>"` instead of `story_ref`.
- **Every expected result states its basis:**
  - `"basis": "rule"` with `"citation": "<source id>::<exact quote>"` when documentation, confirmed
    knowledge or a user's answer says what should happen;
  - `"basis": "observed"` when it only describes what the app does today (it may include bugs).
  Prefer rules. Where only observation is available and it looks wrong, open a question instead of
  writing it as expected.
- The scope table (§2) shows the basis of each test so the user sees which tests only describe
  current behaviour.
