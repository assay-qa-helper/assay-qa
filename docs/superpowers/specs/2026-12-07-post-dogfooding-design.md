# Post-dogfooding improvements: assessment and design

Date: 2026-12-07 · Status: design, nothing implemented · Grounded in `design/automation-intelligence` at adf3ba3

## 0. Summary

Dogfooding Assay on a real project exposed eight gaps: sessions invisible in the UI, one agent at a
time, no per-artifact export, knowledge that does not evolve safely, findings without inline evidence,
credential handling, failures buried in run text, and no path from a local to a shared database.

Most of the foundations already exist. Sessions, knowledge revisions, questions, runs and evidence are
in Postgres. Secrets live in `~/.assay/secrets.yml` (0600) and are resolved by alias. A remote database
works through `database_url`. The work is mostly **one shared core plus several features on top**, not a
rewrite.

**Chosen approach (B):**
1. A versioned `artifacts` store for everything Assay *produces*. `sources` returns to holding only
   outside material.
2. One general `refs` table linking any record to any other, optionally pinned to a version.
3. Sessions become first-class: several per item, a lifecycle status, and links to everything they
   produced. Each agent start is its own `agent_runs` record.
4. Structured step results on runs, with evidence tied to a step number.
5. A versioned, project-scoped **Assay bundle** (logical export) drives backup, restore, Markdown export
   and later merge. It never contains secrets.

Approaches considered:
- **A. Extend in place.** Artifacts stay in `sources`, plus per-pair link tables. Rejected: Assay's own
  conclusions stay citable as outside evidence, which is the "agent conclusion becomes confirmed rule"
  problem. Link tables also multiply with every new kind of reference.
- **C. Event-sourced rewrite.** Rejected: it means rewriting most services, and nothing concrete needs it.

Decided in conversation:
- sessions visible and actionable in the UI, so others can answer and approve
- same-agent parallelism allowed, even on the same item
- run detail opens as its own page in a new tab
- screenshots in a carousel with the step below
- page HTML per step, opened separately

---

## 1. What exists today

| Area | Today | Where |
|---|---|---|
| Sessions | `sessions` table: one row per `story_key`, **globally `UNIQUE`** (not per project). `state` jsonb with `flow`, `mode`, `status`, `agents`, `artifacts`. Optimistic `version`. Gates in `gate_approvals`. No UI page. | `0001_core.sql`, `service/sessions.py`, `cli/session.py` |
| Session artifacts | The analyst writes Markdown to `~/.assay/tmp`, saves it as `sources(kind='document')`, and records `artifacts.analysis=<source id>` in session state. PR-check drafts and hand-off specs **stay only in `~/.assay/tmp`**. Review findings and test-design notes are not persisted as documents. | `feature-analyst`, `tech-analyst`, `automation-handoff` skills |
| Running agents | One file, `~/.assay/state/active-agent.json`. `dispatch.build` **refuses any second dispatch**. Hooks fall back to it to pick a profile and to find the issue key. | `dispatch.py`, `hooks.py` (`resolve_profile`, `pre_tool_use`) |
| Knowledge | `knowledge_items` + append-only `knowledge_revisions` (`proposed/confirmed/disputed`), citations to `sources`. **A content change by anyone creates a new latest revision with status `proposed`**. "Current" = latest revision, so an agent's edit displaces a confirmed rule from the current view. Confirming is main-session only (`gates.yml` `approve`). | `service/knowledge.py`, `policy/gates.yml` |
| Questions | `questions` (project, open/resolved, may resolve into a knowledge revision). `question_links` only to sources and knowledge items. No session, test or run link. The Approvals page lists open questions read-only. | `0001`, `service/questions.py`, `pages-approvals.mjs` |
| Tests | `test_versions.steps` jsonb; steps carry `basis` (`rule`/`observed`). `test_version_knowledge` pins rule revisions. | `models.py`, `0001` |
| Runs | One `verdict` plus free-text `actual` and `observations` (list of strings). Kinds `official`/`trial`. Verdicts `pass/fail/blocked` and `runnable/mismatch/not_runnable`. **No per-step results.** | `service/runs.py`, `test-executor` skill |
| Evidence | Content-addressed files under `~/.assay/data/evidence`. The row stores an **absolute local path**. Step tie is only the label text (`"step 3: share dialog"`). The accessibility snapshot (`.yml`) is captured, the HTML is not. | `runs.add_evidence`, `driver-*.md` |
| Redaction | Network captures redacted (headers, body fields, URL params) before attaching. | `network.py` |
| Secrets | `secrets.yml` 0600, alias → value, env override `ASSAY_SECRET_<ALIAS>`. DB password moved there automatically. Subagents cannot read it (hooks). Saved browser logins in `state/browser`, never in the DB. **No alias metadata in the DB**; app credentials are named only in skill prose. | `config.py`, `browser_state.py`, `hooks.py` |
| Database | Local `pgserver` or any Postgres via `database_url`. Numbered migrations under an advisory lock. UUID primary keys everywhere. Human keys (`tests.key`, `executions.key`, `bugs.key`, `areas.key`) are **globally unique** with a per-project `seq`. | `storage/db.py`, `storage/migrate.py` |
| Export | Static HTML report per area/story/test/run (escaped, no scripts). No Markdown, no backup. | `report.py` |
| UI | Local server, cookie session (HttpOnly, SameSite=Strict), writes need same Origin + `X-Assay: 1`. Writes exist only for areas. Runs open in place inside the executions page. | `ui/server.py`, `ui/api.py`, `pages-executions.mjs` |

