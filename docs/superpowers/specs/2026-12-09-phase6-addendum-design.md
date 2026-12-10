# Phase 6 addendum: non-destructive merge, marks, archive and retire, 6.0 / 6.1 / 6.2 split

Date: 2026-12-09. This adds to `2026-12-07-post-dogfooding-design.md`, which stays binding: §4.6, §5, §11.3, §12
"Phase 6", §13 and §14, except where this addendum says it amends them. It builds on the Phase 5 addendum
(`2026-12-09-phase5-addendum-design.md`) and on the bundle format and restore machinery delivered in Phase 5.1.

## Why

- **The real scenario.** Two people started Assay independently, each on a local database. A shared remote database
  now exists, and everything has to end up there, merged, with nobody's work lost.
- **Consequences:**
  - The two databases share **no UUIDs**: projects, areas, users, tests, knowledge and sessions were all created
    independently. "Same UUID, different content" is the rare case. The common case is **the same thing written
    twice**, with different wording and possibly under different area keys or project keys.
  - So **duplicates are the main event** of the merge, not an edge case, and most **contradictions** come out of the
    same candidate pairs: two rules about the same subject that say different things.
  - The merge is a **one-time cut-over** per person. After importing, nobody is meant to keep working on the local
    database (only by explicit unarchive). Repeat imports must be safe, but they are not a goal.

## Goals, non-goals, anti-goals

- **Goals:**
  - each person imports their own local database (or anyone imports a `.assay` file) into the remote, into an
    existing or a new project, with a dry-run preview first;
  - nothing is overwritten and no confirmed rule is lost;
  - likely duplicates and contradictions are visible as **marks** on both items, and people resolve them afterwards,
    in their own time;
  - agents never work on archived projects or retired knowledge;
  - re-importing the same bundle is a no-op.
- **Non-goals:**
  - continuous or two-way sync between databases;
  - a UI for answering same-UUID conflicts (CLI only in Phase 6);
  - automatic folding of duplicates, ever;
  - hard deletion of knowledge or projects.
- **Anti-goals (a failure even if it technically works):**
  - last-write-wins on knowledge, or any import that changes the text or status of an existing target row silently;
  - an agent resolving, dismissing or acting on a mark, or retiring or archiving anything;
  - marks that come back after a person dismissed them;
  - an agent still reading a retired rule, or writing into an archived project.

## Split and versions

- **6.0 Foundations.** Everything here is useful before any import exists:
  - per-project keys, `key_aliases` and the project-scoped lookup sweep;
  - project archive / unarchive;
  - knowledge retire / unretire;
  - the `marks` table, with its CLI, UI badges and resolve actions;
  - `kb check` writing marks (knowledge and tests);
  - prerequisite fixes: a UUID for `test_area_events`, transforms before `_check_manifest`'s table-name check.
- **6.1 Import.** The staging engine, `--into-project` / `--map` / `--from`, the preview, decisions, idempotence,
  archiving the source project, the `db use` report, and acceptance on two independent databases.
- **6.2 Agent pass.** The agent that relabels candidate pairs as possible contradictions; its skill wording; the
  amendment to §5 below.
- Versions: 0.6.0, 0.6.1, 0.6.2. Migrations start at 0031.
- Why this order: 6.1 writes marks, honours archive and keys, and relies on per-project keys; 6.2 needs marks to
  exist in numbers to be worth running.

## Approaches considered (for the import engine)

- **A. Staging schema, then merge in SQL — chosen.**
  - The bundle is loaded with restore's own machinery into a throwaway schema; matching runs as set-based SQL between
    staging and target; the result is a plan; the plan is the preview, or it is applied.
  - Postgres does the heavy work; similarity across the two sides is a join with `pg_trgm`; restore is reused, not
    copied, as the handover requires. Cost: managing and cleaning up a temp schema.
- **B. Python in memory.** One lookup per row against the target, plan built in Python. Rejected: per-row queries,
  cross-side similarity has to be pushed back into Postgres anyway, and restore's insert logic would be duplicated.
- **C. Restore into a hidden project, then merge project into project.** Rejected: rows whose UUID already exists in
  the target (repeat imports) cannot be restored alongside, and a second copy of the project would briefly sit in
  live tables where the UI and agents can see it.

## 6.0 Foundations

### Per-project keys (§4.6)

