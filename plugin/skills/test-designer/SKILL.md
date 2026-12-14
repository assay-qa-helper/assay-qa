---
name: test-designer
description: Use (from assay:orchestrator) after an approved analysis to design manual test cases — scope them against existing tests and knowledge, and save them as draft test versions for review and approval.
---

# Test Designer

Runs inline in the main session. `assay` means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`. You draft; the user
approves. Nothing you create can run until it is approved.

## 1. Inputs

First log the phase: `assay session phase KEY test_design --step "drafting tests for the story"` (update `--step` as you move, for example "drafting tests for AC 3"). The phase call is an activity signal: skip it when there is no story session, and continue if it fails.

- The approved analysis: `assay artifact list --session <W> --kind analysis`, then `assay artifact show <KEY>`.
- Knowledge for the feature: `assay kb search "<feature>"`, `assay kb list --status confirmed`; flows
  and locators help write precise steps. The team's checklists (`assay kb list --type check`, also
  `--area <key>`) and user documentation (`--type help_doc`, `--type flow`) come before your own
  ideas of what to check.
- In a story session also run `assay kb list --for-story KEY`: rules approved as planned for that story override
  the current ones, so design against them.
- The tech-analyst's analysis, if one exists (`assay source find --origin code-analysis:KEY`): its
  **Acceptance criteria vs the change** table. A criterion marked `partial`, `not found` or
  `differs` gets a test that targets exactly that gap; `not code-visible` ones are tested in the app
  like any other.
- Existing tests: `assay test list`, and `assay test show` for every test that looks related. A related
  existing test that sits in the wrong area, or none (`assay test areas KEY`), gets
  `assay area suggest KEY <area> --reason "<the step that shows it>"` (or `--new "<name>"`); you only
  suggest, the user applies it. You set areas directly only on drafts you create.
- Tests marked as needing a change: `assay test list --marks needs_change` (filtered to the story, or to the areas you work on). For each
  marked test, explore what changed, draft a revision with `assay test revise` (the mark's note says what
  to look at), and open a question (`assay question open`) for anything unclear. Never approve; the draft
  goes to the user.
- Open questions: `assay question list`. A rule blocked by an open question gets no expected result
  you made up: either leave it out of scope or design the test with the question in its
  preconditions.

## 2. Coverage model first (show it with the scope table)

Before deciding which tests to write, list **everything there is to cover**, then choose tests that
cover it. A test list that is "the rules I happened to think of" is the failure this step prevents.

1. **Inventory.** Every page the feature touches (`assay kb list --type page --area <key>` or the
   pages the story names) and, from each page's `structured.controls`, every control and **every
   option**: each choice in a group, each editable section, each input, toggle, dropdown and switch
   (seller, store, account, language). Add the rules (analysis rules, confirmed knowledge) and the
   roles. If the inventory is missing or thin for a page the feature uses, say so and recommend
   exploring it (`explore <what the user wants to cover>`) instead of guessing what is there.
2. **Team checklists.** Every `check` item that applies to the feature is a row. A confirmed one
   is a `rule` basis (cite its source quote); a proposed one is a lead the user confirms like an
   assumption. A checklist line marked vague gets a row with "needs a concrete expected result"
   until its question is answered.
3. **Domain checklist.** Add what a seasoned tester of this kind of feature always checks, as
   **proposed assumptions** the user confirms: for a checkout, for example — each delivery option and
   slot, delivery instructions, changing the address (and what it changes: fee, availability, time),
   address validation, contact details, each payment method and editing it, promo or voucher codes,
   minimum order value, tips, switching seller or store with a non-empty cart, item availability
   changes, price and total recalculation, refresh and back, a second tab, session expiry. Keep only
   what applies; mark each "assumption — confirm". An assumption the user confirms is saved as an
   interview answer (`assay source add --kind interview_answer`) so a step can cite it as a `rule`;
   an unconfirmed one can only back an `observed` step or stays out of scope.
4. **Techniques per row** — name the one you use:
   - a choice group → one test per option (equivalence classes), plus the default;
   - an input → valid, invalid, empty, boundary (min/max length, format);
   - a change that affects something else (address → fee, seller → cart) → before/after state;
   - a flow with states (cart → checkout → edit → back) → state transitions, including going back;
   - options that interact (delivery option × drop-off × payment) → the combinations that matter
     (pairwise; full decision table only for rules that genuinely combine);
   - each role → what it can and cannot do;
   - error guessing → what typically breaks here (stale totals, lost edits, double submit).
5. **Coverage table** — one row per inventory item, option or rule:
   `# | Page | Control or rule | Option / case | Technique | Test (key or "new: title") | Basis (rule / observed / assumption)`.
   **Every row has a test or a reason** ("out of scope: payment placed — never in exploration",
   "blocked by question Q3"). No silent gaps.