## 2. Gaps and conflicts

1. **Global `UNIQUE(story_key)` on sessions.** Two projects with the same story key collide. A story
   can never have a second session (re-analysis, a later PR check). Work without a story (PR check,
   exploration) has no session.
2. **The single running-agent file** blocks the PR-check + exploration case that came up in
   dogfooding. It is also a leakage risk: a hook falling back to "whatever is running" can apply the
   wrong agent's rules or issue key.
3. **Assay's outputs live in `sources`.** They are citable as evidence for knowledge, so an agent's
   analysis can be the only "source" of a rule.
4. **Agent edits displace confirmed knowledge** (latest-revision-wins, §1). This violates
   "unverified conclusions must not silently overwrite confirmed rules".
5. **No session or provenance on questions, knowledge revisions or runs.** A session cannot list
   "its" questions. A rule cannot say which session produced it.
6. **Run failures are prose.** There is no structured expected/actual per step and no failure
   category. Evidence is tied to a step only by its label.
7. **Evidence paths are local and absolute.** With a remote database, teammates see rows whose files
   are on someone else's disk. Backup must carry the files.
8. **Globally unique human keys** (`NOTES-T12`) will collide when two local databases of the same
   project are merged.

## 3. Data scopes

Every change below respects three scopes:

| Scope | Lives in | Examples | Travels in bundle? |
|---|---|---|---|
| Project-shared | Database | tests, knowledge, areas, questions, sessions, artifacts, runs, evidence, credential **aliases** | yes |
| Session | Database, keyed by `session_id` | agent runs, artifacts, the session's questions/proposals | yes |
| User-local | `~/.assay` (outside any repo) | `config.yml`, `secrets.yml`, saved browser logins, `tmp/`, local evidence cache | **never** |

## 4. Core model (Phase 1)

### 4.1 Sessions

```sql
ALTER TABLE sessions
  ADD COLUMN key text,                       -- S-<seq>, unique per project (see §4.6)
  ADD COLUMN seq integer,
  ADD COLUMN subject_kind text NOT NULL DEFAULT 'story'
       CHECK (subject_kind IN ('story','pr','exploration','bug','adhoc')),
  ADD COLUMN subject_ref text,               -- story key, owner/name#n, exploration id, bug key
  ADD COLUMN title text,
  ADD COLUMN lifecycle text NOT NULL DEFAULT 'open' CHECK (lifecycle IN ('open','closed','cancelled')),
  ADD COLUMN closed_at timestamptz,
  ADD COLUMN created_by uuid REFERENCES users(id);
-- backfill: subject_ref = story_key, key/seq per project in created_at order, created_by = updated_by
ALTER TABLE sessions DROP CONSTRAINT sessions_story_key_key;
CREATE UNIQUE INDEX sessions_project_key ON sessions (project_id, key);
CREATE INDEX sessions_subject ON sessions (project_id, subject_kind, subject_ref);
```

