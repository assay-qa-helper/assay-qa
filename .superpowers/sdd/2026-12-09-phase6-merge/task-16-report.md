# Task 16 report: db use report, acceptance, docs, 0.6.1

**Status:** DONE_WITH_CONCERNS (see Concerns). Version 0.6.1.

## Commits (branch feature/phase6-merge)
- 0230d3e db use report, missing active project, db status imported archives
- (next) alias redirects with project, area filters and get_artifact follow aliases, db switch summary in the UI, import preview tables
- fix(import): re-import after an area was folded no longer refused
- test: Phase 6.1 acceptance on three independent databases
- 2e3d9d8 docs: cut-over procedure, handover status, version 0.6.1

## Implemented
- `dbswitch.use()` adds `projects.here/left` (key, name, tests, knowledge, archived, archive_note), `active_project_missing`, `suggestions` (key match, then name match, then `=new`), `left_unreadable` (never fails the switch). `db status` has `imported` (projects archived with an `imported into`/`merged into` note).
- `_common.project_key`: a configured active project that does not exist refuses with the exact brief message.
- UI: `/api/db/report`; a banner shown once when the address differs from localStorage (`assay.lastDb`; blocked storage is harmless); import_preview/import_applied artifacts render rows-by-table, conflicts, renumbered keys, omitted.
- Carried 6.0 items: `alias_redirect` returns `{redirect, project}`; test, area, set, plan and bug pages redirect via a shared `useAliasRedirect` (the regex project derivation is gone); `list_tests(area=)`, `list_knowledge(area=)`, `list_frontier(area=)` follow area aliases (`_area_filter_key`); `get_artifact(old key)` follows the `artifact` alias.
- Docs: README cut-over (7 steps), handover "Status after 6.0 / 6.1" (added with `git add -f`), versions 0.6.1.

## Bug found in earlier code (fixed)
Re-importing a bundle after one of its areas was folded onto a target area was refused ("append-only rows differ", `test_area_events.area_id`): `_rows` refused before `_areas` could re-point references. This breaks "a later bundle of the same source" and "re-import is a no-op" whenever areas fold. Fix: `_rows` adds provisional `refused` rows; `build_plan` raises for any left after `_areas`. Regression test `test_reimport_after_an_area_was_folded_is_a_no_op` (RED first, then green; merge_plan/import_apply/knowledge plan tests all pass).

## Acceptance (`plugin/tests/test_phase6_e2e.py`, 3 tests)
Databases: server A target; two source databases created with CREATE DATABASE inside server B and dropped afterwards.
1. `test_two_people_import_into_a_shared_database`: db use report and suggestions for both people; missing-active-project refusal; dry runs (create, map/area fold, omitted area history, renumber of tests/area/session, 5 marks planned, no writes); agent gate allows `--dry-run` only; Alice `SHOP=new`, Bob `WEB=SHOP`; sources archived with exact notes; `db status imported`; every confirmed rule's history identical to its source; marks for identical, reworded, contradictory (both rules unchanged and confirmed, plus a mark: Review Focus 4), cross-area identical and the overlapping test; loosely related rules unmarked; old keys through CLI notice, UI redirect with project, markdown export, area filter, `get_area`; dismiss one mark and `kb check` records nothing and the pair stays dismissed; re-import of both pre-cut-over bundles changes nothing; `--from` refuses the archived sources; writes to the archived sources refused (CLI and service).
2. `test_later_bundle_appends_and_a_conflict_is_decided`: preview shows already_present, create, one conflict; `--from` refuses with the file route; file import refused without a decision, applied with `take_incoming`, repeated = already_imported.
3. `test_project_merged_inside_the_shared_database`: same-database merge archives the old project (`merged into SHOP on <date>`), fresh ids and next keys, marks against the originals, nothing importable into the archived project.

## Tuning outcome
No user bundles were provided, so thresholds were validated on the acceptance fixtures only (the test server has no pg_trgm, so the lexeme scale): same-area 0.6 marks a reworded rule (0.74) and a contradicting one (0.87); cross-area 0.75 marks an identical rule (1.0) and leaves a related one (0.63) unmarked; test floor 0.7 marks identical tests. Values unchanged (0.75, 0.7). The trgm scale on real data is unchecked.

## Judgment calls
- A third Database object is opened in `use()` for the report, so an existing test counting validation connections now expects 3.
- Importing a file never archives the source database's project (existing design); documented.
- Handover file lives untracked in the main repo; copied into the worktree and force-added there.

## Full suite
1807 passed, 2 skipped in 704.29s (0:11:44). No failures.

## Concerns
- Cross-area/test thresholds are validated only on fixtures.
- The re-import fix changes when append-only refusals are raised (end of `_areas` instead of `_rows`); behaviour for real corrupted bundles is unchanged.

## Fix section (review round)
Command for all: `cd plugin && python -m pytest tests/test_dbswitch.py tests/test_phase6_e2e.py tests/test_merge_plan.py tests/test_import_apply.py tests/test_ui_server.py -q` -> `155 passed in 99.06s`.
1. The db report opens inside its guard and never starts or migrates: `use()` and `ui_report` pass openers to `report()`; a local database is attached with a budgeted `Database.open` (`ATTACH_BUDGET_MS`, which never starts the server or migrates); a failure becomes `left_unreadable` (or `here_unreadable`) and the switch result is still returned. RED: `pytest tests/test_dbswitch.py -k "opening_a_database or attaches_to"` -> 2 failed (KeyError `left_unreadable`; the left local database was opened unbudgeted). GREEN: tests/test_dbswitch.py `24 passed`. Tests: `test_report_opening_a_database_failing_never_fails_the_switch`, `test_report_attaches_to_the_local_database_without_starting_or_migrating_it` (the switch and `ui_report` both end on a budgeted open).
2. Acceptance re-import check: `_snapshot` holds count and md5 of the content of every table; compared before and after the re-import loop (ignoring only artifacts, artifact_versions, imports); the dismissed-mark status and both sources' confirmed-rule histories are asserted again after it. It passed at once (nothing new found): `test_phase6_e2e.py` `3 passed`.
3. README step 4 now says to unarchive the source first (db use previous, project unarchive SHOP, switch back) or use the file route.
4. The `_areas` history loop skips rows whose action is `refused` (a guard; no natural fixture makes a folded area's own revision row refused, so no separate test).
5. Negative test `test_row_pointing_at_a_folded_area_with_another_changed_column_is_still_refused` (target `test_area_events.action` altered, re-import refused naming it): passes at once, as the refusal was already kept; it pins that behaviour.
