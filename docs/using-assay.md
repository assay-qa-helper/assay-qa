# Using Assay

You talk to Assay in Claude Code, in plain language, usually with a story key. Every decision — knowledge, tests,
bugs, tracker writes, PR comments — waits for your yes.

## Stories

- "analyse ACME-12", "groom ACME-12" — reads the story, checks it against what Assay knows, lists ambiguities and
  risks, and saves an analysis with open questions.
- "create tests for ACME-12" — designs test cases from the analysis and the knowledge base, scoped against existing
  tests; you approve them.
- "explore the sharing dialog for ACME-12" — explores the app around the story.
- "impact analysis ACME-12" — reads your code repositories to say what the change touches.
- "Are the ACs of ACME-12 met in the branch?" — a per-criterion verdict from the code.
- "automate ACME-T1" — writes a tool-neutral scenario spec your automation engineers (or agents) can implement.

## Running tests

- "run tests ACME-T1 on staging" — runs approved tests in the browser. A run is pinned to the exact test version it
  executed, with a screenshot per step, and for failures the page snapshot, console errors, failed network requests
  and a video with a chapter per step.
- Group tests into sets (Assay suggests one per area) and plans (for a feature or a release, optionally linked to
  stories or bugs). "run plan ACME-P1 on staging" starts an execution, "rerun the failures of ACME-E3" a
  sub-execution; every test and plan keeps its history.
- "Show the report for the checkout area" opens a local page with the tests, every run's evidence and the coverage
  table. It never leaves your machine.

## Bugs

"triage the failures of ACME-T3" or "report a bug: …". Bugs live in Assay from their first draft, next to the runs
and tests that found them. "file bug ACME-B3" shows the draft and, after your yes, files it in the tracker and keeps
the issue's key and link. An issue filed by hand is linked with `assay bug link`; `assay bug import` picks up the ones
filed before.

## Pull requests

"Check PR 45" (or a pull-request link) judges only that pull request: is it safe to merge without manual QA? It reads
the linked story or bug and everything Assay already knows about it, reports each criterion against the code, whether
a bug's root cause is healed, whether a feature flag gates every user-visible change, what the PR's own tests really
assert, likely defects in the diff and regression risk. The comment is posted to the PR only on your yes. To run it
automatically on every pull request, see [PR check in CI](pr-check.md).

## Publishing to your test-management tool

