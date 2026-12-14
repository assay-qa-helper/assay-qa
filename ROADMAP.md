# Roadmap

Work is delivered in stages, each usable on its own.

| Stage | What it delivers | Status |
|---|---|---|
| 1. Solo, end to end | Local Postgres (`pgserver`), YouTrack and Jira connectors, analysis → test design → approval → browser execution (Playwright MCP or CLI) → run with evidence, knowledge ingest, interview and exploration | Done; Jira by API token as well |
| 1b. Remaining workflow skills and self-exploration | Story challenger, bug triage, tech analyst, automation hand-off (tool-neutral scenario spec); self-exploration, app map, story-less testing with trial runs (drafts are reviewed, or the review skipped by you, before any trial run; an exploration ends in reviewed drafts; the explorer records anomalies — errors, slowness, passive security signs — and the tech analyst reports security and performance risks of a change), saved role sessions, parallel agents and sessions per project | Done; change detection and coverage reports later |
| 1c. Sets, plans and executions | Test sets, plans linked to stories or bugs, executions with reruns, per-test and per-plan history | Done |
| Local web UI | `assay ui`: browse all projects, tests by area with search, sets and plans, execution history and evidence, and approvals; free | Done |
| Phase 5. Evidence in the database, backups | Evidence bytes stored in the database (the disk is only a cache), `assay db status|use` for a local or remote PostgreSQL, `assay backup` / `assay restore` of whole projects into verified `.assay` bundles | Done |
| Apps, machines and desktop | Several apps per project (web and desktop) in one test; browsers on a Playwright server, over CDP or in Docker; Electron and WebView2 apps over CDP; native macOS apps (Peekaboo) and native Windows apps (FlaUI-MCP); environment rules (reserve before use); authenticator (TOTP) logins; Assay itself on Windows | In testing (Windows on real hardware) |
| 2. Team server | Deployable server (Docker Compose), personal tokens and roles, optional "review by someone else", move solo data to a team server | Planned |
| 3. Paid features | Team-server UI and test tracking across testers; cloud-billed agents | Decided after outside teams have used stages 1–2 |

Test-management publishing is available (approved tests and results go to your test-management tool through its MCP server), and existing tests can be imported from Xray Cloud, TestRail and Allure TestOps through the same server, with sync configured per project (automatic sync, the Sync page, and sets and plans follow); confirming more servers and adding other tools come later. Semantic search once an embedding provider is chosen. What Assay works with today: [Integrations](docs/integrations.md).
