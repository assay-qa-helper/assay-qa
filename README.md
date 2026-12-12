# Assay

**The QA assistant that learns your app with you — and keeps that knowledge current.**

Every story you analyse, every document you load, every page it explores and every pull request it checks teaches
Assay a little more about how your product is supposed to work. It remembers it with the source it came from, asks
when something does not add up, and notices when what it knows has gone stale. The longer your team uses it, the
sharper its test design and its pull-request reviews get.

- **Grows with you.** Stories, docs, Confluence pages, interviews and its own exploration of the app become product
  knowledge — every rule quoting where it came from. [How knowledge grows →](docs/how-knowledge-grows.md)
- **Stays current.** Knowledge planned for a story goes live when the story ships; duplicates, contradictions and
  rules whose source changed are flagged; stale parts of the app get explored again.
- **Never guesses.** Gaps become questions for a person. Nothing counts until someone approves it: knowledge, tests,
  bugs, comments.

## How it works

1. **Learn** — "analyse ACME-12", "load docs from ./specs", "explore the sharing dialog". Assay reads, explores and
   proposes knowledge; you confirm it.
2. **Test** — it designs test cases from what it knows, you approve them, it runs them in the browser with a
   screenshot per step, video, console and network evidence.
3. **Check pull requests** — "check PR 45", or automatically in CI: is this change safe to merge without manual QA?
4. **Keep current** — answers, shipped stories and new findings update what Assay knows, with every revision kept.

## See it on a real pull request

Assay reviews a pull request against its story and posts one short comment — only what is wrong:

```markdown
## ❌ Needs QA or changes — RND-915
4 of 8 criteria met · 5 defects (4 criteria not met, 1 other) · 8 tests missing · 1 regression risk

### Since the last review
- Criterion 5 → fixed (`server.py:246`)

### Defects
**Criteria not met**
**4.** At most 3 pins, the 4th returns 400 — off by one: with 3 notes pinned, pinning a 4th returns 200 (`server.py:251`)
**Other**
**1.** PUT with `{"title": "   "}` returns 200 and saves an empty title; this commit removed the check (`server.py:253`)
```

Developers can answer in the thread. Assay reads the replies on the next run — and even a reply from a trusted
teammate does not wave a finding away when the code says otherwise. See the review, the answered question and the
re-review after a fix on the [demo pull request](https://github.com/assay-qa-helper/acme-notes-demo/pull/7).

## Quick start

In Claude Code:

```
/plugin marketplace add assay-qa-helper/assay-qa
/plugin install assay@assay
```

Answer the install questions (your tracker, browser driver, test environments), start a new session, then say
"analyse <a story key>". Details: [Install](docs/install.md).

## Azure Pipelines PR check

For Azure Repos, copy [`ci-templates/azure-pipelines/assay-pr-check.yml`](ci-templates/azure-pipelines/assay-pr-check.yml)
into your repository and create a pipeline from it. It runs the same PR check as the GitHub Action and posts the
verdict as a pull request comment.

**Variables** (pipeline variables; mark the secrets as secret, and map them in `env:` as the template does):

| Variable | Needed | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | yes, secret | without it the check is skipped with a warning |
| `ASSAY_TRACKER`, `ASSAY_TRACKER_ACCESS`, `ASSAY_TRACKER_URL`, `ASSAY_TRACKER_PROJECT`, `ASSAY_PROJECT_KEY` | for story context | your tracker settings |
| `ASSAY_TRACKER_TOKEN` | secret | the tracker token |
| `ASSAY_DATABASE_URL` | optional, secret | the team's shared knowledge database |
| `ASSAY_ON_REPLY`, `ASSAY_ACCEPT_FROM` | optional | how replies in the thread count, as in the GitHub Action |
| `ASSAY_REF` | optional | the Assay branch or tag; set in the file, default `main` |

**Trigger.** Azure Repos ignores `pr:` triggers. A project admin adds a Build validation branch policy on the
target branch (Repos, Branches, Branch policies) that runs this pipeline. Draft pull requests do not trigger it.

**Permissions.** Grant `<Project> Build Service (<org>)` (or `Project Collection Build Service (<org>)` when "Limit
job authorization scope" is off) the "Contribute to pull requests" permission on the repository and the
"View work items" permission on the area.

**Your own pipeline.** To keep your own pipeline, declare this repository under `resources.repositories` and use
[`steps.yml`](ci-templates/azure-pipelines/steps.yml) as `template: ci-templates/azure-pipelines/steps.yml@assay`.
`type: github` needs a GitHub service connection in your project; the exact block is in the template's comments.

The Assay steps never fail the pipeline: they run with `continueOnError`, and the output is published as the
`assay-pr-check` artifact.

## Read more

- [How knowledge grows](docs/how-knowledge-grows.md) — where Assay's knowledge comes from and how it stays current
- [Install](docs/install.md) — prerequisites, setup, tokens
- [Using Assay](docs/using-assay.md) — stories, tests, runs, bugs, exploration, the local UI
- [PR check in CI](docs/pr-check.md) — the GitHub Action, triggers, replies and verdicts
- [Integrations](docs/integrations.md) — what Assay works with today, and what is coming
- [Your data](docs/your-data.md) — where it lives, shared databases, backups, moving between machines
- [Develop](docs/develop.md) — run the tests, contribute
- [Roadmap](ROADMAP.md) · [Acme Notes example](examples/acme-notes/README.md)

## License

Fair source under the [Functional Source License 1.1, Apache 2.0 future license](LICENSE) (FSL-1.1-ALv2): use,
modify and share it, including at work, for any purpose except offering a competing commercial product or service.
Each release becomes Apache 2.0 two years after it is published.
