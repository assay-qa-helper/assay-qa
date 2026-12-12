# PR check in CI

A GitHub Action runs Assay's pull-request check on a pull request and posts the verdict as one comment, which it
edits in place instead of adding a new one. The check is advisory: it never blocks a merge. The action runs on
`ubuntu-*` and `windows-*` runners.

The review comment is compact and exception-based: a headline (`✅|⚪|❌ <verdict> — <KEY>`) and one tally line, then
only the problem sections, as short lists — findings are named and numbered (**Defect #2**, **Criterion #3**) and
links sit on words, never bare URLs. Everything else sits in a collapsed "Full review"; when all is clear the comment
is the headline and the tally.

The tally is computed from the review's findings when Assay posts, so every run counts the same way. A criterion is
**met** when it is implemented (or already worked before the change), tested or not; missing tests are counted
separately. Every criterion that is not met is a defect, so "Defects" has two groups: **Criteria not met** and
**Other** (problems no criterion covers). A criterion failure is never listed twice, and behaviour the story leaves
undecided is a question, not a defect.

Questions go in a separate comment, "Assay — open questions", edited in place. Answered questions stay in it, ticked
off with a link to the answer (`✅ ~~**Question #1** …~~ → answered by @dana`); when none are open it says
"✅ All questions answered." The answers themselves stay in people's own comments.

See it on the [demo pull request](https://github.com/assay-qa-helper/acme-notes-demo/pull/7).

```yaml
name: Assay PR check
on:
  pull_request:
    types: [opened, reopened, ready_for_review, synchronize]
  issue_comment:
    types: [created]
  pull_request_review_comment:
    types: [created]
  pull_request_review:
    types: [submitted]
permissions:
  contents: read
  pull-requests: write
  statuses: write        # for the "Assay verdict" status
  issues: write          # reactions on conversation comments
jobs:
  assay:
    # A cheap pre-filter only: the action re-checks everything (author, write access, drafts, forks).
    if: >-
      github.event_name == 'pull_request' ||
      ((github.event.comment.user.type || github.event.review.user.type) != 'Bot' &&
       (contains(github.event.comment.body || github.event.review.body, 'assay') ||
        contains(github.event.comment.body || github.event.review.body, '>')))
    # On the job, not the workflow: only runs whose `if` passed enter a group, so an unrelated
    # comment never cancels a running review. Pushes, reviews and other runs get separate groups.
    concurrency:
      group: >-
        assay-pr-check-${{ github.event.pull_request.number || github.event.issue.number }}-${{
        github.event.action == 'synchronize' && 'push' ||
        (github.event_name == 'pull_request' ||
        contains(github.event.comment.body || github.event.review.body, '/assay review') ||
        contains(github.event.comment.body || github.event.review.body, 'assay:')) && 'review' ||
        github.run_id }}
      cancel-in-progress: true
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v5
        with: { fetch-depth: 0 }
      - uses: assay-qa-helper/assay-qa/.github/actions/pr-check@main
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          tracker: youtrack
          tracker-url: https://yourco.youtrack.cloud
          tracker-token: ${{ secrets.TRACKER_TOKEN }}
          project: ACME
          database-url: ${{ secrets.ASSAY_DATABASE_URL }}   # optional
          on-reply: keep                                     # keep | accept | accept-from
```

What triggers what (`assay ci resolve` decides; the job `if` above is only a pre-filter):

| Event | What happens | Cost |
|---|---|---|
| PR opened, reopened or ready for review | full review | one AI run |
| push (`synchronize`) | free "outdated" state: the "Assay verdict" status turns 🟡 pending "Outdated — comment /assay review" and the comment gets an "N new commits since" line | none |
| comment `/assay review` | full re-review | one AI run |
| comment containing `assay:` anywhere (case-insensitive) | re-review that takes the comment into account | one AI run |
| comment quoting a line of Assay's review or questions comment | re-review that takes the reply into account | one AI run |

Only commenters with write access trigger a run. Bots, Assay's own comments, pull requests from forks and drafts never
do. A `pull_request` run reviews the merge ref (the caller's checkout); a comment run reviews the pull request head
commit.

The job's `concurrency` group (`<n>` is the pull request number) keeps runs of different kinds apart:

| Group | Runs | A new run in the group |
|---|---|---|
| `assay-pr-check-<n>-push` | pushes (`synchronize`: the free "outdated" update) | cancels the older push run |
| `assay-pr-check-<n>-review` | PR opened, reopened or ready for review; a comment or review containing `/assay review` or `assay:` | cancels the older review |
| `assay-pr-check-<n>-<run id>` | any other run the pre-filter let through (a quote reply, a `>`) | never cancels anything: each has its own group |

What Claude can do in CI: the action's own steps post the comments, the verdict status and the reactions. Assay's hooks
block Assay's posting commands (`assay ci publish`, `assay pr post`, …), `gh` writes and `assay pr discussion` for the
Claude run, but Claude still runs with a write-capable `GH_TOKEN` in its environment, so treat the run as able to make
network calls with it. By default only collaborators' comment text reaches Claude (`discussion-authors`): a comment
from anyone else keeps its header (author, link, untrusted) and its text reads
`[withheld: comment from a non-collaborator]`.

Use one posting identity per PR: the review comment is matched by its author, so a pull request whose review the
workflow posted (`github-actions[bot]`) is not re-posted from a laptop. `assay pr post` refuses with "This pull
request's Assay review is posted by github-actions[bot]; comment /assay review to re-review it there."

Replies can answer earlier findings. The `on-reply` input says whose replies count:

| `on-reply` | Whose replies count |
|---|---|
| `keep` | nobody: the review re-judges every finding on its own |
| `accept` | anyone with write access |
| `accept-from` | only the logins and `team:ORG/SLUG` entries in `accept-from`; a team lookup needs `discussion-token` with `read:org` |

Each finding carries a status, shown in the comment:

| Status | Meaning |
|---|---|
| fixed | the code now handles it |
| resolved by discussion | a trusted reply settled it |
| moved out of scope by discussion | a trusted reply took it out of this pull request |
| answered — kept | answered, but the finding stands |
| disputed | contested in the thread, not settled |
| still open | nothing has changed |
| questions: answered / open | the state of the questions in "Assay — open questions" |

The findings block stores each finding's last status for display only, and "Since the last review" lists only what
changed. Statuses are re-judged on every run from the thread, and trust (who counts) is decided by code, not by Claude.

Only `anthropic-api-key` is required by the action itself. The check also needs `project` and `tracker-url`: without
them the prepare step fails and the comment says the check could not complete. The tracker token (here the
`TRACKER_TOKEN` secret) is needed for API access to the tracker (`tracker-access: api`, the default).
`ASSAY_DATABASE_URL` is optional, and so is the tracker email, which Jira Cloud needs (`tracker-email`).

| Input | Default | Meaning |
|---|---|---|
| `anthropic-api-key` | required | Anthropic API key for the Claude Code run |
| `github-token` | `${{ github.token }}` | reads the pull request and posts the comment; keep the default `GITHUB_TOKEN` or use a bot or GitHub App token (a personal access token works too: the comment is matched by its login) |
| `database-url` | empty | Postgres URL of the shared Assay database; empty means a throwaway database |
| `tracker` | empty | tracker kind, for example `youtrack` or `jira` |
| `tracker-access` | `api` | how Assay reaches the tracker |
| `tracker-url` | empty | tracker base URL; **required for the check to run** |
| `tracker-email` | empty | tracker account email (Jira Cloud) |
| `tracker-token` | empty | tracker API token; needed for API access |
| `tracker-project` | empty | the tracker's project where the tracker needs one (the Azure DevOps team project for Azure Boards) |
| `project` | empty | Assay project key; **required for the check to run** |
| `max-turns` | `80` | maximum Claude Code turns |
| `assay-ref` | empty | git ref of assay-qa to install instead of the action's own checkout |
| `on-reply` | `keep` | whose replies may answer earlier findings: `keep`, `accept` or `accept-from` |
| `accept-from` | empty | comma-separated logins and `team:ORG/SLUG` entries whose replies count, for `on-reply: accept-from` |
| `discussion-token` | empty | token for reading the PR discussion (team membership needs `read:org`); empty uses `github-token` |
| `discussion-authors` | `collaborators` | whose comment text Claude sees: `collaborators` (owners, members, collaborators; anyone else's text is withheld) or `all` |

When the check cannot use the shared database, the comment starts with **Not knowledge-aware**: the run did not use
approved analyses, product knowledge, Assay tests or recorded bugs, and judged the change against the diff, the code and
the tracker item only. It appears when no database is configured, when the configured one is unreachable, when its
version does not match, or when the project is not in the shared database. An unreachable database is named only by a
short category (`timeout`, `authentication failed`, `connection refused` or `unreachable`); the details, without the
password, are in the job log. A database newer than the plugin is refused with: "The Assay database is at version N;
this Assay knows up to M. Update the plugin: /plugin marketplace update, then /plugin update assay@assay." (the message
also names the running Assay version). In CI the fix is the action ref instead, so the message there ends: "In the
workflow, update the Assay action ref (uses: assay-qa-helper/assay-qa/.github/actions/pr-check@<newer ref>)."

When the check could not complete (no PR check was produced), the comment says so and the job shows the warning
"Assay PR check could not complete"; the job itself stays green.

A pull request gets two checks, each answering its own question:

| Check | Question | Result |
|---|---|---|
| **Assay PR check** (the job) | did the check run? | green whenever it ran, even when it could not complete |
| **Assay verdict** (a commit status) | is the pull request OK? | ✅ "Ready — no QA needed", ✅ "Ready with concerns — see the review comment", ❌ "Needs QA or changes", 🟡 pending "Outdated — comment /assay review" after a push; absent when the check could not complete |

Neither blocks a merge: GitHub blocks only on checks a repository marks as required in its branch protection, and
Assay never does. A team that wants "Needs QA or changes" to block can add **Assay verdict** to its required checks.
The verdict is a commit status, not a check run: a commit status always shows as its own line in the pull request's
checks, however many workflow runs the commit has. It needs `statuses: write` in the workflow permissions; without it
the comment is still posted and the job shows the warning "Assay verdict status skipped".

## Self-hosted runners

GitHub's hosted runners reach only what is on the public internet. When your tracker (for example Jira Data Center
behind a VPN), your shared Assay database or your test environment is reachable only inside your network, run the job
on a [self-hosted runner](https://docs.github.com/actions/hosting-your-own-runners) there instead:

```yaml
jobs:
  assay:
    runs-on: [self-hosted, linux]
    # … the rest of the job as above; database-url and tracker-url may now be internal addresses
```

The runner needs:

- **Linux** with bash, git and a GNU `timeout`.
- **Outbound access** to `github.com` and `api.github.com`, to `api.anthropic.com` (Claude), and — for the installs —
  to PyPI and the npm registry. Behind a proxy, set `HTTPS_PROXY` (and `NO_PROXY` for your internal hosts) on the
  runner; with internal mirrors, set `PIP_INDEX_URL` and `NPM_CONFIG_REGISTRY`.
- **Access to your internal services**: the tracker, the shared Assay database (`database-url`) and, if the review
  should read them, the test environments.

The action leaves nothing behind on the machine: Python, Node and Claude Code are installed into the job's tool cache
and temporary folder (no global installs, no admin rights needed), and a final step always stops the throwaway
database a run may have started, even when the run failed or was cancelled.

**Security:** GitHub advises against self-hosted runners for **public** repositories, because a pull request from a fork
could run code on your machine. Assay skips fork pull requests, but the job itself still starts on the runner. Use
self-hosted runners with private repositories, or require approval for workflow runs from fork pull requests in the
repository's Actions settings.

Notes:

- Pin the action to a release tag rather than `@main` once releases exist, so a new Assay version does not reach your
  pull requests unannounced.
- Linux runners only (hosted or [self-hosted](#self-hosted-runners)); the action uses GNU `timeout`.
- Keep the `concurrency` block in your workflow, on the job (not at the workflow level): an action cannot set it, and
  it cancels a superseded run of the same kind. A workflow-level block is evaluated before the job `if`, so any
  comment ("LGTM") would cancel a running paid review.
- Pull requests from forks, drafts and events other than the four above are skipped with a notice.
- The action sets up Python and Node, which changes `PATH` for the later steps of the same job.
- Cost in the first measurement: about $1 and 2 minutes per run.

## Azure Pipelines PR check

For Azure Repos, copy [`ci-templates/azure-pipelines/assay-pr-check.yml`](../ci-templates/azure-pipelines/assay-pr-check.yml)
into your repository and create a pipeline from it. It runs the same PR check as the GitHub Action and posts the
verdict as a pull request comment.

**Variables** (pipeline variables; mark the secrets as secret, and map them in `env:` as the template does):

| Variable | Needed | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | yes, secret | without it the check is skipped with a warning |
| `ASSAY_TRACKER`, `ASSAY_TRACKER_ACCESS`, `ASSAY_TRACKER_URL`, `ASSAY_TRACKER_PROJECT`, `ASSAY_PROJECT_KEY` | for story context | your tracker settings |
| `ASSAY_TRACKER_TOKEN` | secret | the tracker token |
| `ASSAY_DATABASE_URL` | optional, secret | the team's shared knowledge database |
| `ASSAY_ON_REPLY`, `ASSAY_ACCEPT_FROM`, `ASSAY_DISCUSSION_AUTHORS` | optional | how replies in the thread count, as in the GitHub Action |

`ASSAY_REF` (the Assay branch or tag, default `main`) is defined in the pipeline file itself: you copied the file,
so edit it there.

**Trigger.** Azure Repos ignores `pr:` triggers. A project admin adds a Build validation branch policy on the
target branch (Repos, Branches, Branch policies) that runs this pipeline. Draft pull requests do not trigger it.
Pull requests from forks and runs that are not pull request builds (a manual queue) are skipped with a warning.

**Permissions.** Grant `<Project> Build Service (<org>)` (or `Project Collection Build Service (<org>)` when "Limit
job authorization scope" is off) the "Contribute to pull requests" permission on the repository and the
"View work items" permission on the area.

**Replies.** `--authors collaborators` hides no one on Azure Repos: every commenter already has access to the
project, so every reply is read.

**Your own pipeline.** To keep your own pipeline, declare this repository under `resources.repositories` and use
[`steps.yml`](../ci-templates/azure-pipelines/steps.yml) as `template: ci-templates/azure-pipelines/steps.yml@assay`.
`type: github` needs a GitHub service connection in your project; the exact block is in the template's comments.

The Assay steps never fail the pipeline: they run with `continueOnError`, and the output is published as the
`assay-pr-check` artifact.

A new branch policy reaches open pull requests only when they next change (a push, or publishing a draft); to run it
on an open pull request now, use **Queue** next to the policy on the pull request's page.

### Self-hosted Azure Pipelines agents

A new Azure DevOps organization has no Microsoft-hosted parallel jobs until Microsoft approves its free-tier request
(<https://aka.ms/azpipelines-parallelism-request>, a few business days). A private project gets one free self-hosted
parallel job, so an agent on your own machine works straight away. It is also the way to reach a tracker or
database that is only inside your network.

1. **Register the agent** in an agent pool (Organization settings › Agent pools; `Default` exists in every
   organization). The PAT used to register needs **Agent Pools (Read & manage)**; it is not kept afterwards.
2. **Point the pipeline at the pool:** in your copy of `assay-pr-check.yml`, replace `vmImage: …` under `pool:` with
   `name: <your agent pool>`.
3. **Give the agent what the steps use:**
   - **PowerShell 7** (`pwsh`) on the agent's `PATH`. Linux and macOS agents need it installed; Microsoft publishes
     packages and tarballs.
   - **Python 3.12** in the agent's tool cache, because `UsePythonVersion` does not download Python on a self-hosted
     agent: a folder `<agent>/_work/_tool/Python/3.12.<n>/x64` (the task's default architecture, also on Arm) with an
     empty `x64.complete` next to it. Use a dedicated virtual environment there, not a system Python: the run
     installs Assay into it with pip.
   - **git** on the `PATH`. `UseNode` downloads Node itself; Claude Code is installed into the job's temporary folder.
4. **Keep the run away from your own Claude Code setup.** Claude Code reads its settings, plugins, hooks and MCP
   servers from the agent user's home folder. On a machine where someone also uses Claude Code, set
   `CLAUDE_CONFIG_DIR` to an empty folder kept for the agent, so the check runs with only the Assay plugin.
5. **Start it.** The agent reads extra variables such as `CLAUDE_CONFIG_DIR` from `.env` in the agent folder (one
   `NAME=value` per line) however it is started. `PATH` differs:
   - `./run.sh` (in the foreground) keeps the `PATH` of the shell that starts it, so `pwsh` must be on it there.
   - As a service (`./svc.sh install`, then `./svc.sh start`), it takes `PATH` from the `.path` file in the agent
     folder. Edit `.path` before starting the service.

The run checks out and runs the pull request's code on that machine. Assay skips pull requests from forks, but anyone
who can push a branch to the repository can change what the pipeline runs: use a self-hosted agent only with
repositories whose contributors you trust.

Next: [Integrations](integrations.md) · [Your data](your-data.md)
