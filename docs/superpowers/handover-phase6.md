# Handover: Assay post-dogfooding, Phase 6 (non-destructive merge)

## Where things stand (2026-12-09)

- **Design (binding):** `docs/superpowers/specs/2026-12-07-post-dogfooding-design.md`.
  - Phase 6 is:
    - §11.3 "Non-destructive merge";
    - §4.6 "Identifiers for future merge";
    - the §12 "Phase 6" entry (acceptance and tests).
  - Also check the dependencies listed in §12:
    - 4 → 6: knowledge merge reuses pending proposals.
    - 5 → 6: merge reuses the bundle format.
  - Phase 5 addendum: `docs/superpowers/specs/2026-12-09-phase5-addendum-design.md`.
- **Merged into `main`:**
  - PR #7 (T90 fix, 0.4.2);
  - PR #8 (Phase 5 + 5.1, 0.5.1, merge commit `a50e5a8`).
  - The full local suite on the merged code gave 1597 passed, 2 skipped.
  - **CI does not run** (billing). The local full suite is the only check.
- **Phase 5 plan, with its rulings:** `docs/superpowers/plans/2026-12-09-phase5-db-evidence-bundles.md` (gitignored).
  - The SDD ledger with every ruling and deferred minor is in
    `/Users/dianaandre/git/qa-helper-phase5/.superpowers/sdd/2026-12-09-phase5-db-evidence-bundles/progress.md`,
    if that worktree still exists.
- **Leftovers the user has not ruled on yet. Ask, don't act:**
  - the worktrees `/Users/dianaandre/git/qa-helper-phase5` and `/Users/dianaandre/git/qa-helper-fix-verdict`
    can be removed, along with the remote branches `feature/phase5-db-evidence` and `fix/precondition-verdict`;
  - the old worktrees `qa-helper-phase1` and `qa-helper-phase2` are still registered.
  - The T90 run (JETPROFILE) still has to be voided from the main session (`assay run void <id> --reason
    "precondition: license expired at midnight; data issue, not a failure"`) and then re-run.
- **Branch:** Phase 6 from `main` (pull first). Migrations start at **0031**: 0029 and 0030 are taken by Phase 5.

## Phase 6 scope (from spec §11.3 / §4.6 / §12)

- **Command:** `assay import file.assay --into-project KEY [--dry-run] [--decisions file.json]`.
- **Identity:**
  - Rows match by UUID first.
  - The same UUID with different content is:
    - a **conflict** for mutable rows (session state, project settings);
    - **impossible** for append-only rows (revisions, runs), which are checked by hash.
  - Rows with different UUIDs are matched by natural identity, to find duplicates:
    - tests: title + steps hash;
    - knowledge: type + area + normalised title;
    - sources: origin + content hash.
- **Keys:**
  - Global key uniqueness is relaxed to per-project (§4.6). Today `projects`, `tests`, `areas`, `executions`, `test_sets`,
    `test_plans`, `bugs`, `trial_rounds` and `sessions.story_key` (0001/0003/0004/0013/0014) still have a global
    `UNIQUE(key)`.
  - Colliding imported keys get the next `seq`.
  - A `key_aliases(project_id, kind, old_key, new_key, bundle_id)` table keeps old keys resolvable in the CLI, the
    UI and text links.
- **Knowledge, never last-write-wins:**
  - incoming revisions append to the item's chain;
  - when both sides changed a confirmed rule, the incoming one becomes a **pending proposal** (Phase 4);
  - duplicates become a "possible duplicate" suggestion.
- **Dry run:**
  - prints and saves an `import_preview` artifact with the categories: create, already present, append (new
    versions), possible duplicates, conflicts that need a decision;
  - the real import requires a decision for every conflict (`--decisions file.json`, or answered in the UI).
- **Transactions:**
  - one transaction per project;
  - an `imports(bundle_sha, project_id, applied_at)` table makes re-running the same bundle a no-op.
- **Acceptance:**
  - two local databases of the same project, with overlapping and conflicting edits, import into one;
  - the preview is correct, no confirmed rule is lost, and a re-import is idempotent;
  - tests: scenario fixtures for each preview category.

## What exists that Phase 6 builds on

- **Bundle** (`plugin/assay/bundle/`):
  - `format.py`: BundleReader/BundleWriter, confined member names, per-part sha256, a 64 MiB line cap.
  - `backup.py`: registry-driven, referenced users only, `omitted_refs` / `omitted_rows` counted, a secrets pass.
  - `restore.py`:
    - flow: verify parts → schema guard → empty-target guard → one REPEATABLE READ transaction → verify counts and
      blob hashes → also check that other projects are unchanged;
    - rows are inserted through `jsonb_populate_recordset`, and column names are checked against
      `information_schema`;
    - users are remapped through `pg_constraint` FKs;
    - **Import should reuse restore's machinery, not copy it** (`_Table`, the users remap, the self-referencing
      insert order, `_check_manifest`).
  - `transforms.py`: per-version upgrades, plus `NO_TRANSFORM_NEEDED` (dict, number → reason). A guard test requires
    every migration above 30 to be in one of the two.
