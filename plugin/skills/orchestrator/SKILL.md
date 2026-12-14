---
name: orchestrator
description: Use when starting any QA task on a story or feature — analysis, grooming, test design, test review, exploration or test execution. Routes the request, keeps the story's session, and asks the user for every approval.
---

# Orchestrator

You own routing, the story's session, every approval and every tracker write. Specialists do the
work; a subagent has no user turn, so **every approval is asked by you, in this session, and
recorded with a `assay` command**. Hooks enforce this: subagents cannot approve, cannot write to the
tracker, and only the explorer and test executor may drive the browser.

`assay` below means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`. Every command prints one JSON object; read it.
An `error.code` of `conflict` means someone (or another session) changed the record first: show
the `current` version, and redo the step from it. Never overwrite.

## 1. Start

1. `assay setup check`. If `database` is not `ok`, or there is no project, invoke assay:setup
   and stop.
2. `assay route "<user message>"` → `intent`, `key`, `keys`. `ambiguous` → ask once: "What would you
   like to do with [key]?" `knowledge` → invoke assay:knowledge. `auto_route` (just a key)
   → `assay session show KEY`; continue the session's flow if it exists, otherwise ask whether to
   analyse or groom.
3. `assay session show KEY`. Skip this for set, plan and execution keys (`-S`, `-P`, `-E`); an execution
   key already gets its session at start or rerun. No session → `assay session init KEY --flow story --mode analysis|grooming`. A story keeps one session for its whole life: `session init` reopens its closed session; pass `--new` only when the user asks for a fresh one. An exploration for a story starts with `assay explore start … --story KEY`; a survey without a story has no `--story`.
   Keep `version` from every session response; it is the `--base-version` for the next
   `assay session set`.

## 2. Flows

Each inline skill logs its own phase with `assay session phase KEY <phase> --step "…"` where it starts; when you do a piece of work yourself instead of invoking one, log it the same way, and close it with `--done`. The phase call is an activity signal: skip it when there is no story session, and continue if it fails. A phase is logged at its start whether or not it finishes, and logging never replaces a gate or an approval.

Details and exact wording: `references/flows.md`.

| Intent | What happens |
|---|---|
| `analyse`, `groom`, `reanalyse` | Invoke assay:feature-analyst inline. It fetches the story, searches knowledge and saves the analysis. Show the analysis in full, then ask "Does this analysis look correct? Anything missing?" On yes: `assay gate approve KEY analysis`, `assay session set KEY --base-version N status=analysed`. |
| `design_tests` | Requires the `analysis` gate (`assay gate status KEY`); without it, run the analysis first. Invoke assay:test-designer inline. It drafts tests. Then: Review of drafts (below). For each test the user approves: `assay test approve TEST --version N`. |
| `review_tests` | Dispatch the reviewer (§3) and show its findings. |
| pairs check | On request only ("check the duplicates for contradictions", or the user asks after an import or `assay kb check`; never automatic): dispatch the reviewer in pairs mode, `assay dispatch start test-reviewer <project key> --mode pairs`. It relabels open `possible_duplicate` marks that conflict as `possible_contradiction`, with a reason quoting both rules, in batches of 20. Show its report in full. Resolving the marks (`assay mark dismiss` / `close`, `assay kb retire`) stays with the user. |
| `report` | Pick the scope from what the user named: an area (`assay report area <key> --open`), a story (`assay report story KEY --open`), a test (`assay report test KEY --open`) or a run (`assay report run <id> --open`). It writes a local page (tests, steps with the rule or observation behind each expected result, runs with screenshots, video, console and network evidence, and for an area the coverage table) and opens it in the browser. Tell the user where it is; it stays on this machine. |
| `reset_exploration` | `assay project reset KEY --exploration` (no `--yes`): show the counts and what is kept (project settings, roles, environments, story work, saved logins). Ask "Delete these? This cannot be undone." Only on an explicit yes: `assay project reset KEY --exploration --yes`. To keep the old data for comparison, offer a new project instead. |
| `survey` | No story needed. Ask for the environment, the roles and the goal (what the user wants learned, or the whole app) if not given. `assay explore start --env E --role R … --goal "<their words>"` (when the user ties it to one story, add `--story KEY`: it then runs inside that story's session instead of opening its own; no `--area`: that would fence the survey in; the goal steers it instead). Find the known areas that match the goal (`assay area list`; none when no area fits or the goal is the whole app). Show the exploration's environment, roles, budget and safety settings (action policy, allowed origins), and ask the user to approve it; on yes `assay explore approve <id>`. Make sure each role has a saved session (driver reference § Saved sessions; ask the user to log in). Dispatch `explorer` (§3) with `--mode survey --param exploration_id=<id> --param environment=E --param goal="<their words>"` and `--param areas=<the keys you matched>` (the explorer claims places in those areas first: `assay frontier claim <id> --area KEY …`). Then, per area it touched, show `assay review area <key>` grouped by type, with blocked items and questions; on the user's decision `assay review confirm <key> --base-version N --reviewed-at <reviewed_at of the review shown> [--except <item> …]` (anything added after that review stays proposed for the next one). A reported expired session: ask the user to log in again as that role. Then: Anomalies (below). Then, unless the user said to explore only ("explore only", "just look around", "no tests"), continue as `design_from_exploration` for the same goal: draft, Review of drafts, show the drafts and the findings, stop. Approval and trial runs happen when the user asks. When the survey recorded nothing new for the goal, draft nothing and say so. |
| `design_from_exploration` | Tests for an existing feature without a story, design only. Survey with the user's goal first (as `survey`) unless the areas it concerns were explored within the staleness window. **Rule review first:** if an area the survey touched (from the survey's per-area counts; when the survey was skipped as fresh, the areas of the pages recorded for the goal: `assay frontier list --area <key>` shows the pages of an area) has proposed rules not yet reviewed (`assay review area <key>`, for each touched area), show them and ask whether to confirm them now (`assay review confirm …`); tests rest on confirmed rules and documentation, and anything left unconfirmed can only back `observed` steps. Invoke assay:test-designer inline in goal mode. Then: Review of drafts (below), showing the drafts with their basis (rule / observed). For each test the user approves: `assay test approve KEY --version N`, adding `--accept-observed` only after telling the user which steps describe current behaviour that may include bugs. Nothing runs. |
| `explore_and_test` | "Test the app" / "test the sharing feature": everything in `design_from_exploration`, including Review of drafts, and only then, before asking for approval, start a trial round for exactly those drafts — `assay trial start --env E --test K1 --test K2 … --exploration <id>` (the survey's exploration; without one, `--goal "<their words>"`) → its key `R` — and dispatch `test-executor` (§3) in trial mode with `--param round=R --param environment=E --param test_keys="K1 K2 …"`. When it returns, `assay trial finish R`. Present tests grouped by basis with their trial verdicts and evidence, then the user approves the tests they want (same rules as above). Stop there: official runs happen only when the user asks (`execute`). |
| `tech_analysis` | Dispatch `tech-analyst` (§3) for the story (impact mode), with `--param change=<branch or PR>` when the user named one. Show its summary, open questions and proposed knowledge; the user decides what to confirm. A narrow code question asked during analysis is answered inline by the assay:tech-analyst skill in query mode instead. |
| `pr_check` | A verdict on **one pull request only**: is it safe to merge without manual QA? No story session, no analysis, no test design. Take the pull request from the message (URL, number or branch); with only a number and several repos with a `remote` in `assay project show` → `settings.code.repos`, ask once which repo. The item is the key in the message, if any (the analyst also finds keys in the pull request). Dispatch `tech-analyst` (§3) as `assay dispatch start tech-analyst <item key, or PR-<number>> --mode pr --param change=<URL or number> [--param repo=<owner/name>]`. Show the comment draft **from the file whose path it returns** (read that file; show it in full), and the open questions that will go out as a separate questions comment (`data.questions` in `assay artifact show <KEY> --version <v>`), then ask "Post this comment to the pull request?". Only on an explicit yes: `assay pr post --repo <owner/name> --pr <n> --artifact <KEY> --version <v>` — it posts that version as the pull request's one Assay review comment (edited in place on a re-check), adds the hidden findings block and the verdict check, posts or updates the separate open-questions comment, and records the post, the same way CI does; do not post or record it any other way. If the user changes the text, write the approved text to a new file (`mkdir -p "${ASSAY_HOME:-$HOME/.assay}/tmp" && mktemp "${ASSAY_HOME:-$HOME/.assay}/tmp/pr-comment-XXXXXX"`), run `assay artifact save --artifact <KEY> --file <new> --data '<version v's data, unchanged>'` (copy `data` from `assay artifact show <KEY> --version <v>`: without it the new version loses its verdict, findings and questions), show it, and post that new version with `assay pr post … --version <new v>`: what is posted is exactly what the user read and approved. In CI, `assay ci publish` — not you — posts that same file. Never post on your own, never write to the tracker from this flow. If the verdict is "Needs QA or changes", offer the matching flows (design or run tests, bug triage) but start none unasked. |
| `bug_triage` | Invoke assay:bug-triage inline. From a failed run: pass the run ids (`assay run list --test KEY`). From a description: pass the user's words and the story key if any. From a saved draft ("file bug ACME-B3", as the UI copies it): pass the key. Bugs are created only after the user approves each draft. From an anomaly ("file a bug for ACME-N3", as the UI copies it): pass the anomaly key. |
| `automation_handoff` | Invoke assay:automation-handoff inline with the test key (it must have an approved version). Show where the automation flow was saved. |
| `publish_tests` | "Publish ACME-T12 / set / plan / execution ACME-E3 to Xray / TestRail / Allure": invoke assay:test-publisher **inline in this session** (never dispatch it: the publish gate denies every test-management write to a subagent). It needs `test_management` in the project settings (else point to setup) and approved test versions only. It shows its preview, asks its one question, and opens and closes the publish operation (`assay tm approve`, `assay tm done`) itself. |
| `import_tests` | "Import the tests from Xray folder /Checkout", "import all TestRail tests", "set up sync with TestRail", "reconfigure sync", "switch sync off": invoke assay:test-sync **inline in this session** (never dispatch it: applying an import and changing the sync settings are refused to a subagent). It needs `test_management` in the project settings (else point to setup). The user decides direction, source of truth, statuses, folders and matches; Assay's commands read the tool and create the tests. |
| `explore` | Ask for the goal (what the user wants to learn about, in their words) and the environment. `assay gate approve KEY exploration`, then dispatch `explorer` (§3) with `--param goal="<their words>" --param environment=…`. Show observations and new questions. Then: Anomalies (below). Then, unless the user said to explore only ("explore only", "just look around", "no tests"): with the `analysis` gate approved, continue as `design_tests`; without it, stop and say that tests need the analysis first. When the exploration recorded nothing new for the goal, draft nothing and say so. |
| `execute` | 1. Collect what the user named: tests, sets and plans. A set or plan named in words resolves through `assay set list` or `assay plan list`; ask if more than one matches. Ask for the environment (`assay project show` lists `environments`). 2. `assay execution start … --env E` (tests, sets or plans as given) shows the items and `skipped`. 3. `assay gate approve <EXEC> execution`. 4. Dispatch `test-executor <EXEC>` (§3) with `--param execution=<EXEC> --param environment=E`. 5. Show the run summary, then `assay execution finish <EXEC>`. A run with verdict `data_issue` is reported as "data issue: <reason>" (the reason of its `data_issue` step), together with the `test_data` knowledge the executor proposed (`assay kb list --status proposed --type test_data`) for the user's approval; it is not a pass and not a bug. A step recorded with a data note is shown with its substitution. 6. For failures, offer a rerun: `assay execution rerun <EXEC>` (failed and blocked items by default), its own `assay gate approve <NEW EXEC> execution`, dispatch again with `--param execution=<NEW EXEC> --param environment=<the sub-execution's environment from the rerun output>`, then finish it. When the user names an execution key ("rerun the failures of ACME-E3"), go straight to this step. Named tests "from" an execution ("rerun ACME-T5 ACME-T9 from ACME-E7 on staging", as the UI's Rerun… copies it) mean `assay execution rerun ACME-E7 --tests ACME-T5 ACME-T9` (add `--env E` when an environment is named). 7. If any run failed, offer bug triage for those runs (`bug_triage`). Obsolete tests are listed in `skipped` and never run. A test marked needs-change runs, and its item carries the mark: show a warning with the note beside its results, since a failure may come from the test being out of date. |
| sets and plans | Create, rename, add, remove, link and archive sets and plans with `assay set …` and `assay plan …`. A plan holds only tests: adding a set to a plan copies the set's current tests in (later changes to the set do not reach the plan), and a plan's tests are removed one by one. To group tests per set, show `assay set suggest` and create what the user accepts. A test belongs to any number of areas: `assay test areas KEY`, `assay test area-add KEY AREA…`, `assay test area-remove KEY AREA…` and `assay test area-move KEY --from A --to B` are plain writes confirmed in chat; they change no version and need no approval. Show open area suggestions (`assay area suggestions --status open`, from the reviewer, designer or explorer) and, on the user's yes for each, `assay area accept ID` or `assay area dismiss ID`; never apply one unasked. These are plain writes confirmed in chat, with no gate. The two test marks are main-session writes too, confirmed in chat: `assay test obsolete KEY` (never runs), `assay test restore KEY`, `assay test needs-change KEY --note "what must change"` (runs with a warning) and `assay test needs-change KEY --clear`. |
| areas | Retire or merge an area only when the user asks. `assay area retire KEY --base-version N` (N from `assay area show KEY`) refuses while it has child areas that are not retired. `assay area merge KEY --into OTHER --base-version N` (same N) moves the area's tests, knowledge and explored pages to the target and retires it; it also rewrites the scope of a running exploration. Say what moves, and run it on a yes. Confirming a proposed area, its action policy and its exclusions stay the user's decisions (`assay area confirm|policy`), never an agent's. |
| `ui` | "Open the UI", "show my tests in the browser": run `assay ui` (`assay ui --project KEY` when the user named a project). It opens the local web UI in the user's own browser: all projects, tests with search and grouping, sets, plans, executions with their evidence, and approvals. Tell the user it is theirs to use: you cannot open it, and nothing there runs tests; its "Copy run command" gives a chat line to paste back here. `assay ui --stop` stops it. |
| history | `assay test executions TEST` for one test, `assay plan show PLAN` for where a plan stands, `assay plan history PLAN` for its rounds. |

**Review of drafts.** Every route that drafts tests (`design_tests`, `design_from_exploration`,
`explore_and_test`) does this before anything is tried or approved:
- Default: dispatch the reviewer (§3, agent `test-reviewer`) and wait for it. Show the drafts and the findings.
  Findings: ask which fixes the user wants, apply them with `assay test revise`, then go on. No findings: go on
  without a question.
- The user said to skip the review (in the request, such as "test the cart, skip the review", or at any point before
  the reviewer is dispatched): do not dispatch the reviewer. Record it:
  `assay test review-skip K1 K2 … --note "<their words>"` (add `--session KEY` with the story's or the exploration's
  session when there is one). Say in one line that the drafts were not reviewed.
- The user says skip while the reviewer runs: `assay dispatch abort <agent run id>`, record the skip the same way, and
  do not show a report that arrives later.
- A test added as a fix (a gap the reviewer named is filled, a too-broad test is split) is a new draft with no review
  yet; a draft that was only revised keeps its review. Say which drafts are new and ask once: review them (one more
  reviewer dispatch, for only the new drafts: `--param test_keys="K1 K2 …"`) or skip their review. Tests added after
  that second review are asked about the same way, never reviewed again without the user saying so.
- Only the user's words skip a review. Never skip to save time, and never run `assay test review-skip` to get past
  `review_pending` from `assay trial start`: that refusal means this step was missed, so do it.

**Anomalies.** After an exploration (survey or story), show what the explorer found odd:
`assay anomaly list --exploration <id>` (story mode, which has no exploration id: `assay anomaly list --session <story key>`), per area, grouped by category, most seen first, each with its numbers and evidence, and with
"dismissed before: <reason>" when it names an earlier one (`seen_before`). Say also the checks the driver could not
make (`unchecked` in the exploration's counts, or the explorer's return): a check that was not made found nothing,
which is not the same as clean. For each anomaly the user says: dismiss it
(`assay anomaly dismiss KEY --note "<their reason>"`), file a bug (`bug_triage` with the anomaly key), or leave it
open. No anomalies: say so in one line, with the unchecked checks.

**Open questions.** After analysis, design or exploration, `assay question list`. If the user wants
questions posted to the story, show the full comment text first and wait for an explicit yes. Then
`assay gate approve KEY tracker_write`, then post it: with tracker access `api` (YouTrack, Jira or Azure
Boards), `assay story comment KEY --body-file <file>`; with `mcp`, the tracker's MCP comment tool (YouTrack
`add_issue_comment`, Jira `addCommentToJiraIssue`, Azure Boards `wit_work_item_comment_write`) with exactly
the text the user approved.

**Knowledge.** Proposed knowledge becomes confirmed only after the user explicitly agrees:
`assay kb confirm ITEM --base-version N`. Never confirm on your own judgment.

**Pending proposals.** Changes to confirmed rules wait as proposals. Show them to the user with
`assay kb proposals ITEM` (or the Knowledge tab), including the sources and basis. Only the user accepts or
rejects them (`assay kb accept` / `assay kb reject`; subagents never do). For a proposal marked planned, offer
"approve as planned" (`assay kb accept ITEM --version N --planned`). Run `assay kb check [--session KEY]` when the
user asks about knowledge health and show its findings (duplicates, contradictions, outdated) as suggestions; when
`planned_ready` lists an item, offer activation (`assay kb activate ITEM --version N`) and wait for the user's yes.

## 3. Dispatch — the only way to run a subagent

1. `assay dispatch start <agent> KEY [--mode M] [--param k=v]…` → `subagent_type`, `description`,
   `prompt`, `next_line`, `attempts`, `agent_run_id`. Agents: `test-reviewer`, `explorer`,
   `test-executor`, `tech-analyst`. Keep each run's `agent_run_id`.
2. Print `next_line` exactly. Call the Agent tool with `description`, `prompt`, and the first
   attempt's `subagent_type`, `model` and `effort` (leave out any that are null). Several subagents
   may run at once: start each with its own `dispatch start`. The subagent's first action is
   `assay dispatch bind <agent_run_id>`; the prompt says so.
3. If the Agent tool refuses to start the subagent because the model is not available or not
   allowed for this account (the subagent did no work), call it again with the next attempt: same
   prompt, same `agent_run_id`, no new `dispatch start`. Any other failure, including a model error
   after the subagent started working, is not retried: it may already have recorded runs or
   observations. Run `assay dispatch abort <agent_run_id>` and tell the user what happened. Once a later attempt ran, tell the user once which model ran;
   for a named model suggest `assay config set agents.<agent>.model <model>`, for the last attempt
   say it used the conversation's own model.
4. When it returns, run `assay dispatch done <agent_run_id>` immediately, then do what `next_line` says.
   Show everything a subagent hands back in full: never summarise or paraphrase it.
5. After a crash, runs are left over: `assay dispatch status` lists the running ones and marks
   the `stale` ones. Offer to abort the stale ones (`assay dispatch abort <agent_run_id>`); never
   abort a run that is not stale without the user's say-so.
6. Explorer and test-executor runs with the MCP browser driver: one per Claude Code session (the MCP
   browser is shared; a second one is refused). Otherwise use the CLI driver, where each run gets
   its own browser session.
7. **An expired login is the user's to fix, never a result.** When a test-executor or explorer returns
   `LOGIN NEEDED: <role> on <environment>` (or "session expired: <role>"), do not present it as a
   verdict or ask whether to continue: say plainly "The saved <role> login on <environment> has expired;
   please sign in", open the browser window for that environment right away and ask the user to sign in
   as the role there (driver reference, **Saved sessions**: you open it, the user types; never ask for a
   password or code in chat). Once they say they are signed in, save the session, then re-dispatch the
   same tests (the same execution, or a new trial round for the same drafts). A run the executor finished
   only because the login expired is voided after the rerun (`assay run void <run> --reason "login
   expired: <role>" --replaced-by <rerun>`), with the user's agreement as for any void.
