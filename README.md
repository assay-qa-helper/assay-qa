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

## Install

Prerequisites: Claude Code, Python 3.11 or 3.12 (on macOS: `brew install uv` and setup finds or
installs one), and Node.js 20+ for the browser driver.

```
/plugin marketplace add <this repository URL or a local clone>
/plugin install assay@assay
```

Claude Code asks for your tracker (YouTrack or Jira), whether Assay reaches it
with a token or through the tracker's MCP server, its URL and token, your project, your browser
driver (Playwright MCP or Playwright CLI, whichever your company approves) and your test environments.
On the next start Assay installs itself in the background: a private Python environment and a local
PostgreSQL database (`pgserver`) under `~/.assay/`. Run `/assay:setup` to finish anything still
missing, such as the browser driver install. Change your answers with `/plugin configure assay@assay`.

Tokens stay on your machine (the system keychain and `~/.assay/secrets.yml`, mode 0600) and never
enter the chat or the database. To use your own PostgreSQL, enter its URL in the install form
(`postgresql://user:password@host:5432/db`); Assay keeps the password in `secrets.yml`, not in its
settings file. A URL without a password uses `PGPASSWORD` or `~/.pgpass`.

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
analysts verify. The [Acme Notes example](examples/acme-notes/README.md)
walks through the whole path.

Group tests into sets (Assay suggests one per area) and plans (for a feature or a release, optionally linked to stories or bugs); "run plan ACME-P1 on staging" starts an execution, "rerun the failures of ACME-E3" a sub-execution, and every test and plan keeps its history.

To see everything in one place, run `assay ui` (or say "open the UI"). It opens a local page in your own browser, served only on `127.0.0.1` and signed in by a one-time link. There you browse all projects and search tests, group them into sets and plans, read each execution's first pass against its final results with screenshots, video, console and network evidence, and approve drafts, confirm knowledge and answer questions. The Areas tab maps the app: a tree of areas with their tests, pages and knowledge, where you file tests into several areas at once (no new version, no approval), rename, move, merge or retire an area, set its exploration safety, and accept the reviewer's area suggestions. The page never runs anything: "Copy run command" gives you the line to paste into Claude Code. `assay ui --stop` stops it.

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

## Status

Stages 1 and 1b (solo, end to end, plus self-exploration) — see the [roadmap](ROADMAP.md) and the
[design](docs/superpowers/specs/2026-11-24-assay-core-design.md). Trackers: YouTrack and Jira, each by API token or MCP.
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
