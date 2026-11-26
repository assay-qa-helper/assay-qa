# Example: Acme Notes

A synthetic notes app used in Assay's documentation and tests. It has one story,
`ACME-12` ("Share a notebook with a teammate"), and one documentation page, `docs/sharing.md`.
The story leaves one rule open on purpose: can an editor re-share a notebook?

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
