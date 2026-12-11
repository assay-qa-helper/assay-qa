# How knowledge grows

Most QA tools forget everything between sessions. Assay keeps a knowledge base of how your product is supposed to
work — and treats it like code: sourced, reviewed, versioned and checked for rot.

## Where knowledge comes from

- **Stories and bugs.** Analysing or grooming a story reads it from your tracker, checks it against what Assay
  already knows, and proposes the rules it implies. Each story is kept as a snapshot, so later changes are visible.
- **Documents.** "Load docs from ./specs" takes Markdown, text, CSV, HTML and Word files; Confluence pages and
  YouTrack articles come in by id or link, with their sub-pages if you want. An existing Markdown knowledge base can
  be imported as a whole.
- **People.** "Interview me about sharing" asks a product expert focused questions and records the answers as
  sources.
- **The app itself.** Exploration walks the application — safely: it looks, never deletes, pays or invites — and
  records pages, roles, workflows and business objects, each quoting what was on screen. The app is mapped into
  areas (Cart, Checkout, Sharing) you confirm.
- **Pull requests.** A PR review uses everything above, and the answers people give in the PR thread feed back into
  the next review.

## Every rule shows its source

A rule in Assay quotes the document, story snapshot, interview answer or screen it rests on. When two sources
disagree, Assay does not pick one: it opens a question for a person. Tests cite the rules they check, so you can see
which tests depend on which knowledge.

## People decide what counts

Assay proposes; people confirm. Knowledge starts as a proposal, tests start as drafts, bugs start as drafts, PR
comments are posted on your yes (or by the CI workflow, never by the AI itself). Hooks enforce this: a helper agent
cannot approve its own work or write to the tracker before you said yes.

## Keeping it current

Knowledge that is never maintained turns into folklore. Assay keeps it honest:

- **Planned knowledge.** A story that changes behaviour gets a *planned* revision of the rule. It becomes current
  when the story ships (`kb activate`), so tests and reviews follow the product, not the backlog.
- **Revisions, not overwrites.** Every change to a rule is a new revision; the history stays. Retired rules leave
  current knowledge but remain on record, optionally pointing to the rule that replaced them.
- **Health checks.** `kb check` finds rules that look like duplicates, rules that contradict each other, rules whose
  source has a newer version, and tests that still cite retired rules. Each finding is a mark for a person to
  resolve — nothing is merged or deleted behind your back.
- **Re-exploration.** When an area of the app has changed, its explored pages can be marked stale so the next
  exploration visits them again.
- **Questions that get answered.** Open questions stay visible until someone answers them; the answer becomes part
  of the knowledge with its source.

## What you get from it

- Test design that starts from the documented rules, not from guesses — and says when an expected result only
  describes what the app does today.
- Pull-request reviews that judge a change against the story *and* everything the team already learned about the
  feature.
- New teammates who can read how a feature is supposed to work, with the source for every line.

Next: [Using Assay](using-assay.md) · [PR check in CI](pr-check.md) · [Integrations](integrations.md)
