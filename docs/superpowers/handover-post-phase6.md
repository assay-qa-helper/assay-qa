# Handover: Assay post-dogfooding epic, after Phase 6

## Where things stand (2026-12-10)

- **The epic's planned phases are all merged.**
  - Phases 1–6 of `docs/superpowers/specs/2026-12-07-post-dogfooding-design.md` §12 are on `main`.
  - Phase 6 is PR #9, merge commit `0a4dec0`, version 0.6.2.
  - Its design is in `docs/superpowers/specs/2026-12-09-phase6-addendum-design.md`.
- **Follow-up in review:** branch `fix/reviewer-questions` (0.6.3).
  - The test reviewer may now open questions, after checking `assay question list` for an existing one.
  - In pairs mode it opens one question per relabelled contradiction.
  - `kb propose` and `kb revise` stay blocked for it.
  - It reverses Phase 6 ruling 28, at the user's request.
  - Its focused tests pass: `test_hooks`, `test_skills`, `test_route_dispatch`, `test_agent_*`, `test_kb_check`, `test_phase6_e2e` and `test_final_fix_wave`. The full suite was not run, because only the skill, gate and tests changed.
- **Last full suite:** 1832 passed, 2 skipped, on `1541431`, the tree merged as `0a4dec0`.
- **CI does not run** (billing). The local full suite is the only check.
- **Phase 6 records:**
  - Plan: `docs/superpowers/plans/2026-12-09-phase6-merge.md` (gitignored).
  - SDD ledger: `/Users/dianaandre/git/qa-helper-phase6/.superpowers/sdd/2026-12-09-phase6-merge/progress.md`. It holds every ruling and deferred minor. It disappears with that worktree, so the minors that matter are copied below.

## What is left, most useful first (item 1 is waiting for a remote database)

### 1. The real cut-over (dogfood Phase 6). Skipped for now: no remote database exists yet.

The user decided on 2026-12-10 to skip this until a remote database exists. Do it when one appears, before building
more on Phase 6.

The point of Phase 6 is moving two local databases into the remote one. So far it has only run on fixtures:

- `test_phase6_e2e.py` imports two pgserver databases into a shared one;
- that covers the flow, but not real data or real thresholds.

- Follow the README cut-over procedure:
  1. `assay db use <remote>`. The report lists the projects on both sides and suggests the import commands.
  2. `assay import --from previous --map SRC=DST --dry-run` for each local database.
  3. Read the preview, then run the import.
- **Things to watch in the preview:**
  - **Mark counts.** The duplicate thresholds were never tuned on real data:
    - `DUP_TRGM` is 0.6;
    - the cross-area floor is 0.75;
    - the test floor is 0.7.
    Check whether the remote has `pg_trgm`. Without it, the lexeme fallback is used.
  - **Same-key list.** When both sides used the same project key, the colleague's old key (e.g. `SHOP-T1`) keeps meaning the target's item. The preview lists these keys; nothing aliases them.
  - **Folded areas,** and which match (key or name) folded them.
- **Afterwards:**
  - Run `test-reviewer` in pairs mode on the new marks.
  - Resolve the pairs in the UI. Note what felt wrong; that feedback should decide the next phase.
- **Doing it twice.** The colleague's database is imported with the same commands from their machine, or from a bundle file:
  - they run `assay backup`;
  - you import that file with `--map`.

### 2. Unverified risk from the spec (§13)

- **"Long migrations on large local DBs — tested on a generated DB with 50k runs."** This was not done for migrations 0031–0035:
  - 0031 rewrites the key constraints;
  - 0032 and 0034 add a trigger on every project table.
  Also unmeasured: the per-row trigger cost on bulk writes. Restore and import skip it.
- **Suggested check:** generate a large DB, run the migrations, and time `run start` / step writes.

### 3. Deferred minors worth a small batch (from the Phase 6 ledger)

The final reviews judged all of these safe to leave.

**Keys and aliases**

- Only the test page follows an old key. Areas, sets, plans and bugs give 404 on an old key; the API should return `{redirect, project}`.
- `list_frontier(area=)`, `list_knowledge(area=)` and `list_tests(area=)` match the literal area key and do not follow aliases.
- `get_artifact(old key)` does not follow aliases.
- A new project's `seq` restarts at 1 even when the key is free, which renumbers needlessly. That makes same-prefix shadowing more likely.

**Marks**

- Marks stay open when an item leaves check scope (an obsolete test, a disputed rule). Only retire closes them.
- Marks on disputed rules can still be relabelled.
- `open_marks_of` and `mark_badges` do N+1 queries on list reads.
- Test duplicate pairs are cut at `MAX_DUP_PAIRS` without a `truncated` flag.
- Marks that point at folded areas or sources are re-pointed but not re-judged.
- The quote check counts a passage found in both rules for either side, so generic words pass.
- Session-less pairs runs show only in the CLI, not the UI.

**Import**

- With two bundle projects mapped into one target, the preview cannot see clashes or marks between them. The second refuses safely at apply, after the first has committed.
- A real import stages the bundle 1+N times.
- `_keys` updates row by row, not set-based.
- The dry-run artifact records a `bundle_file` path inside a deleted temp dir.
- `_db_uid_of` swallows every exception, which silently turns the same-database guard off.
- `_already_imported` fails with a `'None'::uuid` error for a bundle project without a uid.
- `_JSON_NO_IDS` is trust-based: free-form `sessions.state` and `sources.metadata` could carry uuids that are not remapped.
- The gate refuses every redirect on `assay import`, which is stricter than needed.
- The older `flag set` / `run start` gate rules share the comment/quote bypass weakness that was fixed for `import`.

**Archive and retire**

- Archive race under READ COMMITTED: writers take no shared lock on `projects`.
- The shared-blob refusal names the archived project even when the actor works in another one.
- New project-scope tables must redefine `assay_refuse_archived()` in full, as 0033 did. Every later migration must remember this; the guard test catches it.

### 4. Beyond this epic (spec §15, out of scope)

These are the next epic's candidates, not this one's:

- per-person authentication and roles (a Stage 2 team server);
- bidirectional sync;
- keychain or external secret-manager providers;
- LLM-only contradiction detection stored as findings. Phase 6.2 only relabels marks; it records no separate findings.

## Housekeeping the user has not ruled on. Ask, don't act.

- **Worktrees:**
  - qa-helper-phase1, phase2, phase5, fix-verdict and phase6, all merged.
  - phase6 holds the ledger; it is needed only if the list above is not enough.
- **Remote branches:**
  - `feature/phase1-sessions-parallel-agents`, `feature/phase2-step-results-secrets`;
  - `feature/phase3-1-rails-sessions`, `feature/phase3-artifacts-ui`;
  - `feature/phase5-db-evidence`, `feature/phase6-merge`;
  - `fix/precondition-verdict`.
- **The T90 run (JETPROFILE):** void it from the main session (`assay run void <id> --reason "precondition: license expired at midnight; data issue, not a failure"`), then re-run it.
- **Leftover test processes:** about 14 `pgserver` processes are left over from test runs.

## How the user works

Unchanged from `handover-phase6.md`, "How the user works":

- **Process:** brainstorm, then an addendum in `docs/superpowers/specs/`, then a gitignored plan, then the user's review, then SDD in a sibling worktree.
- **No AI attribution** in commits or PRs.
- **Lean checks:** focused tests per task; the full suite (about 12 min now) at milestones and at the end.
- **Gate:** the Assay gate applies to subagents: no heredocs, no `python -c`, gated commands through `run_cli`.
- **Push and PR:** ask before any push or PR. "Push create merge" means push, open the PR, merge with a merge commit.
