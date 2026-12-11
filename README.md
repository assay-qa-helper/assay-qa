# Assay

Assay is an AI QA assistant that runs where the tester works. It reads stories from your
tracker, explores your application — including internal and local builds a cloud tool cannot
reach — using your documentation and domain knowledge, designs and executes tests, and keeps
everything it learns in a versioned knowledge base.

- **Knowledge with sources.** Every rule quotes the document, story snapshot, interview answer or
  observation it rests on. Conflicts become open questions instead of guesses.
- **Versioned tests and runs with evidence.** Tests are approved by a person. A run is pinned to the
  exact test version it executed, with a screenshot per step, and for failures the page snapshot,
  console errors, failed network requests and a video with a chapter per step, so a teammate can
  reconstruct any verdict later.
- **Human approvals, enforced.** Hooks stop agents from approving their own work or writing to the
  tracker before you said yes.
- **Your browser, your rules.** Execution uses the Playwright MCP plugin or the Playwright CLI,
  whichever your company approves.
- **Pull requests checked against the item.** "Check PR 45" says whether a change is safe to merge
  without manual QA — criteria, root cause, feature flags, the PR's own tests, likely defects — and
  drafts the verdict as a PR comment for you to post.

## Install

Prerequisites: Claude Code, any Python 3 (Assay's database needs 3.11 or 3.12; when the machine has
neither, setup installs uv and a Python 3.12 inside `~/.assay` by itself, changing nothing else), and
Node.js 20+ for the browser driver.

```
/plugin marketplace add <this repository URL or a local clone>
/plugin install assay@assay
```

