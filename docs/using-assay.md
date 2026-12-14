# Using Assay

You talk to Assay in Claude Code, in plain language, usually with a story key. Every decision — knowledge, tests,
bugs, tracker writes, PR comments — waits for your yes.

Assay runs in Claude Code on macOS, Linux and Windows. On Windows, Claude Code needs Git for Windows, and Assay
installs its own x64 Python 3.12 on the first start (see the setup skill's Windows section).

## Stories

- "analyse ACME-12", "groom ACME-12" — reads the story, checks it against what Assay knows, lists ambiguities and
  risks, and saves an analysis with open questions.
- "create tests for ACME-12" — designs test cases from the analysis and the knowledge base, scoped against existing
  tests; you approve them.
- "explore the sharing dialog for ACME-12" — explores the app around the story, then drafts tests for it and has
  them reviewed when the story's analysis is approved. Say "explore only" to stop after the exploration.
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
- Logins with an authenticator app (2FA codes) run without you, for test accounts: register the account as a
  `login_totp` credential and give Assay its authenticator key once. The key is shown only while 2FA is set up, so
  set it up (again) with Assay watching: `assay secret capture-totp` reads it from the setup page itself (Playwright
  CLI driver) and stores it without showing it; or store it yourself with `! assay secret set <alias>.totp`. Assay
  then types the current code. Whoever holds the key holds the second factor: use it for test accounts only. SMS,
  e-mail or push codes and SSO still need you to sign in once, and the login is saved.

## Apps and machines

A project tests one web app (`web`) unless you add more: `assay app add admin --kind web --base-version N`,
`assay app add client --kind desktop --base-version N` (N from `assay project show`). Each environment then gives every app its address (`assay env app-set dev1 admin --url …`, or
`--build` for a desktop client), and test steps can name the app they act on, so one test can cross from the
desktop client to the website. Where *you* run an app — this computer, a VM, Docker, a remote screen — is your own
setting (`assay machine add`, `assay machine use`), never stored in the project.

With the Playwright CLI driver, Assay reaches each app where you run it: a browser on this computer, a Playwright
server in a VM (`--kind playwright-server --endpoint ws://…`), a browser or app with a debugging port (`--kind cdp
--endpoint http://…:9222`), or a Docker container it starts for you with a Playwright version matching yours
(`--kind docker`). Chromium-based desktop apps — Electron, WebView2 — are driven too (`assay app add client --kind
desktop --driver cdp`, `assay env app-set dev1 client --build /path/to/App.app`): Assay starts them with a debugging
port and gets the same snapshots, screenshots, console and network evidence as for a website. One run can go from
the desktop client to the website. A run says where each app was: its address in that environment (the website's URL,
the client's build), the system when the app ran on the tester's own computer (macOS, Windows, Linux) or else the kind
of machine, and the driver — for example `web: https://staging.acme.test · macOS · Playwright CLI`. The run page, the
report and the Markdown export show it. A machine's own name and address are never recorded.

Native macOS apps are driven through [Peekaboo](https://github.com/openclaw/Peekaboo) (`--driver peekaboo`): Assay
launches the app (or uses it as you left it, and then never quits it), the agent works on its elements by ID with a
fresh look after every action, passwords and authenticator codes are typed by Assay into the focused field, and every
call is pinned to that app's windows. Install Peekaboo, add its MCP server to Claude Code (`claude mcp add peekaboo --
peekaboo mcp`) and grant Accessibility and Screen Recording; `assay setup check` tells you what is missing.

Native Windows apps are driven through [FlaUI-MCP](https://github.com/shanselman/FlaUI-MCP) (`--driver flaui`;
WinPilot.Mcp works the same way), with Assay running on that Windows computer: Assay starts the app (or uses it as
you left it, and then never closes it), the agent works in the app's own window by element refs and checks every
typed value by reading it back, and passwords are set by Assay into the focused field (refused when focus is in any
other app). Add the server to Claude Code with `claude mcp add flaui -- <path>\FlaUI.Mcp.exe`.

## Environment rules

Rules for using an environment — "reserve dev1 on the booking page first", "connect the VPN", "no runs 12:00–13:00"
— are kept by Assay, not left to memory. Team rules live in the project (`assay env rule-add dev1 … --base-version
N`), your own steps only on your machine (`--local`). A rule is `before` (with an optional `undo`) or `while`, and
can be limited to kinds of work (`--kind run|trial|explore`), areas or, for `while` rules, roles.

Before exploring or running on an environment, Assay shows its `before` steps in order — yours first, then the
team's — carries them out with your yes (or hands you the ones only a person can do) and checks in
(`assay env checkin`). A run or exploration is refused until every applicable step is checked in; a check-in lasts
12 hours. When the work is done, `assay env checkout` lists the undo steps, last done first, and the next session
reminds you of any left open. In CI only rules marked `--ci auto` can be carried out; an environment with any other
`before` rule is refused there, naming the rule.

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


## Importing tests from your test-management tool

If your team already keeps tests in Xray, TestRail or Allure TestOps, bring them into Assay instead of starting empty:

- "set up sync with TestRail" — asks once which way things flow (from the tool, to the tool, or both), who is right
  when a test changed on both sides (the tool, Assay, or ask you), and whether background sync is on. You can say
  "reconfigure sync" or "switch sync off" at any time. In this version sync reads from the tool; writing to the tool
  on its own and syncing in the background come later, and your answers are kept for then.
- "import the tests from Xray folder /Checkout" or "import all TestRail tests" — Assay reads the tool and shows a
  plan before anything is created:
  - **Statuses.** You say what each of the tool's statuses means: ready (the test arrives approved), needs work (a
    draft), obsolete (kept, never run) or do not import. A tool without statuses for tests asks one question: all
    ready, or all drafts.
  - **Folders.** You decide per folder whether it becomes an existing area, a new area, or no area; a decision
    covers its subfolders. The tool's folder is kept on every test either way.
  - **Possible matches.** A tool test that looks like a test you already have in Assay is shown next to it; on
    your yes they are linked instead of imported twice.
- Tests arrive word for word: Assay does not reword titles, preconditions or steps. Automated tests (Cucumber,
  Generic) and tests without steps are listed as skipped.
- Importing again creates nothing twice, and an interrupted import continues where it stopped.
- No API token is needed: Assay reads through the MCP server you already set up. Where it can start that server
  itself it reads directly; otherwise Claude makes the read calls and hands the answers over. `assay tm reach` says
  which, and names the server it starts. A server defined in a repository's own `.mcp.json` is started only after
  you approved it in Claude Code. For Xray, links from a test to its story are not imported.
- A test's page shows where it was imported from, the tool's status and folder, and when it was last synced.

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
mapped into areas (parts of the app such as Cart or Checkout), and you confirm an area in one review. An exploration
then goes on to draft tests for what it found and has them reviewed; nothing runs. Say "explore only" (or "just look
around", "no tests") to stop after the exploration.

- "create tests for the sharing feature" — explores if needed, reviews the rules, drafts tests for your approval;
  nothing runs.
- "test the sharing feature" — also trial-runs the drafts and shows the results before you approve.

While it explores, Assay also notes what looks odd, even when the feature works: errors in the console, requests that
fail, pages or actions that are slow (more than 3 s for a page or 2 s for an action by default; set
`exploration.slow_page_ms` and `exploration.slow_action_ms` to change that), signs of a security problem such as a
token in a URL, and other oddities such as figures that disagree between two places. Each is an **anomaly**
(`ACME-N3`) with its evidence, recorded once per cause with a count of how often it was seen. Security is looked at
passively only: Assay never sends attack input or changes a request. After the exploration you go through them and
say "dismiss ACME-N3, it is the test tenant", "file a bug for ACME-N3", or leave one open; the area's page lists
them. When the driver could not read the console or the network (a desktop app, for one), Assay says so instead of
reporting nothing.

Drafts are reviewed before they are tried: you see the reviewer's findings and say which fixes to apply, and only then
does the trial run start. "Skip the review" skips it entirely — the reviewer is not started — and the trial round's
page says which drafts were not reviewed. Assay refuses a trial round for a draft that was neither reviewed nor
skipped by you.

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
