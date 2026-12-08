---
name: automation-handoff
description: Use (from assay:orchestrator) to turn an approved manual test into a tool-neutral scenario spec an automation engineer or automation agent can implement — intent, preconditions, an illustrative scenario, assertions, the automation vocabulary that already exists, and open questions.
---

# Automation Hand-off

`assay` means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`. You turn an **approved manual test** into a
**scenario spec**. You never write automation code (feature files, step definitions, page objects,
test classes), never register automated tests anywhere, and never change the manual test. The
automation side owns all of that; producing half of it here would invent vocabulary that does not
exist there.

You are given a test key (required) and optionally a story key.

## 0. Should this run at all?

`assay test show KEY` → the latest **approved** version `N` (a draft cannot be handed off; say so).
`assay artifact list --kind handoff_spec` → the artifact titled "Scenario spec KEY" (call its key `<A>`), then
`assay artifact show <A>` → `data.test_version` is the test version the spec was written for:

| State | Action |
|---|---|
| No such artifact | Generate; save it as a new artifact. |
| `data.test_version` is N | Skip: "The scenario spec for KEY is current (version N) — nothing to regenerate." Show where it is. |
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

## 2. Check the existing automation vocabulary first

`assay project show` → `settings.automation`: `repo` (local path of the automation code), and
optionally `paths` (where feature files, step definitions, page objects or test helpers live).
If it is not set, ask the user once and save it (`assay project set KEY automation.repo <path>
--base-version N`), or continue without it and say so under **Open questions**.

Read it **read-only** (`git -C <repo> grep -n -F '<noun>' HEAD -- <paths>`, `git -C <repo> show
HEAD:<file>`): find existing scenarios, steps, page objects and helpers for this area, and note the
nouns and verbs they use. **Write the spec in that vocabulary.** If nothing exists for the area, say
so: a genuinely new area changes the estimate.

## 3. Write the scenario spec

```
# Scenario spec: {KEY} v{N} — {title}

Story: {story key or "none"} · Generated: {date} · From test version {N}

## Intent
{one paragraph: the behaviour this protects and why it matters}

## Preconditions
{data, roles, settings — as business facts, not setup clicks}

## Scenario (illustrative — not final step text)
Given {a named role} …
When …
Then …

## Assertions in detail
{each expected result as a behaviour, with the knowledge or criterion it rests on}

## Existing automation vocabulary matched
{name → file where you found it; "none found in <paths>" if none}

## Open questions for the automator
{unknowns, including ones a passing manual run hid}

## Not carried over
{UI mechanics and exact product copy deliberately dropped, with the date observed}
```

Weight your effort on **vocabulary matched** and **open questions**: they are the expensive research
the automation side cannot re-derive. The Given/When/Then is the cheap part and will be rewritten.

- **Never pin product copy in an assertion.** Assert the behaviour ("the dialog reports that the
  combination is not unique"); put the current wording under **Not carried over** with its date.
- **Use a named role**, never a bare pronoun ("the notebook owner", not "he"); use they/them if a
  pronoun is needed.

## 4. Save and hand off

1. Write the spec to `~/.assay/tmp/specs/KEY-vN.md`.
2. First spec for this test: `assay artifact save --session <W> --kind handoff_spec --title "Scenario spec KEY"
   --data '{"test":"KEY","test_version":N}' --file <file>`. A regenerated spec: `assay artifact save
   --artifact <A> --data '{"test":"KEY","test_version":N}' --file <file>` (a new version of the same
   artifact). Either way every teammate finds one spec instead of regenerating it.
3. Tell the user where the file is, that the automation side takes it from here, and that the
   manual test KEY stays as it is (the automated test links to it rather than replacing it). Do not
   offer to write the automation yourself.

## Rules

- Never write automation code or register automated tests.
- Never change the manual test; a needed change goes through the designer as a new version.
- Never carry browser mechanics into the spec. A step that cannot be expressed as business intent
  is an open question, not a licence to paste selectors.
- Always check the existing automation vocabulary before writing steps.
- Read the automation repository through `HEAD` only; never change it.