- `story_key` is kept (equal to `subject_ref` for stories) so existing skills keep working.
- **Several sessions per subject.** `assay session init KEY` returns the newest *open* session for
  that subject in the given project, or creates one (today's behaviour). `--new` always creates one.
- **Ambiguity:** CLI commands taking a story key resolve to the newest open session. They also accept
  `S-n` to pick a specific one. The dispatch prompt always carries the session key, so agents never
  guess.
- `state` jsonb stays for flow/mode bookkeeping. `state.artifacts` keeps working as a read-compat view
  but is no longer written. Artifacts are found through `artifacts.session_id`.
- **Displayed status** (computed, never stored, so it cannot go stale):
  - `Cancelled`: lifecycle is `cancelled`
  - `Done`: lifecycle is `closed`
  - `Running`: any `agent_runs` row with `running`
  - `Waiting`: open questions linked to the session, pending knowledge proposals, or unapproved
    required gates
  - `Ongoing`: otherwise
- Closing or cancelling is an explicit action (CLI + UI, main session/user only). Cancel marks running
  agent runs `aborted`. Nothing is deleted.

### 4.2 Agent runs (replaces the running-agent file)

```sql
CREATE TABLE agent_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  session_id uuid REFERENCES sessions(id),       -- null only for agents with no session (setup)
  agent text NOT NULL, mode text, item text NOT NULL,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','aborted','failed')),
  claude_agent_id text,                          -- bound on the agent's first tool call
  host text NOT NULL,                            -- machine that started it (for "stale" and multi-user)
  started_by uuid NOT NULL REFERENCES users(id),
  started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, note text
);
CREATE UNIQUE INDEX agent_runs_claude ON agent_runs (claude_agent_id) WHERE claude_agent_id IS NOT NULL;
```

- `assay dispatch start` inserts a row, never refuses for concurrency, and returns `agent_run_id`. The
  prompt template gets a line `- agent run: <id>`.
- **Binding (explicit, never guessed).** Each dispatch prompt starts with the instruction "First run
  `assay dispatch bind <agent_run_id>`". The hook sees that Bash call with Claude's `agent_id` and
  binds the row, refusing a row that is already bound or not `running`. Until a subagent is bound,
  the hook denies every tool except that one command, with a message naming it.
  - Explicit binding is needed because today's fallback attempt dispatches as `general-purpose`
    (`agent_models.attempts`), and `test-executor` is not in `REGISTERED_AGENTS`. Neither can be
    identified by `agent_type`, which is why the marker file exists.
  - Registered agent types are still checked against the row's `agent` at bind time, as a
    consistency check.
- Hooks read profile and issue key from **the bound row only**. `subagent-unknown` stays the fallback.
- `assay dispatch done|abort <agent_run_id>` closes that one row. The old `done <agent> <key>` form
  resolves to the single matching running row and errors if there are several.
- **Stale.** A `running` row older than 6 h (configurable) shows as `Stale` in the UI with a Close
  action. Nothing is auto-deleted.
- **Browser.** Each browser-using agent run gets the CLI session name `assay-<agent_run_id[:8]>`. With
  the MCP driver, dispatch refuses a second concurrent browser agent in the same Claude session (same
  `session_id` from the hook payload) and says to switch to the CLI driver.
- Migration removes `active-agent.json` on first start. A marker younger than 6 h becomes a `running`
  row with no session.

### 4.3 Artifacts

```sql
CREATE TABLE artifacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  session_id uuid REFERENCES sessions(id),
  kind text NOT NULL CHECK (kind IN ('analysis','grooming','test_design','review','coverage',
                                     'pr_check','handoff_spec','execution_report','exploration_report','note')),
  key text NOT NULL, seq integer NOT NULL,           -- A-<seq>, unique per project
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, seq)
);
CREATE TABLE artifact_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  artifact_id uuid NOT NULL REFERENCES artifacts(id),
  version integer NOT NULL,
  title text NOT NULL,
  body_md text NOT NULL,                             -- the human document
  data jsonb NOT NULL DEFAULT '{}'::jsonb,           -- structured parts: rules, findings, rows, verdict
  status text NOT NULL CHECK (status IN ('draft','approved','superseded')),
  author_id uuid NOT NULL REFERENCES users(id),
  agent_run_id uuid REFERENCES agent_runs(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (artifact_id, version)
);
```

- CLI: `assay artifact save --session S-n --kind analysis --title … --file x.md [--data x.json]` returns
  the id and version. Then `artifact show|history|approve|export`. `approve` is main-only, added to the
  `approve` pattern in `gates.yml`.
- Skills switch from `source add --kind document` + `session set artifacts.analysis=` to
  `artifact save`. PR-check drafts and hand-off specs are saved as artifacts too. The file the user
  read and approved is still what gets posted (unchanged guarantee), and its artifact version is
  recorded on the post.
- **Migration.** For each session with `state.artifacts.analysis = <source id>`, create an `analysis`
  artifact whose v1 copies the source content and gets a `refs` row `derived_from → source`. The
  source stays (knowledge may cite it). From then on, artifacts are **not** citable by
  `knowledge cite`. Citations must point to outside sources, test runs or user answers (§5).

### 4.4 References

```sql
CREATE TABLE refs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  from_kind text NOT NULL, from_id uuid NOT NULL, from_version integer,
  rel text NOT NULL CHECK (rel IN ('about','evidence','contradicts','verifies','derived_from',
                                   'produced_by','duplicates','supersedes')),
  to_kind text NOT NULL, to_id uuid NOT NULL, to_version integer,   -- version pins history where it matters
  to_step integer,                                                  -- run/test step, when the target is a step
  note text,
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX refs_from ON refs (from_kind, from_id);
CREATE INDEX refs_to   ON refs (to_kind, to_id);
```

- Kinds: `session, artifact, question, knowledge, source, test, run, execution, bug, area`.
  - Ids are the entity's stable id (`knowledge_items.id`, `tests.id`, `artifacts.id`).
  - `*_version` pins the revision, test version or artifact version.
- No FK on polymorphic columns. The service validates that the target exists in the same project on
  insert. A nightly-free `assay doctor refs` lists dangling rows.
- Existing link tables (`question_links`, `bug_runs`, `bug_tests`, `test_version_knowledge`,
  `citations`) **stay as they are**. They are read through a `refs_all` view that unions them, so the
  UI and export have one place to read from. No data is moved.
- Writers: `question open --ref kind:id[@v][#step]` (repeatable), `artifact save --ref …`,
  `knowledge propose --ref …`, `run finish` (step results reference rules, §6).

### 4.5 Session provenance on existing records

Add a nullable `session_id` and `agent_run_id` to `questions`, `knowledge_revisions`, `sources`,
`runs`, `bugs`. Set them from the `--agent-run` context when present. Old rows stay null and show as
"before sessions".

### 4.6 Identifiers for future merge

- New tables use per-project `UNIQUE (project_id, seq)` and **no** global `UNIQUE(key)`.
- Existing global key uniqueness is relaxed to per-project in Phase 6, not before. CLI lookups by key
  already resolve within the active project.
- `projects` gains `uid uuid NOT NULL DEFAULT gen_random_uuid()`, a stable identity that survives a
  key rename and is used to match projects across databases.

## 5. Knowledge evolution (Phase 4)

**What a claim is based on.** Add `basis` to `knowledge_revisions`, with values `documented`,
`answered`, `observed` or `inferred`. Backfill:
- confirmed revisions → `documented`
- proposed revisions with a source of kind `observation` → `observed`
- other proposed revisions → `inferred`

UI labels, derived:

| Label | Rule |
|---|---|
| Confirmed | status `confirmed` |
| Assumption | status `proposed`, basis `inferred` |
| Observation | status `proposed`, basis `observed` |
| Disputed | status `disputed` |
| Unresolved | an open question has a `refs(about)` to the item |

**Confirmed rules are never displaced.**
- Schema: `ALTER TABLE knowledge_revisions ADD COLUMN basis text, ADD COLUMN pending boolean NOT NULL
  DEFAULT false, ADD COLUMN decided_by uuid REFERENCES users(id), ADD COLUMN decided_at timestamptz,
  ADD COLUMN decision_note text`.
- `revise_knowledge` on an item whose current revision is `confirmed`, called by anyone except the
  main session confirming, writes the new revision as a **pending proposal**: `status='proposed'`
  plus `pending=true`.
- "Current" becomes *the latest confirmed revision if any, else the latest revision*. Pending
  proposals show beside it as "Proposed change from S-n (agent X)" with a diff and Accept / Reject.
- Accept writes a confirmed revision that supersedes both. Reject marks the proposal `disputed`, with
  a reason. Both are main/user-only actions (CLI + UI) and are recorded with actor and time.
- Agents that detect a conflict open a question with `refs(contradicts)` to the rule and
  `refs(evidence)` to the run step, test or source. They do not revise the rule.

**Creating and updating from session work.**
- Agents propose knowledge with `--session` / `--agent-run` provenance and `refs(derived_from)` to the
  artifact. Citations must quote outside sources, user answers (`interview_answer`) or run evidence.
- The Knowledge tab gets "From sessions": proposals grouped by session, so a reviewer can batch-confirm.

**Detection** (`assay kb check`, also run by the analyst at the end of a session):
- **Duplicates.** Same type and area, Postgres full-text similarity above a threshold on title + body
  (`ts_rank` on the existing `tsv`; trigram if `pg_trgm` is available). These are suggestions, never
  merges.
- **Contradictions.** Flagged only by evidence: a rule `verifies`-linked to a test whose latest
  official run failed on a `rule` step. Plus agent-opened `contradicts` refs. LLM-only contradiction flags
  may be stored as **marks** for a human to resolve; they are never findings, never block anything, and never change
  knowledge.
- **Outdated.** Confirmed rules whose cited source has a newer snapshot (same `origin`, later
  `created_at`), or whose linked tests were retired.
- Results are a `kb_check` artifact in the session. Nothing is changed automatically.

**Traceability.** The revision chain already exists (`supersedes`). Add the actor, session and the
accepted/rejected decision to the history view. "Where did this come from" follows
`refs(derived_from)` and the citations.

## 6. Step results and failure visibility (Phase 2)

```sql
CREATE TABLE run_steps (
  run_id uuid NOT NULL REFERENCES runs(id),
  step integer NOT NULL,                     -- 1-based, matches test_versions.steps
  status text NOT NULL CHECK (status IN ('passed','assertion_failed','mismatch','error','blocked',
                                         'skipped','not_run','missing_prerequisite')),
  action text NOT NULL, expected text NOT NULL DEFAULT '', actual text NOT NULL DEFAULT '',
  reason text NOT NULL DEFAULT '',           -- the specific difference / error / what was missing
  credential_alias text,                     -- for missing_prerequisite on a credential
  PRIMARY KEY (run_id, step)
);
ALTER TABLE evidence ADD COLUMN step integer, ADD COLUMN kind text;  -- screenshot, page_html, a11y, network, video, console
```

Category meanings:

| Category | Means |
|---|---|
| `assertion_failed` | The expected result was checked and was false. |
| `mismatch` | The app behaved differently in a way that is not a single check (trial verdict semantics, observed steps). |
| `error` | Technical: driver crash, timeout, unhandled page error. |
| `blocked` | A step could not be performed because the app or environment prevented it. |
| `missing_prerequisite` | Test data, role, credential or environment flag missing. Names what. |
| `skipped` / `not_run` | Skipped on purpose (policy exclusion) vs never reached. |

- `assay run step <run_id> <n> --status … --expected … --actual … [--reason …]` is recorded as the
  executor goes. `run finish` takes the run verdict and refuses `pass` if any step is not `passed`.
  This is the existing "no pass with observations" rule, made structural. `--observation` remains for
  non-step remarks.
- A step's rule link comes from the test version: `test_version_knowledge` and the step's `basis`. The
  UI shows the rule without the executor writing it.
- Evidence gets `--step n --kind …`. Old evidence: `step` is parsed from labels matching `^step (\d+)`,
  otherwise null.
- **Page HTML per step.** The executor captures `document.documentElement.outerHTML` after each step
  (CLI `eval`, MCP `browser_evaluate`) to `step-n.html`. `assay run evidence --kind page_html` redacts it
  before storing:
  - strips `<script>` contents
  - clears `value` attributes of inputs and textareas
  - clears hidden inputs
  - masks token-like query parameters in `href`/`src` (reuses `network.redact_url`)
  - masks `content` of meta tags named csrf/token
  - removes inline event handler attributes

  The redaction runs in Assay, not in the agent.

**UI.**
- **Run page** `#/runs/<id>[/step/<n>]`. Every run link in the UI opens it in a new tab
  (`target="_blank" rel="noopener"`). It shows:
  - header (test, version, environment, verdict, who, when)
  - a failure strip ("2 of 7 steps failed: step 3 assertion failed, step 5 missing credential
    `paypal_test_account`")
  - every step row with status pill, expected vs actual side by side, reason, rule link and evidence
    thumbnails
  - failed steps first-expanded and anchored
- **Carousel.** A full-screen viewer over the run page that steps through every screenshot of the run
  in step order (←/→, swipe, Esc). Below each image: step n of N, status, action, expected/actual, and
  links to Page HTML ↗, Requests (n) and Rule ↗. Dot strip coloured by step status.
- **Page HTML** is served from `/api/evidence/<id>/view` with:
  - `Content-Security-Policy: sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'`
  - `Content-Type: text/html`
  - `X-Content-Type-Options: nosniff`

  Scripts never run and the page cannot reach the UI's origin. External styles and images will not
  load, which is stated in a banner.
- The executions list keeps its summary row, with step-status counts added.

## 7. Contextual references in the UI (Phase 3)

One reusable component, `RefChip`, renders any ref: icon, key/title and status. It is clickable (opens
the target page in a new tab) and expandable (an inline preview loaded from `/api/refs/preview/<kind>/<id>[?v=]`).

The preview depends on the target:

| Target | Preview |
|---|---|
| Rule | the pinned revision's text; "newer version exists" when not current |
| Test | the step list at the pinned version, with the referenced step highlighted |
| Run step | expected/actual, the step's screenshot thumbnail, and a link into the carousel at that step |
| Artifact | first section, with the version |

Questions, findings (artifact `data.findings[]`, each with refs), knowledge items, test pages and run
steps show an "Evidence" block of chips grouped by `rel`. Knowledge items also show "Referenced by"
(reverse refs): sessions, questions, tests. Nothing is copied: previews read the original rows at the
pinned version.

## 8. Sessions in the UI (Phase 3)

- **Sessions tab** per project. Filters: status (default Ongoing + Waiting + Running), subject kind,
  person. Each row shows the key, subject, title, displayed status, "what's waiting" (counts of open
  questions, pending proposals, unapproved gates), running agents and last activity.
- **Session page:**
  - timeline (artifacts by version, agent runs, gates, runs and executions)
  - "Questions" with **Answer**
  - "Knowledge proposals" with **Confirm / Reject / Edit and confirm**
  - "Gates" with **Approve**
  - artifacts with **Export .md**
  - Close / Cancel session
- **Writes from the UI** go through new POST routes using the existing protections (same-origin,
  `X-Assay: 1`, cookie). They call the same service methods as the CLI, as the logged-in local user.
  Answering a question resolves it exactly as `assay question resolve` and may create the
  `interview_answer` source and the knowledge revision.
- "Someone else answers" works for anyone using the same database (remote mode) under their own Assay
  user name. Before Phase 5 that means a remote `database_url`, which works today; Phase 5 adds the
  move of existing local data. Real per-person authentication remains Stage 2 (team server) and is out of scope here.

## 9. Markdown export (Phase 3)

`assay export md <kind> <key|id> [--version n] [--out dir]`, plus an "Export .md" button on artifact,
run, execution, question set and session pages. Kinds:
- one artifact (analysis, grooming, test design, coverage, review, PR check, hand-off)
- a run or execution report
- a session's open questions and answers
- a whole session (a folder: `index.md` + one file per artifact)

Rules:
- Front matter: project, key, version, session, author, exported_at, Assay version.
- References are rendered inline by key (`[NOTES-T12 v3]`) and resolved in a "References" section
  listing kind, key, version, title and a short excerpt, so the document stands alone offline.
  Clickable links are added only when `ui.base_url` is configured. The local UI's port changes
  between starts, so its URLs are not stable enough to put in a file.
- Screenshots are optional (`--with-evidence` copies them into `assets/` and links them). Page HTML is
  never exported.
- **Secrets pass:** before writing, every exported text is scanned for the values of all secrets in
  the local provider (exact and URL-encoded) and for the redaction patterns from `network.py`. A hit is
  masked and listed in the CLI output.
- Exports go to `~/.assay/exports/` by default (outside any repo).

## 10. Secrets (Phase 2)

- **Provider abstraction:** `SecretsProvider` with `get(alias)`, `set(alias, value)`, `delete(alias)`,
  `aliases()`. The first implementation, `FileProvider`, wraps today's `secrets.yml` code unchanged
  (0600, env override). The provider is chosen in `config.yml` (`secrets.provider: file`). A
  `KeychainProvider` can be added later without touching callers.
- **Alias metadata in the DB:**

  ```sql
  CREATE TABLE credentials (
    project_id uuid NOT NULL REFERENCES projects(id),
    alias text NOT NULL, description text NOT NULL DEFAULT '',
    type text NOT NULL CHECK (type IN ('login','api_token','api_key','oauth_client','other')),
    purpose text NOT NULL DEFAULT '',                  -- e.g. 'environment:staging role:buyer', 'tracker'
    fields jsonb NOT NULL DEFAULT '["username","password"]',   -- names only
    created_by uuid NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, alias)
  );
  ```

  A multi-field credential stores its local values as `alias.field` in the provider. A check on insert
  refuses any `description`/`purpose` text that equals a locally known secret value.
- CLI: `assay credential add|list|remove` (metadata), `assay secret set|forget|status <alias>` (local
  value, run by the user via `!`, as today). `secret status` reports present or missing, never the
  value. The UI shows aliases with a "set on this machine: yes/no" flag (read through the provider's
  `aliases()`) and the exact `!` command to set one. **The UI never accepts a secret value.**
- **Runtime injection without the LLM:**
  - `assay secret fill <alias> --field password --target <ref>` (CLI driver: types into the element
    via `playwright-cli` in Assay's own process, so the value never enters the transcript)
  - `assay secret env <alias> -- <cmd>` for API tools
  - With the MCP driver there is no out-of-band typing. The executor asks the user to log in (today's
    rule), then saves the browser login state for reuse.
- **Missing credential:** the executor records the step as `missing_prerequisite` with
  `credential_alias`, and the session shows "needs `paypal_test_account` on this machine". Nothing
  is guessed.
- **Guarantees, each with a test:**
  - The DB never holds values: the DB password and every provider value are scanned out of all text
    columns in a bundle on export and fail it.
  - Bundles and exports are run through the secrets pass.
  - Evidence text kinds (page HTML, network, console, actual) are redacted against known values on
    attach.
  - Logs: `assay` never prints values. The existing hook rule denying subagents read access to
    `secrets.yml` stays.

## 11. Databases, backup, restore, merge (Phases 5–6)

### 11.1 Switching

- `assay db status`: mode (local/remote), redacted URL, server version, schema version, and project
  count. Shown in the UI top bar and the session-start status line.
- `assay db use local|remote --url …`:
  - validates (connect, version ≥ supported, migrations applicable, can create a temp table)
  - **does not** move data
  - remembers the previous setting as `database_previous` for `assay db use previous`
- Connection failures already raise `Unavailable` with a hint. Keep that, and never fall back silently
  to the other database.
- **Evidence in remote mode.** Evidence files move to a content-addressed `evidence_blobs` table in the
  database (`sha256` PK, `bytea`, size ≤ the existing `MAX_EVIDENCE_BYTES`). Rows keep `sha256`; the
  path becomes a local cache. `evidence_file()` reads the cache, else the DB, and caches. Local mode
  keeps files on disk and writes the blob row too, so a backup and a later switch need no special
  case. This replaces the absolute-path dependency in §2.7.

### 11.2 Assay bundle (backup / restore)

- `assay backup [--project KEY|--all] --out file.assay` writes a zip:
  - `manifest.json`: format version, schema version, source DB uid, projects with `uid`, row counts,
    and a sha256 of each part
  - one JSON Lines file per table, rows by UUID
  - `blobs/` for evidence
- **Never included:** `secrets.yml`, provider values, browser state, `config.yml`. The secrets pass
  (§10) runs over every text field and fails the backup on a hit.
- `assay restore file.assay [--dry-run]`:
  1. Checks schema compatibility. The bundle's schema version must be ≤ the target's after migrating;
     older bundles are upgraded through per-version transforms. A newer bundle is refused.
  2. Checks whether the target is empty for those projects (by `projects.uid` and key).
  3. Empty: restore in **one transaction**, then verify counts and blob hashes against the manifest,
     and roll back on any mismatch.
  4. Not empty: **refuse** unless `--replace-project KEY --confirm KEY`. That deletes that project's
     rows in the same transaction and restores. It never touches other projects.
- Users referenced by rows are matched by name (local users) or created. They have no credentials.

### 11.3 Non-destructive merge (Phase 6, later)

`assay import file.assay --into-project KEY [--dry-run]`.

**Identity.**
- Rows match by UUID first. The same UUID with different content is a conflict for mutable rows
  (sessions state, project settings) and impossible for append-only rows (revisions, runs), which are
  checked by hash.
- Rows with different UUIDs are matched by natural identity for duplicates: test title + steps hash,
  knowledge type + area + normalised title, source origin + content hash.

**Keys.** Global key uniqueness is relaxed to per-project (§4.6). Imported human keys that collide get
the next `seq`. A `key_aliases(project_id, kind, old_key, new_key, bundle_id)` table keeps old keys
resolvable in CLI/UI and text links.

**Knowledge.** Never last-write-wins:
- Incoming revisions append to the item's chain.
- When both sides changed a confirmed rule, the incoming one becomes a pending proposal (§5).
- Duplicates become a "possible duplicate" suggestion.

**Dry run** prints and saves an `import_preview` artifact listing:
- create
- already present
- append (new versions)
- possible duplicates
- conflicts that need a decision

The real import requires every conflict to have a decision (`--decisions file.json`, or answered in the
UI).

**Transactional and idempotent.** One transaction per project. An `imports(bundle_sha, project_id,
applied_at)` table makes re-running the same bundle a no-op.

## 12. Phased plan

Each phase ships on its own, keeps the CLI backward compatible, and adds tests in `plugin/tests`. The
suite uses a real `pgserver` today, and stays that way.

**Phase 1: Sessions and parallel agents (core).**
- Migrations for §4.1, §4.2, §4.4 and §4.5. Session CLI (`--new`, `S-n`, close/cancel).
  `dispatch start/done/abort` by agent run. Hook binding. Remove the marker file. Browser session
  naming.
- Acceptance:
  - A PR check and an exploration run at once.
  - Two explorers on the same item run at once.
  - Each agent's hook decisions use its own profile and item.
  - Existing sessions keep working by story key.
  - The same story key in two projects no longer collides.
- Tests:
  - concurrent dispatch (threads)
  - hook binding with ambiguous starts
  - migration of the old marker and of `story_key` uniqueness
  - `session init` compatibility

- Added during implementation (user request): past PR checks become closed `pr` sessions (migration
  0017, subject `owner/name#n`, also used for new PR checks); `assay evidence sweep` lists files in
  `~/.assay/tmp/<run_id>/` never attached to their run (read-only; raw network captures flagged).
  Session keys are `{PROJECT}-W{n}` (`-S` is taken by test sets); `execution` is a subject kind.

**Phase 2: Step results, evidence by step, secrets.**
- §6 schema and CLI, executor skill update, page-HTML capture and redaction. §10 provider,
  credentials table, `secret fill`, missing-credential steps.
- Acceptance:
  - A failed run shows each failed step's category, expected, actual, reason and rule without
    reading logs.
  - `pass` with a non-passed step is refused.
  - No secret value appears in DB text, evidence or logs in an end-to-end run that uses
    `secret fill`.
- Tests:
  - step status rules
  - HTML redaction fixtures (scripts, inputs, tokens, handlers)
  - label → step backfill
  - provider contract tests
  - a secret-leak scan over all tables after a test run

- Late attach: evidence listed by `evidence sweep` can be attached to a finished run, tied to its
  step and marked "attached after the run"; raw network files only after redaction.

**Phase 3: Artifacts, refs in the UI, Sessions tab, run page, carousel, export.**
- §4.3 (with migration of analysis sources), skill changes to `artifact save`, §7, §8, §9, plus the UI
  run page and carousel (§6 UI).
- Acceptance:
  - A session lists its artifacts, questions and proposals.
  - A question built from a failed rule step shows the rule, test step, run step, expected/actual
    and screenshot inline.
  - Another user on the same DB can answer it from the UI.
  - Runs open in their own tab.
  - Every artifact exports to standalone Markdown with references.
- Tests:
  - UI query/route tests (existing `test_ui_*` pattern, rendered pages in `ui_render`)
  - export golden files
  - refs validation and `refs_all` view
  - CSP headers on page-HTML view

- Manual bug links on runs (user request, 2026-12-08): any run, whatever its verdict, can be linked to
  a list of bugs by hand, by giving a tracker link or key per bug. Typical case: a passed run that
  found a smaller, non-blocking issue.
  - The verdict does not change: a `pass` stays `pass`. The link is a note, not a failure.
  - Each link resolves to an existing Assay bug (same tracker key) or creates a filed-bug record from
    the link (summary optional, fetched from the tracker when reachable). It goes into `bug_runs`,
    optionally with the run step (`#step`).
  - CLI: `assay run bugs <run> add <link-or-key>... [--step n] [--note …]`, `… remove <key>`, and
    `… list`. UI: on the run page, a "Linked bugs" list with add (paste one or several links) and
    remove; the main session or the UI user only, never a subagent.
  - The run page and the execution view show the linked bugs, and so do the bug's runs.
  - Test: link two bugs to a passed run, check the verdict is unchanged and both bugs list the run;
    adding the same link again is a no-op; a malformed link is refused.

- PR comment drafts left in `~/.assay/tmp/pr-check-<owner>-<name>-<n>-*` become `pr_check` artifacts
  of their backfilled PR session, marked "draft (posting not recorded)"; files whose names don't
  identify the pull request are listed for the user to assign or skip.

**Phase 4: Knowledge evolution.**
- §5: basis, pending proposals that never displace confirmed rules, accept/reject, `kb check`
  (duplicates, evidence-backed contradictions, outdated), provenance in history.
- Acceptance:
  - An agent revision of a confirmed rule leaves the rule current and shows a pending diff.
  - Accept and reject are recorded.
  - `kb check` finds a seeded duplicate and a seeded contradiction in the demo app.
- Tests: revision state machine, current-revision query, detection fixtures.

**Phase 5: Database switching, evidence blobs, backup/restore.**
- §11.1 and §11.2.
- Acceptance:
  - local → backup → restore into an empty remote Postgres → identical counts and hashes, and the UI
    works against it, evidence included
  - restore into a non-empty DB without `--replace-project --confirm` is refused
  - a bundle containing a known secret value is refused
- Tests:
  - round-trip on two `pgserver` instances
  - schema-version guard
  - non-empty guard
  - secret scan

**Phase 6: Merge.**
- §11.3, including relaxing global key uniqueness and `key_aliases`.
- Acceptance: two local DBs of the same project, with overlapping and conflicting edits, import into
  one with:
  - a correct preview
  - no lost confirmed rule
  - idempotent re-import
- Tests: scenario fixtures for each preview category.

**Dependencies.**
- 1 → 3. Refs and provenance need sessions and agent runs.
- 2 → 3. The run page needs step results.
- 3 → 4. Proposals are grouped by session.
- 4 → 6. Knowledge merge reuses pending proposals.
- 5 → 6. Merge reuses the bundle format.
- 2 and 1 are independent and can be built in parallel.

## 13. Regression and migration risks

| Risk | Mitigation |
|---|---|
| Skills and docs that call `session set … artifacts.analysis=` or read `artifacts.analysis` | Keep `state.artifacts` readable (populated from `artifacts` on read) for one release. Update all skills in Phase 3. `test_skills.py` greps for the old form. |
| `story_key` uniqueness dropped: code assuming one session per story | Every lookup goes through one resolver (newest open, or `S-n`). Covered by tests. |
| Hook mis-binding under parallel agents | Bind only by `agent_type` + explicit `--agent-run`. Never fall back to "any running". Unknown → `subagent-unknown` (strictest). |
| Agents can no longer cite their own analysis | Intended. The analyst cites the story snapshot and answers instead. Existing citations to analysis sources remain valid (the sources are not deleted). |
| "Current knowledge" changes meaning (latest confirmed beats latest) | One-time note in the Knowledge tab. Tests assert both old and new queries on fixtures. |
| Evidence blobs grow the DB | Same size limit as today. Content-addressed, so deduplicated. `assay db status` reports the size. |
| Long migrations on large local DBs | Backfills in batches inside the migration. Tested on a generated DB with 50k runs. |
| Page HTML leaking data | Redaction in Assay, CSP sandbox on view, never exported, covered by fixture tests. |

## 14. Calls made by the designer (check these)

- Session statuses are derived, not typed (§4.1).
- Several sessions per subject, `init` reuses the newest open one (§4.1).
- PR checks and explorations get sessions (`subject_kind`) (§4.1).
- Artifacts are not citable as knowledge evidence (§4.3).
- Existing link tables are kept and unioned rather than migrated into `refs` (§4.4).
- Evidence moves into the database as blobs for remote mode (§11.1).
- Bundle format rather than `pg_dump` (§11.2).
- The UI never accepts secret values (§10).
- Phase order: 1 and 2 in parallel, then 3, 4, 5, 6.

## 15. Out of scope

- per-person authentication and roles (Stage 2 team server)
- bidirectional sync
- LLM-only contradiction detection stored as findings
- Keychain and external secret-manager providers (the interface only)
