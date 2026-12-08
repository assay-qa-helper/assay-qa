# Automation Intelligence: architecture assessment and proposal

Date: 2026-12-04 · Revision 2 · Status: direction accepted, nothing implemented · Grounded in `main` at b276ec1

Revision 2 adds the review concerns:
- transitive impact evidence (§5)
- definition / variant / attempt identity (§4.1–4.3)
- inventory completeness (§4.4)
- direct vs potential staleness and unknown vs missing coverage (§4.5)
- execution and import security (§8)
- handoff as a standalone capability with flexible entry points (§6)
- a wider benchmark measuring precision and recall (§9.0)

Increment 1 grows only by the transitive-evidence rules it needs. It still adds no database changes.

## 0. Summary

Assay already has the building blocks:
- the tech analyst reads repos at pinned SHAs and cites `repo@ref (sha) — path:line`
- knowledge has proposed/confirmed status
- tests, knowledge and areas are versioned and append-only
- `gates.yml` has per-agent profiles
- environments carry safety flags

The work is to **extend** these parts, not to build a subsystem next to them.

Accepted direction:
1. **Persist facts, derive semantics.** Store only mechanical facts (identities, inventory snapshots,
   attempts) and human-confirmed links. Derive semantics on demand at a pinned SHA.
2. **Import before execute.** CI results first. Local execution comes later, behind approvals.
3. **Git is the version store** for automation code. Assay pins SHAs.
4. **automation-handoff stays a complete capability on its own.** Implementation is an optional
   continuation of an approved handoff.

Two principles run through every section:
- **Absence of evidence is never evidence.** A test with no reference found is `unknown`, not
  `unaffected`. A test missing from a report is `not observed`, not `removed`. A rule with no link
  is `unknown`, not `missing`, until its scope has been analysed.
- **No premature aggregation.** Each attempt of each variant of each case is kept. Verdicts such as
  flaky, final status and coverage state are computed from those rows.

**Smallest independently useful increment (unchanged):** an automation-aware tech analyst in
`impact` and `pr` modes. No migration.

---

## 1. What exists today (relevant parts)

| Area | Today | Where |
|---|---|---|
| Repo config | `settings.code.repos.<name> = {path, default_branch, remote}` in project settings (jsonb, optimistic `settings_version`) | `tech-analyst/SKILL.md` §Repositories, `service/projects.py` |
| Automation repo | `settings.automation.{repo, paths}`, only in skill prose; no code reads it | `automation-handoff/SKILL.md` §2 |
| Code reading | Refs only, never the working tree; `git fetch`, pin SHA, `git grep -F`, `git show sha:file`; `repo_write` and `gh_write` denied to the tech-analyst profile; its file writes limited to tmp dirs | `policy/gates.yml`, `hooks.py` (~L190) |
| Code truth as data | Analyses are `sources(kind='code')`, origins `code-analysis:KEY` / `pr-check:owner/name#n`; knowledge cites them by exact quote | `0002_code_sources.sql`, `service/sources.py` |
| Dev-side tests | Impact template has "Dev-side test coverage"; pr mode step 7 judges whether the PR's own tests really assert | `tech-analyst/SKILL.md` |
| Proposed → confirmed | `knowledge_revisions.status`; `area_suggestions`; generic `approvals(subject_kind, subject_id)` | `0001`, `0009` |
| Versioning | `test_versions`, `knowledge_revisions`, `area_revisions`; runs pinned to `test_version_id`; `test_version_knowledge` pins rule revisions | `0001` |
| Runs | `runs.test_version_id NOT NULL`, `method IN (agent_browser, manual)`, `kind IN (official, trial)`; executions → items → test versions | `0001`, `0003`, `0004` |
| Coverage | Mechanical: page controls/options vs. text of tests in the area | `service/coverage.py` |
| Bugs | `bug_runs`, `bug_tests` | `0013` |
| Gates | Session-keyed `gate_approvals` (any key); hook `require` predicates; subagent profiles via agent type or active-agent marker | `hooks.py`, `dispatch.py` |
| Environments | `environments.<name>.exploration ∈ {allowed, disposable, forbidden}` | `service/exploration.py` |
| Redaction | `network.py`: JWT/Bearer patterns in free text, secret-named headers, JSON fields and URL params | `network.py` L17–75 |

Unrelated but found: `orchestrator/SKILL.md:103` still says tech analysis, hand-off, bug triage and
story challenge are "not available yet". Fix it in Increment 0.

## 2. Gaps and conflicts with the current design

1. **Clone paths live in project settings.** This breaks the Stage 2 team server.
   - The project keeps repo identity, suites and commands.
   - Personal config (`~/.assay/config.yml`) maps `remote → local clone`.
   - The old `path` key stays as a fallback.
2. **`runs` is shaped for manual tests.** Automated results get their own tables and link to Assay
   tests rather than being forced into `runs`.
3. **Acceptance criteria are not entities. Business rules are** (`knowledge_items` of type
   `domain_rule` / `check`, versioned). Coverage maps to rules and Assay tests. No AC table.
4. **Only the tech analyst is denied repo writes.** The engineer needs its own profile with a write
   allowlist.
5. **Single active-agent marker.** Only one dispatched agent at a time. Acceptable for now.
6. **Listing or running tests executes repository code.** This is new attack surface (§8).
7. **`gh_write` blocks `gh run download`.** Allowlist it for artifact import.
8. **automation-handoff says "never write automation code".** The engineer is now an optional
   continuation of the handoff, not a replacement (§6).

## 3. Skills: separate or integrated?