- **One migration** drops the global `UNIQUE(key)` on `tests`, `areas`, `executions`, `test_sets`, `test_plans`,
  `bugs` and `trial_rounds`, and replaces each with `UNIQUE(project_id, key)` (`UNIQUE(project_id, seq)` already
  exists). `sessions` already has only per-project uniqueness since 0015; the builder confirms nothing else is global.
- **Key shape.** Child keys carry the project prefix (`SHOP-T3`, `SHOP-B2`). An imported row always gets the
  **target project's prefix and the next `seq`** (`SHOP-T3` → `WEBSHOP-T58`), and an alias row records the old key.
  A "collision" is therefore not a string match: every imported key whose prefix or `seq` changes is renumbered.
  Keys written inside text (test steps, knowledge bodies, artifacts) are left as written and resolve through the
  aliases at lookup time.
- **`projects.key` stays globally unique.** It is the namespace for every other key. A new project whose key is taken
  gets the next free key (`SHOP` → `SHOP2`, …) and the preview says so.
- **`key_aliases(project_id, kind, old_key, new_key, bundle_id, created_at)`**, unique on
  `(project_id, kind, old_key)`. `bundle_id` is the `imports` row id (nullable in 6.0, which never writes aliases).
- **Lookup order** everywhere a key is resolved (CLI, UI routes, text links such as `SHOP-T3` in markdown): the key in the
  active / given project → `key_aliases` in that project → not found. A hit through an alias is reported once ("SHOP-T3
  is now WEBSHOP-T58") in CLI output and shown as a redirect in the UI.
- **The sweep:** about 100 `key = %s` lookups exist in `service/`, `ui/` and `bundle/`. Each goes through one
  project-scoped helper (for example `self._by_key(conn, kind, project_id, key)`); none may resolve a key without a
  project. A guard test fails on any new SQL that filters on a key column without `project_id`.
- **Restore** (5.1) keeps working: its by-key lookups (the `--confirm` target check, the replace-by-uid path) are
  scoped to the target project.

### Project archive

- `projects` gains `archived_at`, `archived_by`, `archive_note`.
- `assay project archive KEY --note …` / `assay project unarchive KEY`. Both are **user / main session only** and go
  on the subagent deny list in `policy/gates.yml`, beside `restore`, `backup`, `db use` and `import`.
- **Read-only for everyone while archived.** Every service write that touches the project is refused with one clear
  error naming the archive note. The check sits in the service layer (the base mixin), not in the CLI, so the UI and
  every command get it. Reads and `backup` still work.
- **Agents:** a session cannot be started in an archived project, and agent-run contexts refuse it even when the key
  is given directly.
- **Lists:** archived projects are hidden from `project list` and the UI picker by default; `--archived` / a "show
  archived" toggle shows them.

### Knowledge retire

- `knowledge_items` gains `retired_at`, `retired_by`, `retired_into uuid REFERENCES knowledge_items(id)` (nullable:
  an item can be retired without a survivor), `retire_note`.
- `assay knowledge retire ITEM [--into ITEM] --note …` / `assay knowledge unretire ITEM`. User / main session only,
  on the deny list.
- **Effect:**
  - the item leaves current knowledge: `knowledge_current` excludes retired items, so search, analysis context, test
    design context and `kb check` stop seeing it (the view is re-created; the history and item pages read revisions
    directly and keep working);
  - proposing to or revising a retired item is refused; only unretire works;
  - its page and history stay, with "Retired — merged into X" and a link;
  - test versions citing its revisions keep the link; `kb check` lists them under **outdated: cites retired rule →
    see X**;
  - its open marks are closed automatically (`status = 'closed'`, note "item retired").
- A retired item cannot be the `--into` target of another retire.

### Marks

- **What a mark is:** a flag on a **pair** of items of the same kind, meant for a human. It never changes either item.
- **Table** (sketch; the builder settles names and indexes):

  ```sql
  CREATE TABLE marks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects(id),
    subject_kind text NOT NULL CHECK (subject_kind IN ('knowledge','test')),
    a_id uuid NOT NULL, b_id uuid NOT NULL,         -- a_id < b_id, so a pair has one spelling
    label text NOT NULL CHECK (label IN ('possible_duplicate','possible_contradiction')),
    score real, method text,                        -- similarity and how it was computed (trgm, lexeme, exact)
    reason text,                                    -- required for possible_contradiction
    origin text NOT NULL CHECK (origin IN ('kb_check','import','agent','user')),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','dismissed','closed')),
    created_by uuid NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
    session_id uuid, agent_run_id uuid, import_id uuid,
    relabelled_by uuid, relabelled_at timestamptz,
    decided_by uuid, decided_at timestamptz, decision_note text,
    UNIQUE (subject_kind, a_id, b_id),
    CHECK (a_id < b_id)
  );
  ```

- **One row per pair, ever.** Detection skips a pair that already has a mark in any status, so a **dismissed pair is
  never raised again**. Relabelling updates the row (and records who and when); the history of a mark is its row plus
  the session/agent-run provenance.
- **Who can do what:**
  - create `possible_duplicate`: `kb check`, the import, the user;
  - relabel to `possible_contradiction` (with a reason): an agent (6.2) or the user;
  - dismiss (with a note) and close: **user / main session only**; `mark dismiss` is on the deny list.
- **Resolving** is done with the existing tools, then dismissing or closing the mark:
  - "not the same / no conflict" → dismiss;
  - "change one of them" → revise as usual (a confirmed rule gets a pending proposal); the mark stays open until
    someone closes it;
  - "same rule" → retire one into the other; the mark closes automatically.
- **CLI:** `assay mark list [--label] [--status] [--kind]`, `assay mark show ID`, `assay mark dismiss ID --note`,
  `assay mark close ID --note`, `assay mark relabel ID --contradiction --reason …`.
- **UI:** a badge on each item (Knowledge tab, item page, test page) — "possible duplicate of X" / "possible
  contradiction with X" — opening a side-by-side view of both items with Dismiss, Retire-into and Revise actions.
  UI writes follow the existing `POST_ROUTES` rules (cookie, same Origin, `X-Assay: 1`).
- **Agents read marks:** an open mark on an item an agent is using is shown in its context ("possible contradiction
  with K-…, unresolved"), so the agent can say so instead of silently picking one rule.
- **Relation to `refs`:** marks replace `refs(rel='duplicates')` for *suggested* duplicates. `kb check` already reads
  `duplicates` refs as "already linked"; it keeps treating them as such (an existing ref suppresses a new mark). The
  `contradicts` refs that agents open with questions stay as they are and stay evidence-backed findings.

### `kb check` writes marks

- `kb check` stays read-only for knowledge, but now **records** new duplicate pairs as `possible_duplicate` marks
  (origin `kb_check`) in addition to listing them in its artifact. It also checks tests (title + steps).
- **Areas:** pairs are compared within a (type, area) group as today, **and across areas with a stricter threshold**.
  The cross-area threshold, and whether pg_trgm or the lexeme method is used, are tuning left to the builder, to be
  validated against the two real databases before 6.1 is accepted.
- `MAX_DUP_PAIRS` and `DUP_GROUP_LIMIT` keep their meaning; pairs above the cap are reported, not marked.

### Prerequisites from the Phase 5.1 review

- `test_area_events` gets `uid uuid NOT NULL DEFAULT gen_random_uuid()`, unique, used for matching (the bigserial
  stays as the local id).
- `restore` runs bundle transforms **before** `_check_manifest` compares table names with the target schema, so a
  transform can rename or reshape a table.
- Every migration from 0031 on is registered in `transforms.py` or `NO_TRANSFORM_NEEDED` (existing guard).

## 6.1 Import

### Command

```
assay import (FILE.assay | --from local|previous)
             (--into-project KEY | --map SRC=DST ...)
             [--dry-run] [--decisions FILE.json]
```

- `--into-project KEY` works only when the bundle holds one project.
- `--map SRC=DST` (repeatable): `DST` is an existing project key or `new`. `new` creates a project with the source key
  if free, else the next free key. **Every project in the bundle must be mapped**; an unmapped one makes the command
  refuse (it never guesses). Project names and uids are ignored for matching.
- `--from local|previous` builds the bundle from that database on the fly (same backup code, temp file), so nobody
  has to run `backup` first. The target is always the current database.
- Merging two projects in one database is the same operation (`backup --project OLD`, then `import --map OLD=TARGET`)
  and is tested as a named scenario.
- `import` (both forms) is on the subagent deny list; agents may run `--dry-run` only.

### Engine (approach A)

1. **Verify and stage.** Verify the bundle's parts (5.1), apply transforms, check the schema, then load it into a
   schema `assay_import_<short sha>` with restore's `_Table` machinery and users remap. Users are matched to target
   users as restore does; unmatched users are created without credentials.
2. **Match** (set-based SQL, per mapped project):
   - **UUID matching is scoped to the mapped target project.** A bundled row whose UUID exists in the target
     database but under **another** project (the same-database project merge, or a re-import with a different
     `--map`) is a new row for this project: it gets a **fresh UUID**, and every FK, `refs` end and self-reference
     pointing at it is rewritten through one remap table in the staging schema. The other project is untouched.
   - **by UUID** — present in the target project:
     - `append_only` table: content hash equal → *already present*; different → **refuse the import** (corruption
       or tampering; the error names the rows);
     - `mutable` table: equal → *already present*; different → **conflict**;
     - `link` table: missing → *create*, present → *already present*.
   - **not by UUID** — *create*, with:
     - **knowledge revisions** of an existing item (same item UUID; a repeat import):
       - **fast-forward** — the target's head is a revision the incoming chain contains (the target did not move):
         the incoming revisions after it are appended as they are, with their versions and `supersedes` (*append*);
       - **diverged** — both sides added revisions after their last common one: only the incoming **head** comes in,
         renumbered after the target's highest version, `supersedes` pointing at the target's current revision,
         written as a **pending proposal** (`status = 'proposed'`, `pending = true`; §5) whatever its original
         status. The intermediate incoming revisions are not inserted; the `import_applied` artifact lists them with
         their text. So no incoming revision ever becomes the target's current knowledge without a decision;
     - **human keys** that collide in the target project → next `seq`, plus a `key_aliases` row (*renumber*);
     - **areas** matched by key, then by name (case- and space-insensitive): a match maps the incoming area onto the
       target area (no new row); otherwise *create*. For a folded area, the **target's name and policy win**:
       the incoming `area_revisions` and area-policy / area-review approvals are not inserted, and the preview lists
       them under *area history not imported* (with a note when the incoming policy differs). Rows that only point
       at the area (knowledge items, tests, `frontier_entries`, `test_area_events`) are re-pointed to the target area;
     - **sources** matched by origin + content hash → *already present* (citations point at the target source);
     - **knowledge and tests** compared against the target for **possible duplicates** (same similarity as `kb check`,
       across incoming × target only) → *mark*.
   - **projects** per `--map`.
3. **Plan.** One row per decision: `create | already_present | append | renumber | map | mark | conflict`, with ids,
   table, and a human summary. Conflict rows get a stable id (`C-<n>` derived from table + uuid).
4. **Dry run:** print the summary by category (create, already present, append, possible duplicates, conflicts that
   need a decision, renumbered keys, omitted refs), save the plan as an `import_preview` artifact in the target project
   (a new artifact kind), drop the staging schema.
5. **Apply:** recompute the plan (the target may have changed since the preview); refuse if any conflict lacks a
   decision; then, **one transaction per project**, insert in `restore_order()` with key remaps and area mapping,
   write aliases and marks, write an `import_applied` artifact (same content as the preview plus the outcome), insert
   the `imports` row, and drop the staging schema. A crash leaves at most a stale staging schema; the next import
   (and `assay doctor`) drops stale `assay_import_*` schemas.
6. **Idempotence:** `imports(id, bundle_sha, project_id, source_project_uid, applied_at, applied_by)`, unique on
   `(bundle_sha, project_id)`. A second run of the same bundle into the same project prints "already imported on …"
   and changes nothing.

### Mutable vs append-only: the registry field

- `registry.TABLES[t]` gains `merge: 'append_only' | 'mutable' | 'link'`. A guard test requires every non-excluded
  table to declare one.
- **What is compared.** Content hashes are taken **after** the user remap and FK remap, over a per-table column list
  that **excludes bookkeeping columns** (`updated_at`, `updated_by`, sync and cache columns; the registry lists them
  per table). Comparison is two-way (no common base is stored), so on a repeat import any difference in a compared
  column of a mutable row is a conflict; this is accepted because repeat imports are not a goal.
- Initial classification (the builder verifies each against the schema): `mutable` — projects (settings), sessions,
  areas, questions (status / resolution), test_sets, test_plans, executions, bugs, flag states; `append_only` —
  knowledge_revisions, test_versions, runs, step results, evidence, artifacts' versions, sources, citations;
  `link` — join tables (`question_links`, `bug_runs`, `bug_tests`, `test_version_knowledge`, `refs`, …).

### Decisions file

```json
{ "bundle_sha": "…", "decisions": { "C-1": "keep_target", "C-2": "take_incoming" } }
```

- Only conflicts need decisions. `keep_target` leaves the target row; `take_incoming` overwrites the **mutable**
  columns of that row and records the old content in the `import_applied` artifact.
- The file must name the bundle's sha; a mismatch refuses. Unknown ids refuse. Partial files are fine for a dry run
  (the preview shows which are still open) and refused for a real import. There is no saved partial state beyond the
  file itself.

### Archiving the source

- After a successful import **from a database** (`--from local|previous`), the source project is archived **in the
  source database**, note "imported into <redacted target> KEY on <date>". If archiving the source fails, the import
  stays applied and the output says how to archive by hand.
- Importing from a file never touches any other database.
- **Same-database project merge:** when the source project lives in the target database (`--from` the current
  database is not allowed; the file form is used), the import copies with fresh UUIDs (see Match) and then
  **archives the source project** with the note "merged into KEY on <date>", in the same transaction.

### `db use` report

- After a successful switch, `db use` lists the target's projects and the projects of the database just left (key,
  name, counts), says whether the active project exists in the new database, and suggests commands:
  matching key or name → `assay import --from previous --map SRC=DST --dry-run`; no match → `--map SRC=new`. It never
  copies anything.
- If the active project does not exist in the new database, project-scoped commands refuse with a clear message until
  another project is chosen.
- `db status` shows "imported into … on …" for archived-by-import projects.
- The UI shows the same summary after a switch.

### Acceptance (6.1)

- Two **independent** local databases (separate pgserver instances, no shared UUIDs) of "the same" project, with
  overlapping tests and knowledge (identical, reworded, contradictory, in different areas, with colliding keys), are
  imported one after the other into a third database:
  - the preview lists every category correctly (scenario fixtures for each);
  - no confirmed rule is lost and none changes text or status;
  - colliding keys are renumbered and resolve through aliases in the CLI, the UI and text links;
  - duplicate pairs are marked; dismissing one and re-running `kb check` does not bring it back;
  - re-importing either bundle is a no-op;
  - the source projects are archived in their databases, and agent commands there refuse.
- Plus: a same-database project-to-project merge; a repeat import of a later bundle from the same source (append and a
  conflict that needs a decision).

## 6.2 Agent pass

- An agent mode (in the existing `assay:test-reviewer` agent, or a `kb` mode of the knowledge skill — the builder's
  call) reads open `possible_duplicate` marks, in batches, and for each pair either:
  - relabels it `possible_contradiction`, with a reason that quotes both rules; or
  - leaves it as is (optionally adding a short note that the two look like the same rule).
- It never dismisses, closes, retires, revises or proposes. Its runs are recorded as agent runs with provenance on the
  marks it touched.
- It is run on request (after an import, or after `kb check`), never automatically.
- **Amendment to §5:** "No LLM-only contradiction flags are stored as findings" becomes "LLM-only contradiction flags
  may be stored as **marks** for a human to resolve; they are never findings, never block anything, and never change
  knowledge."

## Calls made in this addendum (check these)

1. `projects.key` stays globally unique; colliding new projects get the next free key.
2. Same-UUID conflicts are answered by file only; no conflict UI in Phase 6.
3. Marks are one row per pair forever; dismissed pairs never return.
4. Marks replace suggested `duplicates` refs; `contradicts` refs stay as evidence-backed findings.
5. Retire is a column on `knowledge_items`, not a new revision status.
6. Areas from the bundle are folded onto target areas with the same key or name.
7. An append-only row whose content differs under the same UUID refuses the whole import.
8. The source project is archived after a `--from` import; a file import touches nothing else.
9. Cross-area duplicate comparison uses a stricter threshold, tuned on real data.
10. The agent pass is on request only.
11. Imported keys always take the target's prefix and next `seq`, with an alias; text keeps old keys.
12. A same-database project merge copies with fresh UUIDs and archives the source project.
13. A diverged knowledge chain brings in only the incoming head, as a pending proposal; intermediate revisions are
    listed in the artifact, not inserted. A fast-forward chain is appended as is.
14. A folded area keeps the target's name, policy and history; the incoming area history is reported, not imported.
15. Hashes are taken after remapping and skip bookkeeping columns; mutable differences are two-way conflicts.

## Left to the builder

- Table and column names beyond those fixed here; indexes.
- The exact similarity thresholds (within area, across areas, tests).
- Where the agent pass lives (reviewer agent vs knowledge skill mode).
- The UI layout of the side-by-side mark view and the badges.
- How the preview is laid out in the terminal.