6. Check mechanically: after drafting, `assay coverage area <key>` lists inventoried options no test
   mentions. Each one gets a test or a reason in the table.

## 2b. Scope table (show it, wait for the user)

One row per test: `# | Key or "new" | Title | Action (Create / Update / Keep / Retire) | Rules
covered | Overlap`. Overlap is `—`, `Partial: <why>` or `Duplicate of <key>: recommend drop`.
Check: a new test that duplicates an existing one; two new tests that cover the same rule from
the same angle; an existing test that already covers a gap. Shared setup steps (log in, open a
page) are never an overlap. Show the coverage table and the scope table together. Ask the user to approve or adjust the scope
before writing steps.

## 3. Design

For each approved row, write a JSON file and save it:
`assay test draft --file test.json` (new) or `assay test revise TEST --base-version N --file test.json`
(update). When you were dispatched with an agent run, pass `--agent-run <agent run>` to both: the test then records which session and agent run it came from. Format:

```json
{"title": "Member cannot share a notebook", "preconditions": "Notebook owned by owner@…; member has read access",
 "story_ref": "KEY", "areas": ["<area key>", …], "knowledge": ["<confirmed knowledge revision id>"],
 "steps": [{"action": "Open the notebook as the member", "expected": "The Share button is not shown"}]}
```

- `areas` lists every area the steps touch (it may be empty when none fits yet). It applies to
  `test draft`; a revision (`test revise`) carries none, so when a revised test's areas no longer fit,
  file `assay area suggest` instead.
- One test verifies one behaviour. A test with independent assertions is two tests; each repeats
  the setup it needs.
- A title names the behaviour and, where it matters, the role — never the test data. Not "A notebook olivia
  cannot see shows notebook not found" but "A notebook the user has no access to shows notebook not found": olivia
  is one user of that role, and any other would do. The same goes for record names, ids, addresses and amounts.
  The data a test uses belongs in its preconditions and steps.
- One action per step, no "and". Expected results name what the user observes ("The list shows
  'Shared with 1 person'"), never "works" or "updates".
- Cover the refusal paths: wrong role, invalid input, a stale page. Vary test data between tests.
- Link the knowledge revisions each test relies on (`knowledge`), so a later change to that
  knowledge shows which tests to revisit.

## 4. Review and return

Log `assay session phase KEY test_design --done`.

Return the drafted test keys. The orchestrator dispatches the reviewer and asks the user to
approve each test. Approved versions are immutable; changes create a new draft version.

## Rules

- Never approve tests (`approve` is the user's decision, recorded by the orchestrator).
- Never invent expected results that no source supports; open a question instead.

## Goal mode (no story)

Used by the `explore_and_test` flow for existing features without stories. You are given the user's goal
and the areas the survey touched.

- Inputs: `assay review area <key>` for each touched area (what exploration found),
  `assay kb list --area <key>`, `assay kb search "<goal>"` for documentation and confirmed rules,
  existing tests (`assay test list --area <key>`), open questions.
- Every test drafted with `test draft` sets `"areas": ["<key>", …]` instead of `story_ref`, listing every area its steps touch
  (a checkout test that starts in Cart and pays in Payment lists both), and `"origin": "exploration"` — also
  when no area fits yet (`"areas": []`), so it keeps the exploration run rule and must cite its rules. A test
  of a story may list its areas the same way (no `origin` then).
- **Which app a step acts on:** when `assay app list` shows more than one app, every step names its app
  (`"app": "client"`); a test may cross apps (create in the desktop client, check on the website). With one
  app, leave `app` out.
- **Every expected result states its basis:**
  - `"basis": "rule"` with `"citation": "<source id>::<exact quote>"` when documentation, confirmed
    knowledge or a user's answer says what should happen;
  - `"basis": "observed"` when it only describes what the app does today (it may include bugs).
  Prefer rules. Where only observation is available and it looks wrong, open a question instead of
  writing it as expected.
- The scope table (§2) shows the basis of each test so the user sees which tests only describe
  current behaviour.