| Capability | Decision |
|---|---|
| Inventory: mechanical part | CLI (`assay automation import / inventory`), no agent. |
| Discovery: semantic part, impact, coverage links | **Tech analyst** (`impact`, `pr`, later `coverage` mode). It already owns read-only code truth with citations and "never infer absence". |
| Implementation | **Automation Engineer**: separate skill and profile, because it is the only actor allowed to write and gates are per profile. |
| automation-handoff | **Unchanged role, broader entry points** (§6). Complete on its own; the engineer may continue from an approved handoff. |

---

## 4. Data model (Increments 2–3; Increment 1 needs none of it)

Principles: append-only; proposed → confirmed by a person; every judgement pinned to the SHA or
version it was made against; staleness computed, never stored.

### 4.1 Three levels of identity

| Level | What it is | Example |
|---|---|---|
| **Definition** | A test in the code: what links and coverage attach to | `pytest:tests/api/test_share.py::TestShare::test_reshare` in suite `api` of repo `app` |
| **Case** | One parameter set of a parameterised definition (`''` when not parameterised) | `[editor-denied]`, JUnit 5 `[2] role=editor`, Playwright test with a title template |
| **Variant** | An execution configuration that can change behaviour | browser=webkit, platform=linux, Playwright project `mobile`, Maven profile `it`, env `staging` |
| **Attempt** | One execution of (definition, case, variant) within one run | attempt 1 fail, attempt 2 pass (= flaky in that run) |

Shards are **not** variants. They partition a run and are recorded on the report (§4.4).

### 4.2 Identity rules and collisions

- **Suite** = one test module or project inside a repo, from config: a Maven/Gradle module, a
  `package.json` workspace, a pytest root, a Playwright config. Several suites per repo are normal.
- **Definition key** = `(project, repo, suite, native_id)`, where `native_id` is normalised and
  namespaced by framework:
  - `pytest:<path>::<Class>::<fn>`, with the parameter part split off into the case
  - `junit:<classname>#<method>`, with the module carried by `suite`
  - `playwright:<file>›<describe…>›<title>`, with the project as a variant, not part of the id
  - `jest:<file>›<describe…>›<title>`
- **The case key** is the framework's parameter id, kept verbatim.
  - **Dynamic or opaque ids** (index-only `[0]`, `[1]`, or random data) are flagged `unstable_case`.
    Links never attach to unstable cases, only to the definition.
- **Collisions:**
  - Same `native_id` twice in one report with different files or suites: keep both attempts, record
    the ambiguity on the report, and never merge.
  - JUnit XML without a module: resolve the suite from the report's configured path. If that fails,
    the suite is `unresolved` and nothing links to it until someone maps it.
- **Renames** show up as one definition gone (only by §4.4 rules) and one new. The analyst may
  propose "moved". Links carry over only when the user accepts.

### 4.3 Schema sketch

```sql
-- Increment 2
CREATE TABLE automation_tests (            -- definitions
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  repo text NOT NULL, suite text NOT NULL, native_id text NOT NULL,
  file text, title text,
  level text NOT NULL CHECK (level IN ('unit','integration','api','e2e','other')),  -- from suite config
  first_seen_sha text NOT NULL, last_seen_sha text NOT NULL, last_seen_at timestamptz NOT NULL,
  removed_at timestamptz, removed_by_snapshot uuid,           -- only via §4.4 rules
  UNIQUE (project_id, repo, suite, native_id)
);
CREATE TABLE automation_variants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  repo text NOT NULL, suite text NOT NULL,
  dims jsonb NOT NULL,                     -- normalised {browser, platform, project, profile, env}, sorted keys
  UNIQUE (project_id, repo, suite, dims)
);
CREATE TABLE automation_runs (             -- one logical run: a CI workflow run, or one local invocation
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  key text NOT NULL UNIQUE, seq integer NOT NULL,          -- ACME-A7
  repo text NOT NULL, repo_sha text NOT NULL, app_sha text,
  origin text NOT NULL CHECK (origin IN ('ci_import','file_import','local')),
  ci_url text, command text, environment text,
  conclusion text,                          -- success / failure / cancelled / unknown, as reported
  created_by uuid NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (project_id, seq)
);
CREATE TABLE automation_snapshots (        -- one ingested report or listing = one snapshot (§4.4)
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid REFERENCES automation_runs(id),
  project_id uuid NOT NULL REFERENCES projects(id),
  repo text NOT NULL, suite text NOT NULL, sha text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('full_discovery','partial_discovery','execution')),
  authoritative boolean NOT NULL DEFAULT false,            -- set only by the §4.4 rule
  scope jsonb NOT NULL,                     -- filters, tags, paths, shard i/n, selection, exit status
  report_evidence_id uuid,                  -- the redacted report (§8.2)
  anomalies jsonb NOT NULL DEFAULT '[]',    -- id collisions, unresolved suites, truncation
  created_by uuid NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE automation_observations (     -- discovery: "this case exists at this SHA"
  snapshot_id uuid NOT NULL REFERENCES automation_snapshots(id),
  test_id uuid NOT NULL REFERENCES automation_tests(id),
  case_key text NOT NULL DEFAULT '', unstable_case boolean NOT NULL DEFAULT false,
  declared_skip text,                       -- skip / xfail / quarantine marker as found, with reason
  PRIMARY KEY (snapshot_id, test_id, case_key)
);
CREATE TABLE automation_attempts (         -- execution: never aggregated
  snapshot_id uuid NOT NULL REFERENCES automation_snapshots(id),
  test_id uuid NOT NULL REFERENCES automation_tests(id),
  case_key text NOT NULL DEFAULT '',
  variant_id uuid NOT NULL REFERENCES automation_variants(id),
  attempt integer NOT NULL,                 -- 1-based; from the report's rerun elements or repeated entries
  status text NOT NULL CHECK (status IN ('pass','fail','error','skipped')),
  duration_ms integer, failure text,        -- redacted, truncated (§8.2)
  PRIMARY KEY (snapshot_id, test_id, case_key, variant_id, attempt)
);
-- Increment 3: automation_links, coverage_analyses, coverage_waivers, automation_triage (§4.5)
```

