# Roadmap

The [core design](docs/superpowers/specs/2026-11-24-assay-core-design.md) describes the whole product. Work is delivered in stages, each usable on its own.

| Stage | What it delivers | Status |
|---|---|---|
| 1. Solo, end to end | Local Postgres (`pgserver`), YouTrack and Jira connectors, analysis → test design → approval → browser execution (Playwright MCP or CLI) → run with evidence, knowledge ingest, interview and exploration | Done — [plan](docs/superpowers/plans/2026-11-24-assay-stage1-solo.md); Jira by API token as well — [plan](docs/superpowers/plans/2026-12-02-assay-jira-api.md) |
| 1b. Remaining workflow skills and self-exploration | Story challenger, bug triage, tech analyst, automation hand-off (tool-neutral scenario spec); self-exploration, app map, story-less testing with trial runs, saved role sessions — [design](docs/superpowers/specs/2026-11-25-assay-exploration-design.md), [plan](docs/superpowers/plans/2026-11-25-assay-stage1b-exploration.md) | Done; change detection and coverage reports later |
| 1c. Sets, plans and executions | Test sets, plans linked to stories or bugs, executions with reruns, per-test and per-plan history — [design](docs/superpowers/specs/2026-12-02-assay-sets-plans-executions-design.md), [plan](docs/superpowers/plans/2026-12-02-assay-sets-plans-executions.md) | Done |
| Local web UI | Browse all projects, tests by area with search, sets and plans, execution history and evidence, and approvals; free — [part 2 of the design](docs/superpowers/specs/2026-12-02-assay-sets-plans-executions-design.md#part-2-decisions-already-taken-for-the-ui-design) | Planned |
| 2. Team server | Deployable server (Docker Compose), personal tokens and roles, optional "review by someone else", move solo data to a team server | Planned |
| 3. Paid features | Team-server UI and test tracking across testers; cloud-billed agents | Decided after outside teams have used stages 1–2 |

Later connectors: Xray, TestRail and other test-management systems. Semantic search once an embedding provider is chosen.