Set it up once ("set up Assay", the Test management step): Xray Cloud, TestRail, Allure TestOps, or another tool
through "Other" (you name the tool, setup maps its server and asks for its status names), always through the tool's
MCP server. Which servers are recommended or known: [Integrations](integrations.md#test-management).

- "publish ACME-T1 to Xray", or a set, plan or execution key — publishes approved tests only; a draft is refused.
  A test already published is updated through its saved link, never created twice; a set or plan adds its missing
  tests; an execution becomes one execution in the tool, and a rerun updates the same one.
- Story links: a test is linked to its story when the story is a Jira issue on the same Jira site. For Xray this is an
  issue link of type "Tests" made through the tracker's MCP. Otherwise the preview says why it is not linked.
- Evidence goes only as files the MCP server uploads by path: Assay writes the results file with `assay tm results`,
  and the model never reads or encodes it. A server that cannot upload files gets statuses only, and the preview says
  so. Evidence over the server's size limit is left out and named in the report.
- Nothing is written without your yes: one preview, one question, then one operation that allows the writes for a
  limited time. It runs in the main session; a helper agent cannot publish. `assay tm status` shows an open operation
  and `assay tm done` closes it.
- Default evidence: a passed test sends its final screenshot, a failed one everything (step screenshots, page snapshot,
  console errors, failed requests), and the video goes for failed tests only. Change it with
  `assay project set KEY <path> <value> --base-version N`, where `N` is the `settings_version` that
  `assay project show KEY` reports. The paths and values are `test_management.evidence.passed` (`final`, `steps`,
  `none`), `test_management.evidence.failed` (`full`, `screenshots`, `none`) and `test_management.evidence.video`
  (`failed`, `never`). If your team renamed the result statuses, map them with
  `test_management.statuses.<pass|fail|blocked|data_issue|not_run>`.
- `assay tm links` lists what was published, with the tool key and the test version. `assay tm unlink --tool T
  --kind K --assay KEY` removes a wrong link and its versions (main session only).

## Teaching Assay the product

- "load docs from <file or folder>" — Markdown, text, CSV, HTML or Word exports.
- "import the YouTrack article KB-A-1 and its children" — tracker knowledge-base articles and Confluence pages.
- "import our release checklist" — each line becomes a check that test design covers.
- "interview me about sharing" — focused questions for a product expert.
- A report from another tool can be loaded as a lead the analysts verify.

How this knowledge is kept honest over time: [How knowledge grows](how-knowledge-grows.md).

## Without a story

"explore the app" or "learn how sharing works" builds a map of your app — pages, roles, workflows and business
objects, each quoting what was on screen — and opens questions where the app and your docs disagree. The app is
mapped into areas (parts of the app such as Cart or Checkout), and you confirm an area in one review.

- "create tests for the sharing feature" — explores if needed, reviews the rules, drafts tests for your approval;
  nothing runs.
- "test the sharing feature" — also trial-runs the drafts and shows the results before you approve.

Each expected result says whether it rests on a documented rule or only describes what the app does today. Official
runs happen only when you ask.

Exploration is safe by default: it stays on the app's own address, looks but never deletes, pays, sends or invites,
refuses production unless you open it, and stops after 20 minutes or 40 pages. Each role logs in once; Assay reuses
the saved browser session and never sees the password.

## The local UI

`assay ui` (or "open the UI") opens a local page in your own browser, served only on `127.0.0.1` and signed in by a
one-time link.

- **Browse and organise:** all projects, tests by area with search, sets and plans.
- **Executions:** each execution's first pass against its final results, with screenshots, video, console and network
  evidence. Trial runs of drafts are grouped into trial rounds, named after the exploration's goal.
- **Decide:** approve drafts, confirm knowledge, answer questions.
- **Knowledge:** everything Assay knows (search, type, status, area), each item with its sources, the tests that cite
  it and its revisions. Your edits are your decisions, saved as confirmed or approved (or as a draft); an approved
  test version never changes — an edit makes a new one.
- **Bugs:** drafts and filed bugs; each run shows its bug as the draft or as a link to the tracker issue.
- **Areas:** a tree of areas with their tests, pages and knowledge; file tests into several areas at once, rename,
  move, merge or retire an area, set its exploration safety, accept the reviewer's area suggestions. A name is used
  once among live areas under the same parent: a second area with it is refused, and suggestions that name it (or
  name a new area several times) all land in one area. Duplicates made before this rule: merge them into one.

The page never runs anything: "Copy run command" gives you the line to paste into Claude Code. `assay ui --stop`
stops it.

## Keeping the data tidy

- Project keys are per project and can change; when you follow an old key, commands still work and say
  `OLD is now NEW`.
- `assay project archive KEY --note "…"` makes a finished project read-only for everyone (only you, not a helper
  agent, can do it); `assay project unarchive KEY` undoes it.
- `assay kb retire ITEM [--into ITEM] --note "…"` takes a knowledge item out of current knowledge; `assay kb unretire
  ITEM` brings it back.
- `assay kb check` marks pairs that look like duplicates or contradictions, and tests that cite retired knowledge.
  `assay mark list|show` review them; `assay mark dismiss|close|add` are yours to decide (a dismissed pair is never
  marked again). In the UI, marked items carry a badge and a side-by-side page offers Dismiss, Close or Retire.

## Helper agents and models

Helper agents can run in parallel, each recorded as its own agent run (`assay dispatch status`). Work on a story, bug
or exploration is grouped in a session with a key such as `ACME-W1` (`assay session list`).

Each helper agent runs on a recommended model (the tech analyst on Opus, the others on Sonnet); change it per project
or for yourself with `agents.<agent>.model`. If your account may not use a model, Claude Code or Assay falls back to
an allowed one.

The [Acme Notes example](../examples/acme-notes/README.md) walks through the whole path, with a runnable demo app
with known bugs and a half-done pull request, plus an answer key for grading Assay.

Next: [PR check in CI](pr-check.md) · [Your data](your-data.md)
