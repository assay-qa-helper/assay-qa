# Integrations

What Assay works with today, how it connects, and what is coming.

## Supported today

| Area | Works with | How |
|---|---|---|
| AI agent | Claude Code | Assay is a Claude Code plugin: skills, helper agents, and hooks that enforce human approvals |
| Trackers | Jira (Cloud, Server and Data Center), YouTrack, Azure Boards, GitLab issues | By API token, or through the tracker's MCP server — no token needed then. Details per tracker are listed under the table |
| Knowledge sources | Markdown, text, CSV, HTML and Word files; Confluence pages; YouTrack articles; a Markdown knowledge-base folder | "load docs from …", "import the article …", `assay kb import` |
| Browser | Playwright MCP or Playwright CLI | Chosen at install — whichever your company approves; both log in with your stored credentials without showing them to the agent ([Playwright MCP setup](install.md#tokens-and-passwords)) |
| Desktop apps | Electron and WebView2 apps through Playwright over CDP; native macOS apps through Peekaboo; native Windows apps through FlaUI-MCP (or WinPilot.Mcp) | Assay runs on the computer with the app's screen |
| Where apps run | This computer, a Playwright server in a VM, a CDP browser, a Docker container | Your own setting (`assay machine`); the Playwright CLI driver |
| Code and pull requests | GitHub, Azure Repos, GitLab (merge requests) | Reads pull requests (merge requests) and diffs; posts the review comment, the questions comment and the "Assay verdict" status (on GitLab off unless turned on) |
| CI | GitHub Actions, on GitHub's hosted runners or your own self-hosted runners; Azure Pipelines; GitLab CI | For GitHub, the `assay-qa-helper/assay-qa/.github/actions/pr-check` action — see [PR check in CI](pr-check.md); self-hosted runners reach trackers and databases inside your network ([how](pr-check.md#self-hosted-runners)). Copyable templates in `ci-templates/` for Azure Pipelines and GitLab CI — see [PR check in CI](pr-check.md) |
| Database | Built-in local PostgreSQL, or any PostgreSQL you run | `assay db use`; backups as `.assay` bundles — see [Your data](your-data.md) |
| Test management | Xray Cloud, TestRail, Allure TestOps, or another tool with an MCP server | Through the tool's MCP server, chosen at setup — see [Test management](#test-management) |

Tracker details:

- **Jira:** an API token, or the Atlassian plugin's MCP server.
- **YouTrack:** an API token, or YouTrack's built-in MCP.
- **Azure Boards:** an API token (a personal access token with Work Items read & write), or Microsoft's Azure DevOps MCP server (Azure DevOps Services only).
- **GitLab issues:** an API token (a personal access token with `api`), or GitLab's own MCP server at `/api/v4/mcp`. GitLab's MCP server signs in with OAuth through `/mcp` and rejects legacy personal access tokens; MCP access must be allowed on the top-level group (GitLab.com) or the instance (self-managed). Issue keys are `group/project#12`, or `#12` with `tracker.default_repo`.

The tracker and the code host are chosen separately, so Jira or YouTrack with code on GitLab or Azure Repos works.

### GitLab: the `glab` command line

Assay does not need `glab`, GitLab's command line. If it is installed, Claude may use it, and when GitLab is the
project's tracker Assay treats an issue write through `glab` like a write through the API or the MCP server:

| Situation | What Assay does |
|---|---|
| Plain reads: `glab issue view` or `list`, `glab mr view`, `list` or `diff`, `glab ci view`, `list` or `status`, `glab work-items list` | Allowed for everyone. |
| Writing to an issue, incident or work item: `note`, `update`, `close`, `reopen` or `delete`, or the same through `glab api` (a POST, PUT, PATCH or DELETE under `projects/<group%2Fproject>/issues/<number>`) | The main session needs the story's approval first: `assay gate approve <key> tracker_write`. Helper agents and the CI run are refused. |
| Creating an issue or a work item: `glab issue create`, `glab work-items create`, or a POST to `projects/<project>/issues` | Refused. Bugs are filed through bug triage, which shows you the draft first. |
| A write whose issue Assay cannot read: no issue number, two numbers, a numeric project ID or a `:fullpath` placeholder in `glab api`, a `glab api graphql` call whose text in the command is a mutation naming a work item, issue or note, a group's work item | Refused, with the fix: give the issue number and `-R group/project`, then approve that key. |
| Any other `glab` command: merge request and pipeline writes, `glab api` reads | Not a tracker write, so allowed in the main session. Helper agents and the CI run may use only the plain reads above. |

Limits:

- With no `-R`, Assay takes the issue to be in the project's default repository (`tracker.default_repo`), even when
  Claude runs `glab` inside another project's checkout.
- A GraphQL mutation that `glab api` reads from a file or a variable (`--input`, `-F query=@file`, `$QUERY`) is not
  seen, so it is not gated in the main session.
- The `glab` program itself is recognised when it is quoted or escaped (`"glab"`, `$'glab'`, `g\lab`), in capitals,
  as `glab.exe`, with a path, and after `env`, `command`, `sudo`, `time`, `nohup`, `exec`, `xargs`, `nice`,
  `timeout`, `stdbuf`, `ionice` or `caffeinate` (also when those are given with a path, such as `/usr/bin/env`). A
  command line whose issue Assay cannot read safely is refused rather than guessed.
- Quoting tricks inside the arguments (for example `cl''ose` or `iss''ues`) can still hide a write from the main
  session's rules. Helper agents and the CI run are not affected: they may use only the plain read forms above.
- These rules apply only when GitLab is the project's tracker. With Jira, YouTrack or Azure Boards as the tracker,
  `glab issue` commands are not gated in the main session, and helper agents and the CI run are still limited to the
  plain reads.

Tests, runs and evidence live in Assay's own database; bugs are filed in your tracker on your yes.

## Test management

Assay publishes approved tests, sets, plans and execution results to Xray Cloud, TestRail or Allure TestOps. It has no
API client for any of them: every write is a call to the tool's MCP server, which you install and approve yourself.
Setup ("Test management" step) looks for a server in Claude Code's MCP list, shows the recommended and known ones with
install steps if none is configured, and maps a server it does not list ("Other") from its tool list. The result is
saved as the project's `test_management` setting. See [Using Assay](using-assay.md#publishing-to-your-test-management-tool)
for how publishing works.

- **Xray Cloud:** the recommended server is the `xray-cloud-plugin`. It creates and updates tests with steps, sets,
  plans and executions, and uploads an execution's results file by path. It has no link tool, so a test is linked to
  its Jira story through the tracker's MCP (an issue link of type "Tests"). Other Xray servers (c4m3lblue-star/xray-mcp,
  @triparc/xray-mcp, the hosted Xray server) are known, to confirm.
- **TestRail:** the recommended server is @uarlouski/testrail-mcp-server. It creates and updates cases with their
  steps, puts the story key into References, creates runs, records results and attaches evidence to each result by file
  path. It has no tools for test plans, so sets and plans are not published to TestRail. The official TestRail MCP
  server (closed beta), pestrail and the hosted TestRail server are known, to confirm.
- **Allure TestOps:** the built-in MCP of TestOps (release 26.1.1 or later, public beta), lucius-mcp and
  mshegolev/allure-testops-mcp are known, to confirm. Upload by file path is confirmed at setup; until then
  publishing sends statuses only.
- **Other server:** Assay reads its tool names and input schemas, shows the mapping and what it cannot do (for
  example "no file upload: results without evidence"), and saves it on this machine only after your yes.
- **Another test-management tool** (Qase, TestLink and others with an MCP server): choose "Other" at setup and give
  the tool a short name (`qase`). Setup maps its server as above and stores the tool's status names for passed,
  failed and blocked (read from the server when it can list them, otherwise you say them). Publishing then works as
  for the tools above: tests, story links, sets and plans as far as the server's tools allow, results one status per
  test, and evidence by file path when the server's attach tool takes a path (otherwise statuses only).

### Importing existing tests

Assay reads the tool's manual tests through the same MCP server and imports them, linked to their keys in the tool.
Readers exist for Xray Cloud (the xray-cloud plugin), TestRail (uarlouski's server) and Allure TestOps (lucius-mcp);
other servers and tools follow once their read tools are confirmed. `assay tm reach` says whether Assay can start the server itself
(direct) or Claude carries the answers (carried); neither needs a token. See
[Using Assay](using-assay.md#importing-tests-from-your-test-management-tool).

## Azure DevOps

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

For the pull-request check on Azure Repos, copy
[`ci-templates/azure-pipelines/assay-pr-check.yml`](../ci-templates/azure-pipelines/assay-pr-check.yml) and create a
pipeline from it. Setup, variables and permissions: [PR check in CI](pr-check.md#azure-pipelines-pr-check).

## GitLab setup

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
[GitLab: the `glab` command line](#gitlab-the-glab-command-line).

Code on GitLab with Jira or YouTrack as the tracker: give each repository `host: gitlab` and `remote: group/project`
in `code.repos`, and add a `code_hosts.gitlab` block with `base_url` (the instance URL) and `token_alias`; store
the GitLab token with `assay secret set <alias>`. The tracker keeps its own URL and token.

For the merge-request check on GitLab, copy [`ci-templates/gitlab/assay-pr-check.yml`](../ci-templates/gitlab/assay-pr-check.yml) into your
`.gitlab-ci.yml`, or include it from its raw GitHub URL with an `integrity` hash. It runs on merge request pipelines.
Variables, the token and the verdict status: [PR check in CI](pr-check.md#gitlab-ci-pr-check).

## Coming next

- More trackers and code hosts: Bitbucket, then GitHub Issues as a tracker
- Insight from your automated test results
- More AI agents and CI systems
- Test-management servers confirmed beyond Xray Cloud's, and more tools
- Team features: a shared server with personal accounts

Something you need that is not listed? Open an issue in the
[assay-qa repository](https://github.com/assay-qa-helper/assay-qa/issues).

Next: [Install](install.md) · [Roadmap](../ROADMAP.md)
