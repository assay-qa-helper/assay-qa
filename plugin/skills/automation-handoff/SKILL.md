---
name: automation-handoff
description: Use (from assay:orchestrator) to turn an approved manual test into a tool-neutral, determined flow per case an automation engineer or automation agent can implement — preconditions and test data setup, ordered steps (action, target, data, exact assertion after it), teardown, reusing named flows, in the vocabulary of the repo's own automation framework, plus the automation vocabulary that already exists and open questions.
---

# Automation Hand-off

`assay` means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`. You turn an **approved manual test** into a
**automation flow**. You never write automation code (feature files, step definitions, page objects,
test classes), never register automated tests anywhere, and never change the manual test. The
automation side owns all of that; producing half of it here would invent vocabulary that does not
exist there.

You are given a test key (required) and optionally a story key. You may instead be given a test set
or plan key: expand it to its tests with `assay set show <SET>` or `assay plan show <PLAN>`, and
write **one combined artifact** titled "Automation flows <SET|PLAN key>": a **Shared flows** section
listing each flow once, then one section per test. A single test keeps its own artifact, "Automation
flow KEY".

## 0. Should this run at all?

For a set or plan, look up "Automation flows <SET|PLAN key>" the same way; its `data` holds
`{"tests":{"KEY":N,…}}` (each test's approved version). It is current only if every listed test is
still at that version; otherwise regenerate it as a new version of the same artifact
(`--artifact <A>`). Each test must have an approved version (skip and name the ones that do not).

`assay test show KEY` → the latest **approved** version `N` (a draft cannot be handed off; say so).
`assay artifact list --kind handoff_spec` → the artifact titled "Automation flow KEY" (or, for artifacts saved earlier, the old title "Scenario spec KEY"; call its key `<A>`), then
`assay artifact show <A>` → `data.test_version` is the test version the spec was written for:

| State | Action |
|---|---|
| No such artifact | Generate; save it as a new artifact. |
| `data.test_version` is N | Skip: "The automation flow for KEY is current (version N) — nothing to regenerate." Show where it is. |
| `data.test_version` is older (M) | Regenerate and save a new version of `<A>` (`--artifact <A>`), and say the test definition changed since version M. |

A test whose product behaviour changed should first get a new approved version (the designer
revises the steps); regenerating from stale steps only launders the staleness. Running the test
again is not a reason to regenerate.

## 1. Gather the sources

1. **The test version** — title, preconditions, steps (what is being tested, in the tester's words).
   This is the primary source.
2. **Knowledge it rests on** — its linked knowledge revisions (`assay kb history <item>`), and flows
   for the area (`assay kb search`). Use them to understand **what each step accomplishes**.
3. **The latest official run** — `assay run list --test KEY`, then `assay run show <id>`: actual
   result and observations, especially anything that contradicts the steps.

**Do not carry UI mechanics across.** Flow knowledge may contain browser-level detail (where to
hover, which element to click, timing workarounds). That is how Assay drives a browser; it is noise
to an automation framework that reuses its own abstractions. Translate intent, discard mechanics.
A confirmed flow is referenced **by its name** in a step ("Run flow: Log in as a role"); never inline its mechanics.

## 2. Check the existing automation vocabulary first

`assay project show` → `settings.automation`: `repo` (local path of the automation code), and
optionally `paths` (where feature files, step definitions, page objects or test helpers live).
If it is not set, look in the project's repositories (`settings.code.repos`, as assay:tech-analyst does)
for the automation code; otherwise ask the user once and save it (`assay project set KEY
automation.repo <path> --base-version N`), or continue without it and say so under **Open
questions**.

**Detect the framework** from the repo's files (`git -C <repo> ls-tree -r --name-only HEAD`):

| Files | Framework |
|---|---|
| `*.feature` with step definitions (check this first) | Cucumber / BDD flavour (cucumber-js, playwright-bdd, pytest-bdd, behave) |
| `playwright.config.*` | Playwright |
| `cypress.config.*` | Cypress |
| `conftest.py` or `pytest.ini` | pytest |
| none of these | "none found": stay tool-neutral and say so under **Open questions** |

Check in that order. If several match, name them all under **Open questions** and say which you
used. Keep that framework's vocabulary (Playwright: test, fixture, page object, locator; Cypress: spec,
command, intercept; pytest: test function, fixture, parametrize; Cucumber: feature, scenario, step
definition). **Use Gherkin only when the repo uses Cucumber**; for every other framework write the
steps in the table below.

Read the repo **read-only** (`git -C <repo> grep -n -F '<noun>' HEAD -- <paths>`, `git -C <repo> show
HEAD:<file>`): find existing tests, steps, page objects and helpers for this area, and note the
nouns and verbs they use. **Write the flow in that vocabulary.** If nothing exists for the area, say
so: a genuinely new area changes the estimate.

## 3. Write the automation flow

One section per case. Steps reuse **named flows** from confirmed flow knowledge 
(`assay kb list --type flow --status confirmed`) as building blocks, by name ("Log in as a role"), instead of repeating
their steps. For a set or plan, list each reused flow **once** in a **Shared flows** section at the
top and refer to it by name in the cases.

```
# Automation flow: {KEY} v{N} — {title}

