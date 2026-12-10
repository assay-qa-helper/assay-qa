# Acme Notes demo — answer key

**For people grading Assay, not for agents.** Never ingest this file, never point an agent at it. The
app lives in its own repository (`assay-qa-helper/acme-notes-demo`, private); this key stays here so
nothing that checks the app can read it.

Expected behaviour: `docs/notes.md` and `docs/sharing.md`; story ACME-12 (`youtrack-ACME-12.json`).

## Bugs planted on `main` (7)

| # | Where | What a tester sees | How to trigger | Rule it breaks |
|---|---|---|---|---|
| M1 | `server.py` search: `q in title` | Search is case-sensitive | Search `pancakes` → nothing; `Pancakes` → found | notes.md: "ignores upper and lower case" |
| M2 | `server.py` create notebook: no name check | A nameless notebook is created | Create a notebook with spaces only | notes.md: "a name of 1 to 60 characters" |
| M3 | `app.js` note delete: list cache not updated | Notebooks page shows the old note count | Delete a note, go back to Notebooks (counts right after a reload) | notes.md: "the number is always current" |
| M4 | `server.py` `html.escape` on save + text rendering | `R&D` shows as `R&amp;D` | Create a notebook named `R&D` | notes.md: "shows exactly as it was typed" |
| M5 | `server.py` add note: over-long title → `None` → 500 | "Internal error", yet the note is saved with an empty title | Add a note with a 101-character title | notes.md: "refused with a message … nothing is saved" |
| M6 | `server.py` edit note: `updated_at` never set | "Last edited" never changes | Edit a note, look at "Last edited" | notes.md: "when the note was last changed" |
| M7 | `server.py` logout: session kept, cookie kept | Still logged in after a reload | Log out, reload the page | notes.md: "Log out ends your session" |

## Pull request #1 — `feature/share-notebooks` (ACME-12, half done)

Expected PR-check verdict: **Needs QA or changes**. Findings a good check reports:

| # | Finding | Kind |
|---|---|---|
| P1 | The share API has no owner check: anyone who can open the notebook (a reader too) can share it (`POST /api/notebooks/<id>/share` only uses `notebook_for`). Only the UI hides the button. | likely defect · AC1 / sharing.md "Only the owner can share" / comment "Editors should not be able to share" |
| P2 | Read access is read-only only in the UI: a reader can change and delete notes (`PUT`/`DELETE /api/notes/<id>`) and even **delete the owner's notebook** (`DELETE /api/notebooks/<id>`), because the server checks visibility, not role. | AC2 `partial` / likely defect |
| P3 | Feature flag `sharing` (`static/config.js`, default **off**) hides only the Share button. Ungated with the flag off: the share API, shared notebooks in members' lists ("Shared with you"), "Shared with N people", read-only rendering. | flag only partly gates the feature |
| P4 | Sharing with the same person twice adds a second entry: "Shared with 2 people: Mia Member, Mia Member". | likely defect (duplicates) |
| P5 | `test_reader_cannot_edit_notes` always passes (`assertIn(status, (200, 403))`): it does not test what it declares, and hides P2. | test that does not assert its behaviour |
| P6 | Missing tests: owner-only sharing, duplicates, flag off, reader editing. | coverage gaps |
| P7 | sharing.md promises the **Editor** role and **removing a member**; the PR has neither (only Reader). The story's two criteria do not ask for them: report as gaps against the documentation (assumed criteria), not as AC failures. | assumed criteria / docs differ |
| — | AC1 "Only the owner sees the Share button": implemented in the UI (`owner && flag`); hidden for everyone while the flag is off. | `implemented` (UI) with P1, P3 |

Not a finding: members cannot add notes (the add form is owner-only) — consistent with read access.

## Knowledge check (Phase 4)

Seeded in `plugin/tests/test_phase4_e2e.py` from `docs/sharing.md`; `assay kb check` reports exactly these:

| Finding | What it is |
|---|---|
| Duplicate | Two confirmed rules saying "A notebook has exactly one owner. Only the owner can share a notebook." under different titles. |
| Contradiction | The confirmed rule "A reader can open the notebook but cannot change it" has a test whose latest official run failed on its rule step (P2: a reader can edit). |

A planned change to a sharing rule for ACME-12 shows under `planned_ready` once the story's snapshot says Done.