These are computed, not stored:
- the outcome of an attempt group: the last attempt
- flaky in a run: it both failed and passed
- flakiness over time: from the attempt history
- the definition's latest state

### 4.4 Inventory completeness

There are three kinds of evidence, and only one of them may remove a test.

| Snapshot kind | Produced by | Can add or refresh tests | Can remove tests |
|---|---|---|---|
| `execution` | any imported JUnit/report | yes | **never** |
| `partial_discovery` | a listing with filters or paths, a failed listing, one shard | yes | **never** |
| `full_discovery` | an unfiltered listing **or** a configured "full inventory" CI job | yes | only when `authoritative` |

**A snapshot becomes `authoritative` only when all of these hold** (checked by the CLI, never by
the agent):
1. Its source is the suite's configured `list` command with no selection, or a CI job configured as
   `full_inventory: true` whose run concluded `success`.
2. It is complete across shards: every shard 1..n is present (n from config or artifact names), and
   no shard reports an abort, a timeout or a collection error.
3. Its count is plausible: it is not below a configured fraction (default 0.8) of the previous
   authoritative count. Otherwise it is downgraded to `partial` with an anomaly, and the user may
   override.
4. Its SHA descends from the test's `last_seen_sha` (`git merge-base --is-ancestor`). A snapshot of an
   older or unrelated branch never removes a test.

A test absent from an authoritative snapshot gets `removed_at`. The UI shows tests that are only
"not seen in the last N execution snapshots" as **not recently observed**, never as removed.
Quarantined and skipped tests are observed with `declared_skip`. They exist, and they do not count
as coverage.

### 4.5 Coverage links, freshness, missing vs unknown, waivers (Increment 3)

```sql
CREATE TABLE automation_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  automation_test_id uuid NOT NULL REFERENCES automation_tests(id),
  case_key text,                                   -- null = the whole definition
  test_id uuid REFERENCES tests(id), test_version integer,
  knowledge_item_id uuid REFERENCES knowledge_items(id), knowledge_version integer,
  story_key text,
  extent text NOT NULL CHECK (extent IN ('full','partial')),
  status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','confirmed','disputed','removed')),
  basis text NOT NULL,                             -- rationale + citations
  at_sha text NOT NULL, app_sha text,              -- automation and app SHAs judged against
  footprint jsonb NOT NULL,                        -- [{repo, path, role}] read to reach the judgement (see below)
  source_id uuid REFERENCES sources(id),
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  decided_by uuid, decided_at timestamptz,
  CHECK (num_nonnulls(test_id, knowledge_item_id, story_key) = 1)
);
CREATE TABLE coverage_analyses (                   -- "scope X was analysed for level L over suites S at SHA"
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  area_id uuid REFERENCES areas(id), knowledge_item_id uuid REFERENCES knowledge_items(id),
  level text NOT NULL, suites jsonb NOT NULL, at_sha text NOT NULL,
  completeness text NOT NULL CHECK (completeness IN ('complete','partial')),
  limits text,                                     -- what was not searched
  source_id uuid REFERENCES sources(id), created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE coverage_waivers (                    -- append-only; newest row per (item, level) applies
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  knowledge_item_id uuid NOT NULL REFERENCES knowledge_items(id),
  knowledge_version integer NOT NULL,              -- pinned: a new confirmed revision suspends the waiver
  level text NOT NULL, reason text NOT NULL, action text NOT NULL CHECK (action IN ('waive','revoke')),
  decided_by uuid NOT NULL, decided_at timestamptz NOT NULL DEFAULT now()
);
```

**`footprint`** lists the files the judgement rested on, each with a role:
- `test`: the test file
- `infra`: fixtures, helpers, page objects, API clients, step definitions
- `app`: endpoints, components, schema or contract files in the app repo

The analyst records what it actually read. It is cheap to capture and makes potential staleness
computable.

**Freshness, computed by `assay automation stale` with git (cached per link and current SHA):**

| State | Rule |
|---|---|
| **directly outdated** | the test file (`role=test`) changed since `at_sha`; **or** the linked Assay test has a newer approved version than `test_version`; **or** the knowledge item has a newer confirmed revision than `knowledge_version`; **or** the test was removed (§4.4) |
| **potentially outdated** | any `infra` file changed since `at_sha`, or any `app` file since `app_sha` (`git diff --name-only`); **or** the definition became skipped or quarantined |
| **current** | none of the above |

Potentially outdated links stay counted as covered, with a warning. Directly outdated links count
as **unknown** until someone re-confirms them.

**Coverage per (rule, level):**

| State | Rule |
|---|---|
| confirmed | a confirmed, current link with `extent=full` |
| inferred | proposed links only |
| partial | best link `extent=partial` |
| outdated | best link directly or potentially outdated (shown separately) |
| not required | the newest waiver is `waive` **and** its `knowledge_version` = the item's current confirmed revision. Otherwise the waiver is suspended and the state falls through to the rows below. |
| **missing** | no usable link **and** a `complete` `coverage_analyses` row exists for this item or its area, at this level, whose suites include every suite of that level, **and** no new definitions appeared in those suites since its `at_sha` |
| **unknown** | everything else: never analysed, analysed `partial`, or new tests since the analysis |

