# Example: Acme Notes

A synthetic notes app used in Assay's documentation and tests. It has one story,
`ACME-12` ("Share a notebook with a teammate"), and two documentation pages, `docs/notes.md` and
`docs/sharing.md`. The story leaves one rule open on purpose: can an editor re-share a notebook?

## The running app (for trying Assay end to end)

A real, runnable version lives in its own private repository, `assay-qa-helper/acme-notes-demo`:
`git clone` it, then `python3 server.py` (http://127.0.0.1:8765, users `olivia@acme.test`,
`eddie@acme.test`, `mia@acme.test`, `otto@acme.test`, password `demo`; no dependencies). `main` has
seven known bugs; pull request #1 is ACME-12 half done. What a good run should find is in
`ANSWER-KEY.md` — for the people grading, never for the agents.

To try Assay on it: create a project (`assay project create ACME --name "Acme Notes"`), add the
environment `local=http://127.0.0.1:8765` (exploration allowed), ingest `docs/`, and add the clone as
a code repo (`code.repos.app.path <clone>`, `code.repos.app.remote assay-qa-helper/acme-notes-demo`)
for "check PR 1".

## Walkthrough (solo mode)

In Claude Code, with the plugin installed and `/assay:setup` done:

1. **Teach it the product.** "Load docs from examples/acme-notes/docs/sharing.md". Assay
   stores the page as a source and proposes rules that quote it exactly.
2. **Analyse the story.** "analyse ACME-12". It fetches the story from your tracker, checks it
   against what it knows, and opens a question for the editor re-sharing rule. You approve the
   analysis.
3. **Design tests.** "create tests for ACME-12". It proposes a scope, drafts tests, has them
   reviewed, and you approve the ones you want.
4. **Run them.** "run tests ACME-T1 on local". The test executor drives the browser with the
   driver your company allows (Playwright MCP or Playwright CLI), attaches a screenshot to each step,
   and records the run.
5. **Hand over.** A teammate asks "show the last run of ACME-T1". They see the exact test version
   that ran, the knowledge it relied on, what was observed and the evidence, even after the test
   has changed.

Without a YouTrack instance, `plugin/tests/test_end_to_end.py` plays the same path against a local
stand-in that serves `youtrack-ACME-12.json`.

## Without a story

For a feature that has no story, such as notebook sharing as it already exists:

1. **Roles and sessions.** During setup, add a `member` role and log in once as that member on
   `staging`; Assay saves the browser session.
2. **Explore.** "learn the sharing area". Assay shows the environment, role, budget and safety
   settings and waits for your yes. It then visits the notebook and share pages as the member, records
   what each shows word for word, and proposes a page ("Share dialog"), a role rule ("members see no
   Share button") and a question where the docs disagree.
3. **Review.** It shows the Sharing area's proposals grouped by type; you confirm the area in one step,
   leaving out anything you are unsure of.
4. **Explore and test.** "explore and test the sharing feature". It drafts tests from what it saw,
   trial-runs them, and shows which expected results rest on the sharing document and which only
   describe today's behaviour. You approve the good ones; observed-only tests need an explicit
   acknowledgement.

`plugin/tests/test_exploration_e2e.py` plays this path with the CLI alone.