- **Table registry:** `plugin/assay/storage/registry.py`.
  - `TABLES` (scope, `project_sql`, parents, key), `EXCLUDED`, `restore_order()`.
  - Guard tests: every table is classified; `project_sql` is verified row by row on two projects; self-references
    are pinned to the four known ones.
- **Knowledge (Phase 4):**
  - `knowledge_revisions` has `pending`, `basis`, a decision (`decided_by`/`decided_at`/`decision_note`) and planned
    fields.
  - The `knowledge_current` view (`SELECT *`) must be re-created if a migration adds a column to
    `knowledge_revisions`.
  - Proposals against a confirmed rule are side revisions (`pending = true`), accepted or rejected only by the main
    session or the user.
  - Accepting a stale proposal raises `Conflict`.
- **`assay kb check`** (`plugin/assay/service/kbcheck.py`, `KbCheckMixin.kb_check`) is read-only and saves a
  `kb_check` artifact.
  - **Duplicates:** pairs of current items in the same (type, area) group.
    - The score is pg_trgm `similarity(title + body)` ≥ `DUP_TRGM = 0.6`, falling back to lexeme Jaccard ≥
      `DUP_LEXEME = 0.6` when pg_trgm is missing.
    - Limits: `MAX_DUP_PAIRS = 200`; groups larger than `DUP_GROUP_LIMIT = 500` are skipped and reported.
  - **Contradictions** (only with evidence, never textual):
    - `_kb_run_contradictions`: a rule step failed in a linked test's latest official run. A planned or
      flag-explained failure goes to "seen in run" instead.
    - `_kb_ref_contradictions`: agent-opened `contradicts` refs to a rule that is not disputed.
  - **Outdated:** `_kb_outdated`.
- **Agents never approve or decide.** Destructive commands are main-session or user only. `restore`, `backup` and
  `db use` are in the subagent deny list (`plugin/assay/policy/gates.yml`). Add `import` (at least the non-dry-run
  form) there too.

## Prerequisites flagged by the Phase 5.1 final review

1. `test_area_events.id` is a bigserial, not a UUID. Restore renumbers it, so a merge cannot match those rows by
   UUID. Give it a UUID (migration) or a natural key.
2. `restore._check_manifest` checks table names against the target schema **before** transforms run, so a transform
   cannot rename a table. This matters if Phase 6's key relaxation renames or reshapes tables.
3. The `--confirm` for a replace by uid must name the target's own key (done). When key uniqueness becomes
   per-project, check that every lookup "by key" in restore, the CLI and the UI is scoped to a project.

## Points to settle in the brainstorm

The user specifically wants to dig into the **duplicate and contradiction questions in knowledge**. Treat those as
the main topic, not a confirm-only list.

1. **Possible duplicates across two databases.**
   - The spec's natural identity is "type + area + normalised title". But two people often name the same rule
     differently, or file it under different areas, and the area keys themselves may differ between the databases.
   - Options:
     - **(a)** exact normalised-title match only;
     - **(b)** reuse `kb check`'s similarity, run across the incoming bundle and the target, on title + body, with or
       without area grouping;
     - **(c)** let an agent judge the candidate pairs.
   - Where does a "possible duplicate" go?
     - The spec says "suggestion". The `kb_check` artifact exists today, and `area_suggestions` exists for areas.
     - There is no knowledge-suggestion record. Decide whether to add one, or to use refs with
       `rel = 'duplicates'` (already in `REF_RELS`).
   - What does resolving it do? Options: merge the chains, mark one superseded, or keep both and link them.
2. **Contradictions.**
   - Today a contradiction is only evidence-backed: a failed run, or an agent's `contradicts` ref.
   - Merge creates a new kind: two rules, one from each side, that say incompatible things. Example: "price must be
     positive" against "price may be 0 for free items".
   - The spec covers only "both sides changed the same confirmed rule, so the incoming one is a pending proposal".
   - Decide:
     - should the import preview look for contradictions between **different** items?
     - if so, how: a heuristic, or an agent reviewing candidate pairs?
     - does a found contradiction block the import, or only open a question (with the evidence attached, as Phase 5
       now supports)?
   - Agents may flag but never decide.
3. **Conflict decisions.**
   - The format of `--decisions file.json`.
   - The UI flow for answering conflicts. UI writes need cookie + same Origin + `X-Assay: 1` via `POST_ROUTES`.
   - Can a partial set of decisions be saved and resumed?
4. **Mutable rows.**
   - What counts as "mutable" (session state, project settings, area revisions?).
   - The per-table policy for a UUID that matches with different content. It probably belongs in `registry.py` as a
     new field.