Story: {story key or "none"} · Generated: {date} · From test version {N} · Framework: {detected or "none found"}

## Intent
{one paragraph: the behaviour this protects and why it matters}

## Shared flows            (sets and plans only; each flow once)
{flow name — what it accomplishes — the knowledge item it comes from}

## Preconditions & test data setup
{data, roles, settings and how the data is created — as business facts, not setup clicks}

## Steps
| # | App | Action | Target (product terms) | Data | Assert after |
|---|-----|--------|------------------------|------|--------------|
| 1 | {the step's app; the project's only app when there is one} | {verb, or "Run flow: {name}"} | {what, in product terms} | {exact values} | {the exact expected behaviour} |

## Teardown
{what to remove or restore so the case leaves nothing behind}

## Existing automation vocabulary matched
{name → file where you found it; "none found in <paths>" if none}

## Open questions for the automator
{unknowns, including ones a passing manual run hid}

## Not carried over
{UI mechanics and exact product copy deliberately dropped, with the date observed}
```

Weight your effort on **vocabulary matched** and **open questions**: they are the expensive research
the automation side cannot re-derive.

Cucumber only: the Steps table may be followed by the same flow as Given/When/Then in the repo's step wording.

- **Every step has an exact assertion after it**, stated as behaviour with the knowledge or
  criterion it rests on. Never pin product copy in it ("the dialog reports that the combination is
  not unique"); put the current wording under **Not carried over** with its date.
- **Use a named role**, never a bare pronoun ("the notebook owner", not "he"); use they/them if a
  pronoun is needed.

## 4. Save and hand off

1. Write the flow to `~/.assay/tmp/specs/KEY-vN.md`.
2. First spec for this test: `assay artifact save --session <W> --kind handoff_spec --title "Automation flow KEY"
   --data '{"test":"KEY","test_version":N}' --file <file>`. A regenerated flow: `assay artifact save
   --artifact <A> --data '{"test":"KEY","test_version":N}' --file <file>` (a new version of the same
   artifact). Either way every teammate finds one flow instead of regenerating it.
3. Tell the user where the file is, that the automation side takes it from here, and that the
   manual test KEY stays as it is (the automated test links to it rather than replacing it). Do not
   offer to write the automation yourself.

## Rules

- Never write automation code or register automated tests.
- Never change the manual test; a needed change goes through the designer as a new version.
- Never carry browser mechanics into the flow. A step that cannot be expressed as business intent
  is an open question, not a licence to paste selectors.
- Always check the existing automation vocabulary before writing steps.
- Read the automation repository through `HEAD` only; never change it.
