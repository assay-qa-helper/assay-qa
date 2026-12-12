# Allure TestOps

Tool name for the links: `allure-testops`. The catalog lists Allure TestOps servers at level `known` (the built-in
`/api/mcp` endpoint, lucius-mcp and others): recognised, not yet tried. This is the contract and where to look, not a
verified argument list. Read the server's tool list and schemas first (`assay integrations detect`; mappings saved at
setup with `assay integrations save-custom`), and never guess a tool name. Whether the server uploads a results
directory or attachment by file path is to be confirmed at setup; until it is, publish statuses only.

## Contract operations
- Create / update test: a test case in the project (`test_management.project`) with name, description (preconditions
  and `Assay test ACME-T12 v3`), scenario steps with expected results, tags or a custom field for the area. Update
  through the linked id and replace the whole scenario.
- Story link: an issue link with the story key, through the instance's matching issue-tracker integration (for a Jira
  story, the Jira integration configured in that TestOps instance). With no matching integration: `not linked: <why>`.
- Sets and plans: a test plan or a launch scope holding the cases; create, then `assay tm link`.
- Execution results: `assay tm results --execution <E> --format allure --out <directory>` writes an Allure results
  directory (a new or empty one: stale Allure files in it are removed, a directory holding other files is
  refused). Hand its path to the server's upload tool when it has one that takes a path; otherwise per-test status
  calls. Statuses: blocked and data_issue are `skipped`, `not_run` is `skipped` (renamable through
  `test_management.statuses`).
- Obsolete: the case's status or tag, when the server has a tool for it.

## Quirks
- One launch per Assay execution; a republish after a rerun updates the same launch through the execution link.
- Never base64 evidence into a call.