Claude Code asks for your tracker (YouTrack or Jira), whether Assay reaches it
with a token or through the tracker's MCP server, its URL and token, your project, your browser
driver (Playwright MCP or Playwright CLI, whichever your company approves) and your test environments.
On the next start Assay installs itself in the background: a private Python environment and a local
PostgreSQL database (`pgserver`) under `~/.assay/`. Run `/assay:setup` to finish anything still
missing, such as the browser driver install; your install answers are kept, so it never asks for them
again, even after a failed first install. If Claude Code already reaches your tracker through its MCP
server (YouTrack's, or the Atlassian plugin for Jira), Assay uses that and needs no token. Change your
answers with `/plugin configure assay@assay`.

Tokens stay on your machine (in `~/.assay/secrets.yml`, mode 0600) and never
enter the chat or the database. To use your own PostgreSQL, enter its URL in the install form
(`postgresql://user:password@host:5432/db`); Assay keeps the password in `secrets.yml`, not in its
settings file. A URL without a password uses `PGPASSWORD` or `~/.pgpass`.

## Your data

Everything Assay keeps lives in `~/.assay` (or the folder in `ASSAY_HOME`): the database (`data/pg`), `config.yml`,
`secrets.yml`, your saved install answers and the evidence files. Uninstalling the plugin never touches it, so
after a reinstall Assay finds your projects, tests and settings and keeps using them. If your new install answers
differ from the saved settings (database, browser driver, tracker URL, type or email, environments, active
project), Assay changes nothing silently: the next session says so, and `/assay:setup` asks whether to keep the
saved settings (`assay setup reuse --keep`) or replace them (`assay setup reuse --replace`, after copying them
to `~/.assay/backups/`). Deleting `~/.assay` deletes all of it; there is no other copy.

Evidence files (screenshots, logs, saved pages, video) are stored in the database itself; `~/.assay/data/evidence`
is only a cache of them, so a remote database serves the same evidence to every machine that uses it. Database
commands (the `use` switch is yours to run, not a helper agent's):

- `assay db status` shows which database Assay uses: local or remote, its address (password never shown), server
  and schema versions, project count and size.
- `assay db use local|remote --url <postgresql://…>|previous` switches databases after checking the target is
  reachable, new enough and not ahead of this Assay. It first copies this machine's cached evidence into the
  database you are leaving. It never moves or merges data and never falls back to the other database; a lost
  connection is an error. `--allow-missing-evidence` switches even when some evidence has no bytes anywhere.
- `assay evidence add <file> --label <text>` stores a file as evidence that belongs to no run (for example an
  explorer's screenshot); link it to a question with `assay question open --evidence`. `--id-only` prints just the
  id, for `E=$(assay evidence add …)`.
- `assay question open … --session <key or story>` places a question asked outside an agent run in that session
  (a subagent's question takes its agent run's session). `assay question link <id> --session <key or story>`
  places an existing question that has no session; a question already in another session is refused.
- `assay evidence sync` copies evidence held only in this machine's cache into the database and lists what is lost.
  `db use remote` runs it for you: the first time, it copies the whole local evidence cache into the database
  you are leaving, which can take a while and needs that much free disk space there (later runs copy only what is new).
- `assay backup --project KEY` (repeatable) or `--all`, with `--out file.assay`, writes whole projects into one
  bundle: their rows, the users they reference (name and email only) and their evidence bytes. A bundle never
  contains secrets (`secrets.yml`, tokens, passwords) or this machine's config; `assay backup` is refused if a stored
  secret value appears in any row. Rows that point outside the chosen projects are left out and counted.
- `assay restore file.assay` loads a bundle into the current database in one transaction, checks row counts and
  every evidence hash, and rolls back on any mismatch. It is refused when a bundled project already exists there.
  To replace one project: `--replace-project KEY --confirm KEY` (the same key twice); other projects are never
  touched. `--dry-run` checks the bundle and the target and changes nothing.
- To move to a shared database: `assay evidence sync`, `assay backup --all --out x.assay`,
  `assay db use remote --url …`, `assay restore x.assay`. `db use`, `backup` and `restore` are for you to run, not a
  helper agent. That path loads one person's whole database into an empty shared one; when two or more people each
  have their own, use the cut-over below.

### Cut-over: several local databases into one shared database (0.6.1)

You and a colleague each used Assay on your own machine and now share one PostgreSQL. Each of you brings your own
projects in, one after the other. Nothing is overwritten and nothing is thrown away: what repeats or disagrees becomes a
mark for you to resolve later.

1. **Safety copy (optional).** `assay backup --all --out mine.assay` while you are still on your own database.
2. **Switch.** `assay db use remote --url postgresql://…` checks the shared database and switches to it. Nothing is
   copied. It prints a report: the projects in the shared database, the projects of the database you left (key, name,
   tests, knowledge), whether your active project exists in the new one (if not, project commands refuse until you run
   `assay project use KEY`), and one suggested dry run per project: onto the project with the same key, else the
   same name, else `--map SRC=new`. The UI shows the same summary the first time it sees the new address.
   `assay db use previous` goes back.
3. **Dry run.** `assay import --from previous --map SHOP=new --dry-run` (`--map SHOP=ACME` brings it into a project that
   exists; several sources can map to one project: `--map A=ACME --map B=ACME`). The preview lists, per kind of row,
   what would be created, what is already there, which areas fold onto the same-key or same-name area (the target's
   name and policy stay), which keys are renumbered, which pairs would be marked, what is left out and every conflict.
   Mapped onto an existing project, the target gets an `import_preview` artifact (the UI shows it as tables) with the
   counts per table and the rows that need a look (conflicts, marks, renumbered keys, left-out rows, appended
   revisions; long lists are cut with an "N more" count) and nothing else is written. With `=new` the project does not
   exist yet, so the preview is only printed and nothing is saved. When the incoming project has the same key as the
   target (`--map SHOP=SHOP`), an old key that is also a live key there (SHOP-T1) is not given an alias: the preview
   lists it ("SHOP-T1 in imported text now means the existing SHOP-T1; the imported item is SHOP-T6").
4. **Import.** The same command without `--dry-run`: one transaction per project, in dependency order. A key that is
   taken is renumbered with an alias, so old keys still work (commands print `OLD is now NEW`, UI pages and text
   links follow them). Rules that repeat, reword or contradict each other all stay, unchanged and still confirmed, and
   are marked `possible_duplicate`. Importing the same bundle again changes nothing. To bring in work done later in
   the same source, reopen it first (`assay db use previous && assay project unarchive SHOP`, then switch back), since
   `--from` refuses an archived project; then `--map SHOP=ACME` brings only what is new. Or use the file route
   described in step 6.
5. **Your local project is archived** right after its own import (note `imported into <address> ACME on <date>`), so
   work continues in the shared database only; `assay db status` lists such projects with their note. Nothing is
   deleted: `assay db use previous` shows them, `assay project unarchive SHOP` undoes it. `--map SHOP=new` is refused
   for a project that was already imported (it names where it went); map it onto that project instead.
6. **A conflict** (the same row changed on both sides, for instance a session) needs a decision, which `--from`
   cannot carry. It refuses and shows the route: `assay db use previous`, `assay backup --project SHOP --out SHOP.assay`,
   `assay db use previous`, then `assay import SHOP.assay --map SHOP=ACME --dry-run`, which lists each conflict with an
   id. Put your choices in `decisions.json` as `{"bundle_sha": "<from the dry run>", "decisions": {"C-1234abcd":
   "keep_target"|"take_incoming"}}` and run the import with `--decisions decisions.json`. Archive the source project
   yourself afterwards (`assay project archive SHOP --note …` on your own database).
7. **Resolve the marks.** `assay mark list` and `assay mark show ID` (or the Knowledge and test pages in the UI):
   `assay mark dismiss ID --note …` when two are not the same (the pair is never marked again, not even by
   `assay kb check`), `assay mark close ID --note …` when you dealt with it, `assay kb retire ITEM --into OTHER --note …` to fold a repeated
   rule into one. `assay kb check` records the same marks for anything the import did not pair.
   On request only ("check the duplicates for contradictions"), an agent reads the open `possible_duplicate` pairs and
   relabels the ones that conflict as `possible_contradiction`, with a reason quoting both rules. It only flags; you decide.

`import` is yours to run, not a helper agent's; an agent may only `--dry-run` it.

## Use

Say what you want with a story key: "analyse ACME-12", "groom ACME-12", "create tests for ACME-12",
"explore the sharing dialog for ACME-12", "run tests ACME-T1 on staging", "impact analysis ACME-12"
(reads your code repositories), "triage the failures of ACME-T3" or "report a bug: …", "automate ACME-T1"
(writes a scenario spec for your automation). "Show the report for the checkout area" opens a local page with the tests, every run's
screenshots, video, console and network evidence, and the coverage table; it never leaves your machine. To teach it the product:
"load docs from <file or folder>" (Markdown, text, CSV, HTML or Word exports), "import the
YouTrack article KB-A-1 and its children", "import our release checklist" (each line becomes a check
that test design covers) or "interview me about sharing". "Are the ACs of ACME-12 met in the branch?"
gives a per-criterion verdict from the code; a report from another tool can be loaded as a lead the
analysts verify.

"Check PR 45" (or a pull-request link) judges **only that pull request**: is it safe to merge without
manual QA? It reads the linked story or bug and everything Assay already knows about it (analysis,
answered questions, knowledge, tests, recorded bugs), assumes criteria where none are written, and
reports each criterion against the code, whether a bug's root cause is healed, whether a feature flag
gates every user-visible change (or that there is none), what the PR's own tests really assert, likely
defects in the diff and regression risk. The verdict — ready, ready with concerns, or needs QA or
changes — comes as a comment draft; it is posted to the PR only on your yes.

Bugs live in Assay from their first draft, next to the runs and tests that found them: "file bug
ACME-B3" shows the draft and, after your yes, files it in the tracker and keeps the issue's key and
link; an issue filed by hand is linked with `assay bug link`, and `assay bug import` picks up the ones
filed before.

The [Acme Notes example](examples/acme-notes/README.md) walks through the whole path, and comes with a
runnable demo app with known bugs and a half-done pull request, plus an answer key for grading Assay.

Group tests into sets (Assay suggests one per area) and plans (for a feature or a release, optionally linked to stories or bugs); "run plan ACME-P1 on staging" starts an execution, "rerun the failures of ACME-E3" a sub-execution, and every test and plan keeps its history.

To see everything in one place, run `assay ui` (or say "open the UI"). It opens a local page in your own browser, served only on `127.0.0.1` and signed in by a one-time link. There you browse all projects and search tests, group them into sets and plans, read each execution's first pass against its final results with screenshots, video, console and network evidence, and approve drafts, confirm knowledge and answer questions. The Knowledge tab lists everything Assay knows (search, type, status, area — including items in no area), each item with its sources, the tests that cite it and its revisions. You can edit knowledge and tests there: your edit is your decision, so it is saved confirmed or approved (or as a draft if you choose), and an approved test version never changes — an edit makes a new one. Trial runs of drafts are grouped into trial rounds under Executions, named after the exploration's goal; the Bugs tab shows drafts and filed bugs, and each run shows its bug as the draft or as a link to the tracker issue. The Areas tab maps the app: a tree of areas with their tests, pages and knowledge, where you file tests into several areas at once (no new version, no approval), rename, move, merge or retire an area, set its exploration safety, and accept the reviewer's area suggestions. The page never runs anything: "Copy run command" gives you the line to paste into Claude Code. `assay ui --stop` stops it.

Without a story: "explore the app" or "learn how sharing works" builds a map of your app (pages, roles,
workflows and business objects, each quoting what was on screen) and opens questions where the app
and your docs disagree; the app is mapped into areas (parts of the app such as Cart or Checkout), and you confirm an area in one review. It can then design tests from what was found ("create tests for the sharing feature" — explore if needed, review the
rules, draft tests, you approve; nothing runs), and "test the sharing feature" goes one step further: it
also trial-runs the drafts and shows the results before you approve. Each expected result says whether
it rests on a documented rule or only describes what the app does today. Official runs happen only when
you ask ("run tests …").

Each helper agent runs on a recommended model (the tech analyst on Opus, the others on Sonnet);
change it per project or for yourself with `agents.<agent>.model`. If your account may not use a
model, Claude Code or Assay falls back to an allowed one. Model choice applies to Claude Code.

Exploration is safe by default: it stays on the app's own address, looks but never deletes, pays,
sends or invites, refuses production unless you open it, and stops after 20 minutes or 40 pages. Each
role logs in once; Assay reuses the saved browser session and never sees the password.

Keeping the data tidy (0.6.0). Project keys are per project and can change: when you follow an old key, commands
still work and print `notices: ["OLD is now NEW"]`. `assay project archive KEY --note "…"` makes a finished project
read-only for everyone (the database refuses writes; only you, not a helper agent, can do it), `assay project unarchive KEY`
undoes it, and `assay project list --archived` shows them (the UI has a "Show archived" toggle). `assay kb retire ITEM
[--into ITEM] --note "…"` takes a knowledge item out of current knowledge (optionally pointing to the item that replaces it);
`assay kb unretire ITEM` brings it back, and tests that cite a retired item show in `assay kb check` as `cites_retired`.
`assay kb check` also marks pairs that look like duplicates (within an area, across areas at a stricter similarity, and
among tests); a mark can say `possible_duplicate` or `possible_contradiction`. `assay mark list|show` review them,
`assay mark dismiss|close|add` are yours to decide (a dismissed pair is never marked again), and helper agents may only
relabel a mark. Knowledge and test reads carry their `open_marks`, and agents mention an unresolved mark when they rely on
the item. In the UI, marked items carry a badge and a side-by-side page offers Dismiss, Close or Retire.

Helper agents can run in parallel, each recorded as its own agent run (`assay dispatch status`); work on a story, bug or exploration is grouped in a session with a key such as `ACME-W1` (`assay session list`).

## PR check in CI

A GitHub Action runs Assay's pull-request check on a pull request and posts the verdict as one comment, which it
edits in place instead of adding a new one. The check is advisory: it never blocks a merge.

The review comment is compact and exception-based: a headline (`✅|⚪|❌ <verdict> — <KEY>`) and one tally line, then
only the problem sections. Everything else sits in a collapsed "Full review"; when all is clear the comment is the
headline and the tally. Open questions go in a separate comment, "Assay — open questions", which is edited in place and
says "✅ All questions answered." when none are left.

```yaml
name: Assay PR check
on:
  pull_request:
    types: [opened, reopened, ready_for_review, synchronize]
  issue_comment:
    types: [created]
  pull_request_review_comment:
    types: [created]
  pull_request_review:
    types: [submitted]
permissions:
  contents: read
  pull-requests: write
  checks: write          # for the "Assay verdict" check
  issues: write          # reactions on conversation comments
jobs:
  assay:
    # A cheap pre-filter only: the action re-checks everything (author, write access, drafts, forks).
    if: >-
      github.event_name == 'pull_request' ||
      ((github.event.comment.user.type || github.event.review.user.type) != 'Bot' &&
       (contains(github.event.comment.body || github.event.review.body, 'assay') ||
        contains(github.event.comment.body || github.event.review.body, '>')))
    # On the job, not the workflow: only runs whose `if` passed enter a group, so an unrelated
    # comment never cancels a running review. Pushes, reviews and other runs get separate groups.
    concurrency:
      group: >-
        assay-pr-check-${{ github.event.pull_request.number || github.event.issue.number }}-${{
        github.event.action == 'synchronize' && 'push' ||
        (github.event_name == 'pull_request' ||
        contains(github.event.comment.body || github.event.review.body, '/assay review') ||
        contains(github.event.comment.body || github.event.review.body, 'assay:')) && 'review' ||
        github.run_id }}
      cancel-in-progress: true
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v5
        with: { fetch-depth: 0 }
      - uses: assay-qa-helper/assay-qa/.github/actions/pr-check@main
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          tracker: youtrack
          tracker-url: https://yourco.youtrack.cloud
          tracker-token: ${{ secrets.TRACKER_TOKEN }}
          project: ACME
          database-url: ${{ secrets.ASSAY_DATABASE_URL }}   # optional
          on-reply: keep                                     # keep | accept | accept-from
```

What triggers what (`assay ci resolve` decides; the job `if` above is only a pre-filter):

| Event | What happens | Cost |
|---|---|---|
| PR opened, reopened or ready for review | full review | one AI run |
| push (`synchronize`) | free "outdated" state: the verdict check turns ⚪ "Outdated — comment /assay review" and the comment gets an "N new commits since" line | none |
| comment `/assay review` | full re-review | one AI run |
| comment containing `assay:` anywhere (case-insensitive) | re-review that takes the comment into account | one AI run |
| comment quoting a line of Assay's review or questions comment | re-review that takes the reply into account | one AI run |

Only commenters with write access trigger a run. Bots, Assay's own comments, pull requests from forks and drafts never
do. A `pull_request` run reviews the merge ref (the caller's checkout); a comment run reviews the pull request head
commit.

The job's `concurrency` group (`<n>` is the pull request number) keeps runs of different kinds apart:

| Group | Runs | A new run in the group |
|---|---|---|
| `assay-pr-check-<n>-push` | pushes (`synchronize`: the free "outdated" update) | cancels the older push run |
| `assay-pr-check-<n>-review` | PR opened, reopened or ready for review; a comment or review containing `/assay review` or `assay:` | cancels the older review |
| `assay-pr-check-<n>-<run id>` | any other run the pre-filter let through (a quote reply, a `>`) | never cancels anything: each has its own group |

What Claude can do in CI: the action's own steps post the comments, the verdict check and the reactions. Assay's hooks
block Assay's posting commands (`assay ci publish`, `assay pr post`, …), `gh` writes and `assay pr discussion` for the
Claude run, but Claude still runs with a write-capable `GH_TOKEN` in its environment, so treat the run as able to make
network calls with it. By default only collaborators' comment text reaches Claude (`discussion-authors`): a comment
from anyone else keeps its header (author, link, untrusted) and its text reads
`[withheld: comment from a non-collaborator]`.

Use one posting identity per PR: the review comment is matched by its author, so a pull request whose review the
workflow posted (`github-actions[bot]`) is not re-posted from a laptop. `assay pr post` refuses with "This pull
request's Assay review is posted by github-actions[bot]; comment /assay review to re-review it there."

Replies can answer earlier findings. The `on-reply` input says whose replies count:

| `on-reply` | Whose replies count |
|---|---|
| `keep` | nobody: the review re-judges every finding on its own |
| `accept` | anyone with write access |
| `accept-from` | only the logins and `team:ORG/SLUG` entries in `accept-from`; a team lookup needs `discussion-token` with `read:org` |

Each finding carries a status, shown in the comment:

| Status | Meaning |
|---|---|
| fixed | the code now handles it |
| resolved by discussion | a trusted reply settled it |
| moved out of scope by discussion | a trusted reply took it out of this pull request |
| answered — kept | answered, but the finding stands |
| disputed | contested in the thread, not settled |
| still open | nothing has changed |
| questions: answered / open | the state of the questions in "Assay — open questions" |

The findings block stores each finding's last status for display only, and "Since the last review" lists only what
changed. Statuses are re-judged on every run from the thread, and trust (who counts) is decided by code, not by Claude.

Only `anthropic-api-key` is required by the action itself. The check also needs `project` and `tracker-url`: without
them the prepare step fails and the comment says the check could not complete. The tracker token (here the
`TRACKER_TOKEN` secret) is needed for API access to the tracker (`tracker-access: api`, the default).
`ASSAY_DATABASE_URL` is optional, and so is the tracker email, which Jira Cloud needs (`tracker-email`).

| Input | Default | Meaning |
|---|---|---|
| `anthropic-api-key` | required | Anthropic API key for the Claude Code run |
| `github-token` | `${{ github.token }}` | reads the pull request and posts the comment; keep the default `GITHUB_TOKEN` or use a bot or GitHub App token (a personal access token works too: the comment is matched by its login) |
| `database-url` | empty | Postgres URL of the shared Assay database; empty means a throwaway database |
| `tracker` | empty | tracker kind, for example `youtrack` or `jira` |
| `tracker-access` | `api` | how Assay reaches the tracker |
| `tracker-url` | empty | tracker base URL; **required for the check to run** |
| `tracker-email` | empty | tracker account email (Jira Cloud) |
| `tracker-token` | empty | tracker API token; needed for API access |
| `project` | empty | Assay project key; **required for the check to run** |
| `max-turns` | `80` | maximum Claude Code turns |
| `assay-ref` | empty | git ref of assay-qa to install instead of the action's own checkout |
| `on-reply` | `keep` | whose replies may answer earlier findings: `keep`, `accept` or `accept-from` |
| `accept-from` | empty | comma-separated logins and `team:ORG/SLUG` entries whose replies count, for `on-reply: accept-from` |
| `discussion-token` | empty | token for reading the PR discussion (team membership needs `read:org`); empty uses `github-token` |
| `discussion-authors` | `collaborators` | whose comment text Claude sees: `collaborators` (owners, members, collaborators; anyone else's text is withheld) or `all` |

When the check cannot use the shared database, the comment starts with **Not knowledge-aware**: the run did not use
approved analyses, product knowledge, Assay tests or recorded bugs, and judged the change against the diff, the code and
the tracker item only. It appears when no database is configured, when the configured one is unreachable, when its
version does not match, or when the project is not in the shared database. An unreachable database is named only by a
short category (`timeout`, `authentication failed`, `connection refused` or `unreachable`); the details, without the
password, are in the job log. A database newer than the plugin is refused with: "The Assay database is at version N;
this Assay knows up to M. Update the plugin: /plugin marketplace update, then /plugin update assay@assay." (the message
also names the running Assay version). In CI the fix is the action ref instead, so the message there ends: "In the
workflow, update the Assay action ref (uses: assay-qa-helper/assay-qa/.github/actions/pr-check@<newer ref>)."

When the check could not complete (no PR check was produced), the comment says so and the job shows the warning
"Assay PR check could not complete"; the job itself stays green.

A pull request gets two checks, each answering its own question:

| Check | Question | Result |
|---|---|---|
| **Assay PR check** (the job) | did the check run? | green whenever it ran, even when it could not complete |
| **Assay verdict** | is the pull request OK? | ✅ "Ready — no QA needed", ⚪ neutral "Ready with concerns", ❌ "Needs QA or changes", ⚪ neutral "Outdated — comment /assay review" after a push; absent when the check could not complete |

Neither blocks a merge: GitHub blocks only on checks a repository marks as required in its branch protection, and
Assay never does. A team that wants "Needs QA or changes" to block can add **Assay verdict** to its required checks.
The verdict check needs `checks: write` in the workflow permissions; without it the comment is still posted and the
job shows the warning "Assay verdict check skipped".

Notes:

- Pin the action to a release tag rather than `@main` once releases exist, so a new Assay version does not reach your
  pull requests unannounced.
- Linux runners only; the action uses GNU `timeout`.
- Keep the `concurrency` block in your workflow, on the job (not at the workflow level): an action cannot set it, and
  it cancels a superseded run of the same kind. A workflow-level block is evaluated before the job `if`, so any
  comment ("LGTM") would cancel a running paid review.
- Pull requests from forks, drafts and events other than the four above are skipped with a notice.
- The action sets up Python and Node, which changes `PATH` for the later steps of the same job.
- Cost in the first measurement: about $1 and 2 minutes per run.

## Status

Stages 1 and 1b (solo, end to end, plus self-exploration), with pull-request checks and bugs — see the [roadmap](ROADMAP.md). Trackers: YouTrack and Jira, each by API token or MCP.
Tests and runs live in Assay's own database; external test-management connectors are planned.

## Develop

```
python3.12 -m venv .venv && .venv/bin/pip install -e './plugin[dev]'
cd plugin && ../.venv/bin/python -m pytest
```

## License

Assay is fair source under the [Functional Source License 1.1, Apache 2.0 future license](LICENSE)
(FSL-1.1-ALv2). You may use, modify and share it, including at work and inside your company, for
any purpose except offering a competing commercial product or service. Each release becomes
available under the Apache License 2.0 two years after it is published. The bundled copy of PyYAML
in `plugin/assay/_vendor/yaml` keeps its own MIT license.
