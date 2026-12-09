# Phase 5 addendum: open points, evidence beyond runs, 5 / 5.1 split

Date: 2026-12-09. This adds to `2026-12-07-post-dogfooding-design.md`, which stays binding: §11.1, §11.2,
§12 "Phase 5", §13 and §14. Only the points settled in the Phase 5 brainstorm are recorded here.

## Why

- Phase 5 makes Assay's data portable: switch between the local and a remote database, keep evidence
  inside the database, and back up and restore whole projects.
- New from dogfooding: **an open question should show the evidence behind it** (screenshots, page HTML).
  The person answering it then sees what the agent saw.
  - Today, evidence can only belong to a test run (`evidence.run_id NOT NULL`).
  - The explorer never saves screenshots, so questions it raises while exploring have nothing to show.

## Split

- **Phase 5:**
  - switching (`db status`, `db use`);
  - evidence blobs;
  - evidence that doesn't belong to a run, and evidence on questions in the UI.
- **Phase 5.1:** backup and restore (the bundle).
- Why this split: blobs and "evidence beyond runs" reshape the same `evidence` table, so they go in one
  migration. The bundle then carries the finished shape and needs no special case.
- The version is 0.5.0 after 5.1. Phase 5 alone ships as 0.4.2, or bumps nothing if both merge together.
  The plan decides which.

## Settled points (the brainstorm confirmed the handover's recommendations)

1. **Bundle scope (5.1):**
   - `--project KEY` (repeatable) or `--all`.
   - Global rows (users) go in only when a bundled row references them, and they never carry credentials.
   - Refs whose other end lies outside the bundled projects are left out. The manifest counts them per
     relation (`omitted_refs`), and restore reports that count.
2. **Backfilling blobs:**
   - Existing evidence is copied into the database **lazily**. No migration reads evidence files.
   - `assay evidence sync [--project KEY]` copies every evidence file that has no blob yet. It reports
     what it copied, and which files are missing on disk with their rows.
   - `assay backup` and `assay db use remote` run the sync first.
   - `db use remote` refuses to switch if any evidence file is missing. It names the files, and
     `--allow-missing-evidence` overrides the refusal.
3. **"The UI works" acceptance (5.1):** an end-to-end test starts the UI server against the restored
   second pgserver instance. It opens a run page and fetches one evidence file (from the database, with no
   local cache), and opens a question with linked evidence.
4. **Bundle versions (5.1):**
   - a transforms registry keyed by bundle schema version;
   - Phase 5.1 ships the framework, the current version, and one synthetic transform used only by a test.

## Evidence beyond runs (Phase 5)

**Approach: A (chosen).**
- Evidence becomes a first-class record that a ref can point to.
- Rejected: **B**, a separate `question_evidence` table. It is a second way of linking things, and
  observations and bugs would each need their own table later.

**Schema (migration 0029, with the blobs):**
- `evidence.run_id` becomes nullable.
- `evidence.project_id` is added and backfilled from the run's test, then set `NOT NULL`.
- `evidence.agent_run_id` (nullable) is added, for provenance.
- A `CHECK` requires a run whenever `step` is set or `attached_after_run` is true.
- `evidence` joins the ref kinds (`REF_KINDS`, and the project lookup in `service/refs.py`).
- `evidence.path` stays as a cache hint only. The served file is always `evidence_dir()/sha[:2]/sha`, or
  the database.

**Blobs (spec §11.1), one builder call (mine):**
- Blobs are stored in chunks, so a 200 MiB video is never held in memory whole, let alone twice:
  - `evidence_blobs(sha256 PK, size_bytes, created_at)`;
  - `evidence_blob_chunks(sha256 FK, seq, data bytea)`, about 4 MiB per chunk.
- Writing evidence inserts the blob in the same transaction as the evidence row. If the blob already
  exists (same hash), nothing new is stored.
- `evidence_file()` returns the cached file if it exists. Otherwise it streams the chunks into the cache
  through a temporary file and a rename, and returns that.
- Local mode writes both the file and the blob.

**Commands:**
- `assay evidence add <file> --label "…" [--kind screenshot|page_html|…] [--agent-run ID] [--project KEY]`:
  - stores the evidence without a run and returns its id;
  - applies the same preparation as run evidence (HTML redaction, console filtering, size limit);
  - subagents may use it, because it decides nothing.
- Evidence is linked with the existing command `assay ref add question:<id> evidence evidence:<eid>`,
  which also works for `source:<observation id>`.
- `assay question open … --evidence <eid>` (repeatable) is a convenience that adds the same refs.
- `assay evidence attach` stays main-session only.

**The UI: evidence on a question.**
- Where the evidence comes from:
  - evidence refs on the question itself;
  - evidence of runs the question refs (a run with a step shows that step's evidence first);
  - evidence refs on sources the question links (through `question_links` or refs).
- The list is deduplicated by evidence id.
- Shown on the Approvals inbox question row and on the session page's questions list, as a strip of
  thumbnails with labels:
  - up to 6, then "+N more";
  - each opens the existing evidence viewer;
  - page HTML stays sandboxed.
- One API read returns the evidence list for many questions in one batch, not one read per question.

**Skills:**
- Explorer: when opening a question or recording an observation that a picture explains, take a
  screenshot, run `evidence add`, and pass `--evidence` (or `ref add` for an observation).
- Test executor: questions it opens about a run already ref the run, so no change is needed.

## Switching (Phase 5), as in spec §11.1

- `assay db status` shows mode, redacted URL, server version, schema version, project count, and the
  database size including blobs.
- `assay db use local | remote --url … | previous`:
  - validates first (connect, server version, migrations applicable, temp table);
  - never moves data;
  - stores `database_previous`.
- The status line and the UI top bar show the mode, plus the remote host when remote.
- The status line keeps its hook budget: it never connects to a remote database for the size.
- Never fall back silently to the other database.
- Gates:
  - `db use`, `backup` and `restore` are main-session only, in the subagent deny list and tested in
    `test_hooks.py`;
  - `restore --replace-project` is destructive.
- A table registry test (5.1 needs it, so build it in 5) fails when a table is not classified as
  project-scoped (and through which parent), global, or excluded.

## Not in scope

- Merge (Phase 6). The bundle keeps UUIDs, `projects.uid` and a per-part sha256 so that merge can build
  on it later.
- Switching the database from the UI. The UI only shows status.

## Separate, before Phase 5: a precondition is not a failure

- Run JETPROFILE-T90 failed with every step passed. Its only observation was that the license had
  expired at midnight.
- The root causes:
  - the executor skill's catch-all ("anything observed but not clearly a failure → `fail`") won over its
    rule for wrong test data;
  - `finish_run` accepts a `fail` with all steps passed plus one observation.
- The fix goes on its own branch:
  - the skill: an unmet precondition is `data_issue` (or `blocked` when it can't be set up), never `fail`;
  - `finish_run` refuses a `fail` with all steps passed when an observation names a step ("step N …").
    That step must be recorded as failed instead.
  - A run-level `fail` (for example a console error, with no step at fault) stays allowed. The run page
    then says "No step failed: failed on run-level observations", so the verdict is never a puzzle.
  - Void the T90 run and re-run it with valid data. (This is my call: refusing every all-passed `fail`
    would also block real run-level findings.)
