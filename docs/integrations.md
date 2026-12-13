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

## Coming next

- More trackers and code hosts: Bitbucket, then GitHub Issues as a tracker
- Insight from your automated test results
- More AI agents and CI systems
- Test-management servers confirmed beyond Xray Cloud's, and more tools
- Team features: a shared server with personal accounts

Something you need that is not listed? Open an issue in the
[assay-qa repository](https://github.com/assay-qa-helper/assay-qa/issues).

Next: [Install](install.md) · [Roadmap](../ROADMAP.md)