5. **Relaxing global key uniqueness.**
   - One migration for all key columns, or table by table?
   - The `key_aliases` lookup order in the CLI, UI and text links.
   - Check every `where key = %s` that assumes global uniqueness.
6. **Split.** This is likely big enough for 6 / 6.1. For example:
   - 6: key relaxation + `key_aliases` + identity matching + preview + idempotent import of non-knowledge rows;
   - 6.1: knowledge merge (duplicates and contradictions, pending proposals, the decisions UI).

## How the user works

- **Process:**
  1. brainstorm;
  2. a design or addendum in `docs/superpowers/specs/`, committed with `git add -f`;
  3. a plan in `docs/superpowers/plans/` (gitignored, stays uncommitted) via superpowers:writing-plans;
  4. the user reviews it;
  5. subagent-driven execution in a sibling worktree, e.g. `/Users/dianaandre/git/qa-helper-phase6`.
  - The user often says "go autonomous": run the whole plan through review and the full suite without stopping,
    ledger every ruling, and list the rulings at the end.
- **No AI attribution** in commits or PRs: no Co-Authored-By, no "Generated with".
- **Lean checks:**
  - focused tests per task;
  - the full suite (about 9½ min) only at milestones and at the end;
  - Sonnet task reviews, pairing two tasks;
  - Opus for the final review of each part, and as implementer for safety-critical, judgment-heavy tasks (as with
    restore);
  - one fix wave after each final review, then one scoped re-review.
- **Tests:** `cd plugin && /Users/dianaandre/git/qa-helper-public/.venv/bin/python -m pytest <files> -q`.
  - Run `test_ui_page.py` only with `-k`.
  - Subagents use this venv and never create their own.
- **The installed Assay gate also applies to subagents.**
  - It blocks heredocs, `python -c`, and `assay backup|restore|db use|evidence attach` in shell commands.
  - Tell implementers to write files with Write/Edit, and to test gated commands in-process through the `run_cli`
    fixture or the Python API.
- **Ask before any push or PR.**
  - "Push and merge" means: push, open the PR, merge with a merge commit.
  - CI shows red for billing reasons; say so.

## Suggested first step for the new session

1. Read this file, spec §11.3, §4.6 and §12 (Phase 6), and `plugin/assay/service/kbcheck.py`.
2. Skim `plugin/assay/bundle/restore.py` and `plugin/assay/storage/registry.py`.
3. Brainstorm with the duplicate and contradiction questions (points 1–2) first, then the rest.
4. Write the design addendum and then the plan, and suggest a 6 / 6.1 split.

## Status after 6.0 / 6.1 (0.6.1)

- **Shipped:**
  - 6.0 (0.6.0): per-project keys with `key_aliases`, archive and retire, pair marks, `kb check` marks.
  - 6.1 (0.6.1): `assay import` (a bundle file or `--from local|previous`, `--map SRC=DST`, `--into-project`,
    `--dry-run`, `--decisions`), one transaction per source project, idempotent by UUID, marks for duplicates and
    contradictions, the source archived after its own commit, the `db use` report (projects here and left,
    suggestions, a missing active project), `db status` listing imported archives, UI redirects for old keys
    (tests, areas, sets, plans, bugs) and the import preview as tables.
  - Acceptance: `plugin/tests/test_phase6_e2e.py` (two people, two databases created inside server B, a shared
    database on server A; later bundle with a decided conflict; same-database merge).
- **Found while accepting 6.1 and fixed:** a bundle re-imported after one of its areas had been folded onto a target
  area was refused ("append-only rows differ", `test_area_events.area_id`). `merge_plan._rows` now defers that refusal
  to `build_plan`, after `_areas` has re-judged the rows that point at a folded area.
- **Tuning:** no user bundles were provided, so the thresholds were checked on the acceptance fixtures only (lexeme
  method; the test server has no pg_trgm): same-area floor 0.6 marks a reworded rule at 0.74 and a contradicting
  one at 0.87; the cross-area floor 0.75 marks an identical rule in another area (1.0) and leaves a loosely related one
  (0.63, which the same-area floor would have marked) unmarked; test floor 0.7 marks identical tests. Re-check
  `DUP_*_CROSS_AREA` and `TEST_DUP` in `kbcheck.py` on real data (the trgm scale differs from the lexeme one) after
  the first real cut-over.
- **Known limits:**
  - `--from` carries no decisions: a conflict sends you to the file route (backup, import FILE --decisions, archive by
    hand).
  - A file import never archives the source database's project; only `--from` does.
  - The same-database merge needs the bundle's project uid to be in this database.
- **Next (6.2):** the agent pass over open `possible_duplicate` marks (relabel to `possible_contradiction` with a
  reason; never dismiss, close, retire or revise), run on request.
