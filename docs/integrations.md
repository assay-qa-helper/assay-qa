# Integrations

What Assay works with today, how it connects, and what is coming.

## Supported today

| Area | Works with | How |
|---|---|---|
| AI agent | Claude Code | Assay is a Claude Code plugin: skills, helper agents, and hooks that enforce human approvals |
| Trackers | Jira (Cloud, Server and Data Center), YouTrack | By API token, or through the tracker's MCP server (the Atlassian plugin for Jira, YouTrack's built-in MCP) — no token needed then |
| Knowledge sources | Markdown, text, CSV, HTML and Word files; Confluence pages; YouTrack articles; a Markdown knowledge-base folder | "load docs from …", "import the article …", `assay kb import` |
| Browser | Playwright MCP or Playwright CLI | Chosen at install — whichever your company approves |
| Desktop apps | Electron and WebView2 apps through Playwright over CDP; native macOS apps through Peekaboo; native Windows apps through FlaUI-MCP (or WinPilot.Mcp) | Assay runs on the computer with the app's screen |
| Where apps run | This computer, a Playwright server in a VM, a CDP browser, a Docker container | Your own setting (`assay machine`); the Playwright CLI driver |
| Code and pull requests | GitHub | Reads pull requests and diffs; posts the review comment, the questions comment and the "Assay verdict" check |
| CI | GitHub Actions, on GitHub's hosted runners or your own self-hosted runners | The `assay-qa-helper/assay-qa/.github/actions/pr-check` action — see [PR check in CI](pr-check.md); self-hosted runners reach trackers and databases inside your network ([how](pr-check.md#self-hosted-runners)) |
| Database | Built-in local PostgreSQL, or any PostgreSQL you run | `assay db use`; backups as `.assay` bundles — see [Your data](your-data.md) |

Tests, runs and evidence live in Assay's own database; bugs are filed in your tracker on your yes.

## Coming next

- More trackers and code hosts, such as Azure DevOps, GitLab and Bitbucket
- Insight from your automated test results
- More AI agents and CI systems
- Test-management tools
- Team features: a shared server with personal accounts

Something you need that is not listed? Open an issue in the
[assay-qa repository](https://github.com/assay-qa-helper/assay-qa/issues).

Next: [Install](install.md) · [Roadmap](../ROADMAP.md)
