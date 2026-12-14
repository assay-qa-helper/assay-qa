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
2. **Test** — it designs test cases from what it knows and reviews them, you approve them, it runs them in the
   browser with a screenshot per step, video, console and network evidence. An exploration ends in drafted, reviewed
   tests unless you say "explore only"; drafts are not tried before the review is done or you skip it. While
   exploring it also notes what looks odd — errors, slow pages, signs of a security problem — as anomalies you
   dismiss or turn into bugs.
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

Tokens never go into the chat: you store them yourself in a terminal with `assay secret set <alias>`. On macOS and
Linux, Assay installs that command as `~/.local/bin/assay` (after `/plugin update` it runs the new version at once, no
restart needed); if
`~/.local/bin` is not on your `PATH`, `/assay:setup` tells you the line to add. On Windows (Claude Code with Git for Windows) it is
`%USERPROFILE%\.local\bin\assay.cmd`, for PowerShell and cmd; Assay puts that folder on your user Path itself, so
it works in any PowerShell or cmd window opened after the first Claude Code start.

## Azure Boards

Choose tracker `azure` at install. Two ways in:

- **API:** the tracker URL is the organization URL (`https://dev.azure.com/<org>`; on Azure DevOps Server the
  collection URL, for example `https://tfs.corp/tfs/DefaultCollection`), the tracker project is the team project
  (`tracker.project`), and the token is a personal access token (User settings › Personal access tokens) with scopes
  **Work Items (Read & write)** and **Code (Read & write)**, stored with `assay secret set azure`. On the Basic
  process `/assay:setup` files bugs as Issues (`assay story process` shows the process).
- **MCP:** Microsoft's Azure DevOps MCP server, for Azure DevOps Services only:
  `claude mcp add --transport stdio azure-devops -- npx -y @azure-devops/mcp <org>`. `/assay:setup` checks its tools
  against the verified map.

Repositories on Azure Repos go in `code.repos` with `host: azure` and `remote` set to `project/repo`.

## GitLab

Choose tracker `gitlab` at install. Two ways in:

- **API:** the tracker URL is the instance URL (`https://gitlab.com`, or your self-managed host), the default project
  is `tracker.default_repo` (`group/project`), and the token is a personal access token with the `api` scope (or
  `read_api` for read-only use), stored with `assay secret set gitlab`.
- **MCP:** GitLab's own MCP server: `claude mcp add -s user --transport http GitLab https://<host>/api/v4/mcp`, then
  sign in with OAuth through `/mcp`. The server rejects legacy personal access tokens. MCP access must be allowed on
  the top-level group (GitLab.com) or on the instance (self-managed). `/assay:setup` checks its tools against the
  verified map.

Issue keys are written `group/project#12`, or `#12` when `tracker.default_repo` is set. Merge requests are
`group/project!7`. Repositories on GitLab go in `code.repos` with `host: gitlab` and `remote` set to `group/project`.

If `glab` is installed, issue writes through it need the same approval as any other tracker write: see
[GitLab: the `glab` command line](docs/integrations.md#gitlab-the-glab-command-line).

Code on GitLab with Jira or YouTrack as the tracker: give each repository `host: gitlab` and `remote: group/project`
in `code.repos`, and add a `code_hosts.gitlab` block with `base_url` (the instance URL) and `token_alias`; store
the GitLab token with `assay secret set <alias>`. The tracker keeps its own URL and token.

## Azure Pipelines PR check

On Azure Repos, copy [`ci-templates/azure-pipelines/assay-pr-check.yml`](ci-templates/azure-pipelines/assay-pr-check.yml)
and create a pipeline from it. Setup, variables and permissions: [PR check in CI](docs/pr-check.md#azure-pipelines-pr-check).

## GitLab CI PR check

On GitLab, copy [`ci-templates/gitlab/assay-pr-check.yml`](ci-templates/gitlab/assay-pr-check.yml) into your
`.gitlab-ci.yml`, or include it from its raw GitHub URL with an `integrity` hash. It runs on merge request pipelines.
Variables, the token and the verdict status: [PR check in CI](docs/pr-check.md#gitlab-ci-pr-check).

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