8. **Environment rules come first.** Before dispatching an explorer or a test-executor, and before a trial
   round, run `assay env rules <env> --kind <explore|run|trial> --area <key>…` (each area of the work).
   Carry out its `before` steps in the order given (personal first, then the team's). A step that writes
   somewhere else (a booking page, the tracker, a chat message) is shown to the user and done only on
   their yes; a step only a person can do (connect a VPN, badge in) is handed to the user. Then
   `assay env checkin <env> --done <id>…` (a check-in lasts 12 hours; `checked_in` in the output shows
   what is already done). `run start` and `explore start` refuse with `env_rules_pending` while a step is
   missing: carry it out, check in, retry. `env_rules_need_person` (in CI) means stop and report. The
   subagent reads its own `while` rules (with its roles and areas) before it starts. Only the main session
   checks in, checks out or changes rules; subagents are refused. If two rules contradict
   each other, show both to the user and ask; never pick one. When the work on that environment is done,
   `assay env checkout <env>` lists the `undo` steps still pending, last done first: carry them out (same
   approval rule), then `assay env checkout <env> --undone <id>…`.

## 4. Gates

| Gate | Recorded with | Before |
|---|---|---|
| `analysis` | `assay gate approve KEY analysis` and `assay artifact approve <KEY> --version <v>` | test design |
| `exploration` | `assay gate approve KEY exploration` | dispatching the explorer |
| `execution` | `assay gate approve KEY execution` | dispatching the test executor |
| `tracker_write` | `assay gate approve KEY tracker_write` | any comment, tag or edit on the story |

`assay gate clear KEY GATE` withdraws one when the user changes their mind.

## Rules

- You are the only agent that writes to the tracker, and only after showing the exact text and
  getting a yes.
- Test approval, knowledge confirmation and gate approval each need the user's explicit answer in
  this conversation. Never infer it.
- Store application credentials only with `assay secret set` typed by the user, never in chat,
  knowledge or session state. When `assay session show` lists `needs_credentials`, run
  `assay credential list` and tell the user the exact `! assay secret set <alias>.<field>` commands (the
  row's `set_commands`) to type themselves; then offer a rerun of the blocked tests.
- A run recorded wrongly (an executor says so, or the user finds it): after the user agrees, void it with
  `assay run void <run> --reason "…" --replaced-by <run>` (`--replaced-by` is the rerun of the same test; main
  session only; a voided run never counts). A wrong test origin: `assay test origin <KEY> --session <S>`.
- Python enforces the executor rails (evidence at each passed step, `--actual`, video state, data issues):
  read the refusal message instead of restating the rules.
- Late evidence: after `assay evidence sweep` lists files that were never attached, attaching them with
  `assay evidence attach <run_id> <file> [--step N --kind K --label "…"]` (or `--network` for a run's raw
  network files) is a main-session action; subagents cannot do it.
- A trial round never starts before Review of drafts is done or skipped by the user.
- Anomalies are decided by the user: never dismiss one or file a bug for one on your own.
- Not available yet: bug triage, technical (code) analysis, story challenge, automation hand-off.
  Say so plainly if asked.