---

## 5. Impact analysis: evidence sources

### 5.1 Evidence kinds (the architecture)

Each impacted-test finding carries one or more pieces of **evidence**. Each piece has a kind, a
citation chain and a strength:

| Kind | Meaning | Source | Increment |
|---|---|---|---|
| `direct` | the test's own code references a changed symbol, file, route, selector or string | `git grep -F` at head | 1 |
| `transitive` | the test reaches the change through a chain test → helper / fixture / page object / client / step → changed thing; the chain is cited hop by hop | bounded reverse-reference search in test paths | 1 (bounded) |
| `interface` | the test and the change meet at an application interface rather than a symbol: HTTP method + path, GraphQL operation, event or queue name, DB table, `data-testid` / ARIA role+name, route, message key | literal search for interface tokens extracted from the diff | 1 (literals only) |
| `semantic` | the test validates a business rule the change affects (via confirmed `automation_links` or the analyst's reading) | links (Inc 3); analyst judgement (Inc 1, labelled) | 1 as a labelled judgement, 3 with links |
| `historical` | the test failed or changed together with these files before, or per-test coverage data shows it executes them | attempts history, co-change from `git log`, per-test coverage (pytest-cov contexts, JaCoCo per test, Istanbul per spec) | 2+ (attempts, co-change), later (per-test coverage, optional) |

Each test gets an **evidence level**:
- `impacted` (some evidence)
- `predicted failure` (evidence plus a concrete mechanism: an assertion, locator or contract that the
  change breaks, quoted)
- `confirmed failure` (an attempt row; Increment 2)

### 5.2 Never "unaffected"

The analysis partitions every suite in scope into three parts:

1. **Impacted:** has evidence.
2. **No evidence found:** this is `unknown`, never `unaffected`. Report what was searched: kinds,
   hop depth, interfaces, suites.
3. **Out of scope:** only with a stated, checkable reason. For example: suite `ios-e2e` targets
   another app per config, or the change touches only files the suite's config excludes.

**Escalation rule: when the targeted list is not enough.** If the change touches any of the
following, the regression recommendation becomes **suite-wide for the affected suites**, with the
reason:
- shared automation infrastructure: config `shared` paths, the base page, the global fixture
  `conftest.py`, API client base classes
- a cross-cutting app interface: authentication, session, routing, serialisation, error handling,
  i18n catalogues, the design-system component library
- a dependency manifest or build or test config

The targeted list is still given for fast feedback first.

### 5.3 Increment 1: what the analyst does (prompt and skill only)

Bounded, no database, no execution:
1. From the diff, extract the **changed things**: symbols, files, routes and HTTP endpoints,
   selectors and test ids, message keys, schema and contract fields.
2. **Direct:** literal search for each in every configured suite's paths at the head SHA.
3. **Interface:** literal search for the extracted interface tokens (path segments, testids, operation
   names) in suite paths.
4. **Transitive, two hops by default:** hits that land in an `infra` path are followed by searching
   for that helper's exported names (function, class, fixture name, step pattern) across the suite.
   Python fixtures are found by their name as a parameter. Step definitions by their pattern text.
   Page objects by class name. Configurable as `impact.max_hops`. When the budget is hit, say which
   chains were cut, and their tests go under **no evidence found**.
5. **Semantic:** for each affected business rule the analyst identifies (it already does this for
   criteria), name the tests it believes validate the rule, labelled `semantic (judgement)` with a
   quote.
6. Classify **predicted failure** only with a quoted mechanism. Classify **outdated assertion** by
   quoting both the assertion and the change that contradicts it.
7. Output the three-way partition, the escalation decision, and the **targeted command** built from
   `suites.*.run` and `{ids}`, marked "selected by evidence; not a guarantee that the rest are
   unaffected".

Expected cost: a few `git grep` calls per changed thing plus reading only the candidate files.
Context grows with the size of the change and the hop budget, not with the size of the suite.

---

## 6. Handoff and Automation Engineer lifecycle

**automation-handoff stays a complete product on its own.** It produces a scenario spec, saves it as a
source, and stops. Teams that implement automation themselves or with their own agents never need
the engineer.

**Entry points widen.** The handoff accepts any **approved expected behaviour** as its basis, recorded
in the spec header:

| Basis | Typical use | Manual run needed? |
|---|---|---|
| approved Assay test version (today's only basis) | e2e/API automation of a manual scenario | no; a latest run is read *if one exists* |
| confirmed business rule (knowledge revision) | unit/integration tests of a rule | no |
| approved story analysis (its criteria) | TDD before or while the feature is built | no |
| bug with confirmed expected behaviour (draft or filed) | defect regression test | no |

The handoff's "latest official run" step becomes optional. It is used when one exists and never
required. Change the skill's step 0 from "a draft cannot be handed off" to "the basis must be
approved or confirmed".

**The engineer is an optional continuation.** It starts only from an approved handoff spec, after an
`automation_scope` gate:

```
handoff spec ──(approved scope)──► engineer: workspace → implement → run in worktree → diffcheck
                                   → validation (below) → human diff review → main session commits / PR on yes
```

Validation depends on the basis:
- **Bug regression:** red-to-green. Fail on the pre-fix SHA with the expected assertion (not an
  error), pass on the fix SHA. If there is no fix yet: red only, committed as a **strict expected
  failure** (`xfail(strict=True)`, `test.fail()`, `@Disabled`-free equivalents where they exist)
  naming the bug. The diff check lists it, and it needs explicit approval in scope.
- **TDD / unbuilt feature:** red, for the right reason (assertion, not a compile or setup error), as a
  strict expected failure naming the story, approved in scope. Plain skips are never used.
- **Unit/integration of existing behaviour:** green plus an optional **negative control** (a throwaway
  app worktree with the protected line changed must make the test fail; never committed).
- **e2e of an approved manual test:** green on the agreed environment. A trial run of the manual test
  is not a prerequisite.

### 6.1 Repo rules: the engineer follows the repository strictly

Decided 2026-12-07: Assay writes automation code, strictly by the target repository's own rules.
"Strictly" means the repository's rules and existing patterns decide every choice they cover. The
engineer never adds its own style, structure, tooling or dependencies.

**What counts as the repo's rules, in order of authority:**
1. **Explicit instructions:**
   - `CONTRIBUTING.md`, `AGENTS.md`, `CLAUDE.md`, `.github/copilot-instructions.md` and similar
   - test READMEs and ADRs under the test paths
   - the `conventions` text in the repo's Assay config
2. **Machine-checked rules:**
   - formatter, linter and type-checker config: `.editorconfig`, ruff/flake8/black, eslint/prettier,
     tsconfig, checkstyle/spotless
   - test-runner config: markers, tags, naming patterns, required annotations
   - commit-message hooks or commitlint config
   - the PR template and CODEOWNERS
3. **Established patterns:**
   - how the nearest existing tests of the same suite and level are written: file placement and
     naming, structure (classes or functions, describe blocks), fixtures and helpers used,
     data-setup approach, assertion library and style, tags, test ids and locator strategy
   - patterns are taken from the **closest siblings**, not from the repo on average

**How it is enforced:**
- **Rules digest, approved with the scope.** Before writing anything, the engineer reads the rules at
  the pinned SHA and writes a short digest.
  - Each rule in the digest cites its file and line, or the sibling tests it was inferred from.
  - The digest also lists the existing helpers, fixtures and page objects the new test will reuse.
  - The user approves it as part of the `automation_scope` gate.
  - It is saved as a source (`origin repo-rules:<repo>@<sha>`) and reused by later tasks.
  - It goes stale when any rule file changes (same fingerprint mechanism as §8.1).
- **Modelled on named siblings.** The implementation proposal names the existing test or tests each new
  test is modelled on. The diff review shows them side by side.
- **Reuse before creation.** Need a helper or fixture that does not exist? The engineer proposes it as
  a separate item and needs the `infra` gate. It never duplicates an existing one under a new name.
- **The repo's own checks are the bar.** The diff must pass the repo's formatter in check mode, its
  linter, its type checker and the new tests themselves, run with the repo's configured commands.
  - Running them locally is execution (decision 2, §11).
  - Without local execution: the user approves a push of the work branch (main session), CI runs, and
    Assay imports the results (Increment 2). The code is not offered for review as done until the
    checks have passed one way or the other.
  - "Passes the linter" is necessary, not sufficient. The human review checks the digest too.
- **Diff-check additions:**
  - new dependencies or imports of packages the suite does not already use
  - new files outside the paths where sibling tests live
  - formatter or linter config edits
  - suppression comments (`noqa`, `eslint-disable`, `@SuppressWarnings`, `# type: ignore`) not
    already used for the same reason nearby
- **Commits and PRs follow the repo too:** commit-message convention, branch naming and the PR
  template, all from the digest.

**When rules conflict:**
- Repo rules win on style, structure and tooling.
- Assay's integrity rules win on what a test must prove: no weakened assertions, no skips to go
  green, no expectations copied from current behaviour. Example: a repo whose sibling tests retry
  three times by default keeps that default, but the engineer never raises it to hide a failure.
- A conflict the engineer cannot settle (two instruction files disagree, or the siblings contradict
  `CONTRIBUTING.md`) is a question in the scope approval, never a guess. Explicit instructions beat
  inferred patterns.

**Where the repo has no rule:** follow the closest sibling. Where there is no sibling either (a new
area), say so in the scope. The user decides; the engineer does not invent a structure on its own.

### 6.2 The repo's own agent skills, instructions and hooks

**Problem.** Claude Code loads project `CLAUDE.md`, `.claude/skills`, `.claude/agents`,
`.claude/settings.json` hooks and project plugins from the **session's working directory**. The
engineer is a subagent of the user's session, which usually starts somewhere else. So the target
repo's agent setup is not loaded automatically.

**Three layers, from always-available to best-fidelity:**

1. **Read them as rules (baseline, no execution).** At the pinned SHA, read the following as text:
   - instruction files: `CLAUDE.md` at the root and along the suite paths, `AGENTS.md`
   - Claude Code project setup: `.claude/skills/**`, `.claude/agents/**`, `.claude/commands/**`
   - other agents' instruction files: `.cursor/rules/**`, `.github/copilot-instructions.md`
   - hook definitions, both Claude Code (`.claude/settings.json` → `hooks`) and git (`.pre-commit-config.yaml`,
     `.husky/**`, `lefthook.yml`, `core.hooksPath`)

   Skills and instructions go into the rules digest (§6.1). Each hook is translated into the check it
   enforces: for example, "PostToolUse Edit → `prettier --write`" becomes "format with prettier", and
   "pre-commit: ruff, mypy" becomes "ruff and mypy must pass". Repo-supplied text becomes binding only
   once the user approves the digest. It can add rules but never loosen Assay's gates.
2. **Implement only in a session started in the repo (location-aware; preferred once decision 2
   allows execution).** Implementation always happens in a Claude Code session whose working
   directory is the target repo, so the repo's `CLAUDE.md`, skills, agents, hooks and plugins load
   natively. The Assay plugin, which is user-scoped, loads with them and keeps its gates; hooks
   combine, so a deny from Assay still blocks.

   **Detect where we are.** On "automate / implement …", the orchestrator runs
   `assay automation where KEY`, which compares the session's working directory (hook input `cwd`,
   `CLAUDE_PROJECT_DIR`) with:
   - the task's workspace worktree, by path
   - the target repo's clones, by `git rev-parse --show-toplevel` and the remote matching
     `code.repos.<name>.remote`

   The result is one of three answers:
   - **In the workspace worktree:** implement here.
   - **In the repo's clone:** offer to create the workspace worktree. A worktree carries the tracked
     `.claude/`, but not untracked `settings.local.json` / `CLAUDE.local.md`, so say so if they exist.
     Implement after the user switches into it (`EnterWorktree` if the spike confirms it loads the
     repo's settings), or implement in a new session there.
   - **Elsewhere** (an Assay or docs folder, another repo): do everything that does not need the repo's
     own setup in this session: handoff, rules digest (layer 1), scope approval and workspace
     creation. Then stop and offer two choices:
     1. *Restart here*: `cd ~/.assay/work/ACME-H3 && claude`, then say "implement ACME-H3".
     2. *Open a parallel session* there with the same line, and keep this one for other QA work.

   **Pull, not push.** The task is handed over as an **approved record in Assay's database**: the
   handoff, the digest, the `automation_scope` gate and the workspace path. It is not handed over as
   a message telling another session what to do.
   - When a session starts inside a workspace, Assay's SessionStart hook finds the pending approved
     task for that path. It shows it: "Approved automation task ACME-H3 for this repo. Say 'implement
     ACME-H3' to start."
   - The user's own prompt in that session is the trigger.
   - A cross-session message (Claude Code's local `SendMessage`) may serve as a nudge only. A
     receiving session rightly treats another session's message as information, not as the user's
     instruction, and the authority is the approved record.
   - Results flow back the same way: the workspace state (diff ready, check results, diff-check
     findings) goes to the database. The originating session's UserPromptSubmit hook or `assay ui`
     shows "ACME-H3 ready for review". Review and commit can happen in either session, because the
     gates are in the database, not in a session.

   **Enforced, not just advised.** `assay automation start KEY` and the engineer profile refuse to run
   unless the working directory is that task's workspace. The refusal message is the restart line.

   Other notes:
   - Claude Code's workspace-trust prompt for the new path is the user's explicit consent to run the
     repo's hooks. Never use headless `claude -p` for this.
   - Needs: per-session active-agent markers instead of today's single global one, because two
     sessions may now each run an agent.
3. **Git hooks at commit time.** A worktree shares hooks with its clone, so the main session's commit
   in the workspace runs whatever the user installed. Gates deny `--no-verify` / `-n`, `SKIP=`, and
   `-c core.hooksPath=` overrides. If the hooks were never installed in the clone, the diff check runs
   the configured equivalents or reports "repo git hooks not installed".

**Spike before Increment 4.** The design is decided: implementation happens in a session started in
the repo. The spike only confirms that it works as expected and finds out whether it can be smoother:
- **Must hold:** a session started in `~/.assay/work/<key>` (a worktree of the user's clone) loads
  the repo's `CLAUDE.md`, `.claude/skills`, agents, hooks and project plugins, and shows the trust
  prompt for the new path.
- **Must hold:** the user-scoped Assay plugin loads there too, and its hook denies still block.
- **Nice to have:** can `EnterWorktree` move an *existing* session into a worktree of another repo
  and load that repo's settings? If yes, the "in your clone" case needs no new session.
- **Nice to have:** do nested `.claude/skills` under suite paths load when the engineer works there?

**Engineer guards** (enforced by hooks and the CLI):
- File writes only inside the workspace worktree and the suite and helper paths.
- Manifests, lockfiles, CI config and `shared` paths need `deps` / `ci` / `infra` gates.
- `git commit|push` and `gh` writes are denied to the engineer.
- `assay automation diffcheck` flags added skip/only/disable markers, expected-failure markers,
  removed or loosened assertions, raised retries or timeouts, and deleted tests. The main session
  refuses to commit while an unacknowledged finding remains.

---

## 7. Performance and context

- The model never sees an inventory. CLI queries return narrow slices.
- Increment 1 impact is bounded by the change size and `max_hops`, and its limits are reported.
- Inventory updates are set operations on ids per snapshot: no AI, O(tests).
- Staleness checks are `git diff --name-only` over link footprints, cached per (link, current SHA).
- Per-test coverage data, where teams already produce it, is the cheapest strong `historical`
  signal. Optional; never required.
- Semantic coverage runs per area and on demand. A whole-suite pass on a 5k-test repo is not a
  default operation.

---

## 8. Security

Gates, allowlists and approvals are **defence in depth, not a security boundary.** Running a
repository's tests means running code that its authors and dependencies control. Assay can reduce
and reveal that risk; it cannot contain it without a real sandbox.

### 8.0 Execution modes: both designed, chosen per repo

`code.repos.<name>.execution: ci | local` (default `ci`). Validation in the engineer and confirmed
failures in impact analysis go through one interface: "get results for these tests at this SHA". Two
back ends implement it, and both write `automation_runs` (§4.3), so everything downstream is the same.

| | `ci` (default) | `local` (opt-in) |
|---|---|---|
| How results arrive | The user approves pushing the work branch (main session commits and pushes, as today's "after yes" pattern). CI runs. `assay automation import --ci-run` fetches the reports. | `assay automation run` executes the configured commands in the worktree under §8.1 |
| Assay executes repo code | no | yes: listing, tests, linters, formatters |
| Red-to-green on the pre-fix SHA | via a CI run on a branch at that SHA, if the CI allows manual dispatch; otherwise only the green half, and say so | yes, both halves in worktrees |
| Negative control | no (it would mean pushing a mutated app) | yes, optional |
| Feedback loop | minutes per round trip; each push needs a yes | seconds |
| Branch hygiene | pushes work-in-progress branches; the user approves each | nothing leaves the machine until commit |

Claude Code project hooks are separate from both modes. When the engineer runs in a session started
in the repo (§6.2), Claude Code runs the repo's own hooks. The user consented to that through the
folder-trust prompt, so it happens in both modes. `execution` governs only what **Assay** runs.

### 8.1 Local execution (`execution: local`)

- **Only configured commands run, only through `assay automation run`.** `{ids}` / `{paths}` are
  expanded with shell quoting. Subagent profiles deny raw `pytest|mvn|gradle|npm (run )?test|npx
  (playwright|jest|vitest|cypress)`.
- **The approval is bound to more than the command.** It covers the command template **plus an
  execution fingerprint** at the SHA: the git blob or tree ids of execution-relevant files.
  - Defaults per framework: `pyproject.toml`, `setup.cfg`, `tox.ini`, `pytest.ini`, every
    `conftest.py`, `package.json` (scripts and deps), lockfiles, `.npmrc`, `*.config.{js,ts,mjs}` of
    the test runner, `pom.xml`, `build.gradle*`, `settings.gradle*`, `gradle/wrapper/*`, `.mvn/**`,
    `Makefile`, plus configured extras.
  - Any change → the approval is suspended, and the user sees the diff of those files before
    re-approving.
- **Never run untrusted heads.** Pull requests from forks, or from authors outside a configured
  trusted list, are not executed locally. Import their CI results instead.
- **Isolation that actually helps:**
  - Always run in a fresh worktree at the pinned SHA, never in the user's working tree.
  - Scrub the environment: pass only configured env names, and never Assay, tracker or `GH_TOKEN`
    credentials.
  - Optional `run.sandbox: container` (no home mount, network limited to the target environment).
  - Without a sandbox, the README states that local execution trusts the repo like `make test` does.
- **Environment safety** reuses `environments.<name>.exploration`. Suites with `needs_env` refuse
  `forbidden` environments unless they are opened per run.
- **Listing (`--collect-only`, `--list`) is execution too.** It falls under the same approval.

### 8.2 Report import (Increment 2)

- **XML:**
  - Reject any document containing a `<!DOCTYPE`, which blocks entity expansion and external
    entities at the root.
  - Parse with streaming `iterparse`, with limits on file size (default 50 MB), element count, depth
    and attribute length.
  - Consider vendoring `defusedxml`, the same pattern as the vendored PyYAML.
- **Artifacts (`gh run download`, zips):**
  - Download and extract into a fresh, empty directory under `~/.assay/tmp/import-<id>`.
  - Reject absolute paths, `..`, symlinks and device files.
  - Limit total size, file count and compression ratio.
  - Extract only files matching the suite's configured report globs.
  - Nothing extracted is ever executed or imported as code.
- **Sensitive data:**
  - Do **not** keep `system-out` / `system-err` by default (`keep_output: false`). Pattern redaction
    (today's `network.py`: JWT and Bearer in free text) catches too little for logs.
  - Failure messages and stack traces are truncated (head and tail, default 8 KB) and redacted. The
    redaction uses `network.py`'s patterns plus **literal scrubbing of every secret value Assay holds**
    (`secrets.yml`, keychain; done by the CLI process, never by an agent) plus configured extra
    patterns.
  - The stored evidence is the **redacted re-serialisation**, never the raw file. The raw download is
    deleted when the import finishes, including on failure (`try/finally`).
  - Agents read results through the CLI, which returns redacted text. Add the import tmp directory to
    the hook's "agents never read raw captures" rule, as for `net/`.
- **Trust:** test names, failure messages and comments are data, never instructions. State this in
  the analyst and engineer skills.

---

## 9. Phased plan

### 9.0 Benchmark (Acme demo), grown with the increments

Each increment adds the fixtures it is graded on to `acme-notes-demo` and to `ANSWER-KEY.md` (expected
impacted set, predicted failures, coverage table, inventory states).

| Fixture | Exercises | Added in |
|---|---|---|
| pytest unit/API suite + small Playwright e2e suite in two suites (modules) | suites, levels | 0 |
| An assertion PR #1 makes outdated | direct, predicted failure | 0 |
| Tests reaching PR #1's change **only through** a shared helper, a pytest fixture and a page object | transitive (1 and 2 hops) | 0 |
| A test meeting the change only at an endpoint path / `data-testid` | interface | 0 |
| A test of an affected rule with no code path to the diff (e.g. reads the same table via another API) | semantic; recall beyond references | 0 |
| A second PR changing **only** shared automation infrastructure (base page / client) | escalation to suite-wide | 0 |
| Parameterised tests (stable ids and one index-only case) | case identity, `unstable_case` | 0 (impact), 2 (identity) |
| A no-assert test, a duplicate at two levels, a rule with no test, a skipped test hiding a known bug | weak tests, coverage gaps | 0 (impact reports them), 3 (coverage) |
| Playwright projects chromium + webkit with one webkit-only failure | variants | 2 |
| CI run sharded 1/3..3/3, one shard missing; a smoke run filtered by tag; an aborted run | inventory completeness: **must remove nothing** | 2 |
| A flaky test: fail-then-pass retries across several runs | attempts, flakiness | 2 |
| A fixture change that invalidates a confirmed link without touching the test file | potentially outdated | 3 |
| A rule revision after a waiver | waiver suspension | 3 |

**Metrics, reported together and never one without the other:**
- **Impacted-test recall** (overall and **per evidence kind**, with transitive and interface
  reported separately) and **precision**. Targets for Increment 1 on PR #1 and the infra PR:
  - recall ≥ 0.9 overall, ≥ 0.8 for transitive
  - precision ≥ 0.7
  - recall weighs more: F2 is the headline score
- **Predicted-failure precision and recall** against actual results on the PR head.
- **"No evidence found" rate:** recall counts these as misses. A conservative analysis that pushes
  everything into unknown scores badly by design.
- **Escalation correctness:** the infra PR must produce a suite-wide recommendation.
- Increment 2: **zero false removals** across partial, sharded, filtered and aborted imports;
  attempts per variant preserved exactly (count check against the raw reports).
- Increment 3: coverage-state accuracy per cell against the answer key; potentially-outdated recall
  for the fixture-change case.

### 9.1 Increment 0: benchmark and cleanup (small)
Add the "0" fixtures above and fix `orchestrator/SKILL.md:103`.

### 9.2 Increment 1: automation-aware tech analyst (no migration; scope unchanged in kind)
- Settings: `code.repos.<name>.suites` (`level`, `framework`, `paths`, `shared` paths, `run`
  template) plus `impact.max_hops`; personal `clones` map, with `path` as a fallback. Validation in
  `assay project show`.
- Tech analyst `impact` and `pr`: a new **Automated tests** section following §5.3:
  - evidence kinds with citation chains
  - the three-way partition
  - outdated assertions
  - the escalation decision
  - the targeted command
- PR-check comment: "Tests in this PR" becomes "Tests in this PR and existing tests affected".
- Not in Increment 1: inventory, results, links, execution, the engineer.

### 9.3 Increment 2: results import
- Migration for definitions, variants, runs, snapshots, observations and attempts.
- `assay automation import`: files and `--ci-run`, with §8.2 hardening and §4.4 completeness rules.
  Allowlist `gh run download`.
- Predicted vs confirmed side by side in impact and PR checks.
- `historical` evidence from attempts and co-change.
- UI: an Automation view under Executions showing runs, attempts per variant and flakiness.

### 9.4 Increment 3: links and coverage
- Migration for links, coverage analyses, waivers and triage.
- Tech analyst `coverage` mode per area: proposes links with footprints, records `coverage_analyses`.
  Confirmation goes through the approvals UI.
- A coverage table in Areas with direct and potential staleness, unknown vs missing, and waivers.
- Failure triage (cause grounded in a confirmed revision, else `unknown` plus a question) and bug
  drafts.

### 9.5 Increment 4: handoff entry points and the optional engineer
- Handoff accepts rule, analysis and bug bases (useful alone; can ship any time after Increment 0).
- Engineer (decided: yes), repo-rules digest (§6.1), workspace, diffcheck, validation by basis.
  Checks run through the repo's execution mode (§8.0): CI round trip by default, or locally under
  §8.1.
- Benchmark additions: `acme-notes-demo` gets a `CONTRIBUTING.md` with a few checkable rules (test
  naming, a required tag or marker, a "use the API client, never raw requests" rule), a linter config,
  and a helper the engineer must reuse. Measure:
  - **rule compliance:** every digest rule respected in the diff
  - **reuse:** no duplicated helper
  - **repo checks pass first time**
  - **acceptance without substantial rewriting**

### 9.6 Increment 5: continuous
- `assay automation stale` + SessionStart nudge. CI integration together with Stage 2 (team server).

## 10. Challenges to the original proposal (still standing)

- A persisted semantic inventory as the first deliverable: replaced by facts plus on-demand
  semantics.
- Execution before import: swapped.
- AC and requirement entities, and automated-test versions: not needed (rules are entities; git
  versions code).
- Eight impact classes and seven coverage states: kept as **computed** states over a few stored facts.
- Testing-level recommendations: a labelled judgement until durations (Increment 2) give a cost
  signal.
- Mutation testing: replaced by a targeted negative control per test.
- Still missing from the proposal:
  - test ownership (CODEOWNERS)
  - disagreement between a manual and an automated expected result (becomes an open question; the
    confirmed rule decides)
  - quarantine lists kept outside the code
  - token budgets for analyst runs on large suites

## 11. Decisions needed

1. ~~Does Assay write automation code at all?~~ **Decided 2026-12-07: yes, strictly following the
   target repository's rules** (§6.1). The handoff stays a complete capability on its own.
2. ~~Does Assay execute repository commands locally?~~ **Decided 2026-12-07: both modes are designed,
   chosen per repo** (§8.0). `ci` is the default and `local` is opt-in. `ci` comes first (it rides on
   Increment 2's import); `local` comes with Increment 4.
3. ~~Ordering against Stage 2?~~ **Not a blocker.** Build the automation increments now. The design
   already keeps per-person things out of shared project data: clone paths go in personal config, and
   approvals are per user. Only Increment 5's CI integration, where CI calls Assay, waits for the team
   server.
