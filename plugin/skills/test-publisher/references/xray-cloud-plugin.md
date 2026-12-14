# Xray Cloud through the xray-cloud-plugin

Server id `xray-cloud-plugin` (catalog level: recommended). Tool name for the links: `xray-cloud`. In Claude Code its
tools are named `mcp__plugin_xray-cloud_xray__<tool>`. Every argument shape below comes from the server's tool
schemas. Every call takes `projectKey` (`test_management.project`, the Jira project key). If a call answers
`needs_answer` with `allowProject`, ask the user; never answer it yourself. If `create_test` answers `needs_answer`
for the AI label, ask the user once.

## Contract operations
- **Create test**: `create_test` `{projectKey, summary, description?, steps?: [{action, result?, data?}], testType?: "Manual",
  folderPath?, labels via fields}`. It refuses a same-summary test (`possible_duplicates`, with the candidate keys). A
  same-summary test may be someone else's: stop, show the user the candidate key(s) (`get_test` or `search_tests` for
  their summaries if needed) and ask them to choose one of three: link to it and update it (`assay tm link` to the
  chosen key, then update it as a linked test), create anyway (`create_test` again with `allowDuplicates: true`), or
  skip this test. Never choose for the user; run `assay tm link` only after that answer. `summary` is the Assay title;
  `description` holds the preconditions and `Assay test ACME-T12 v3` and, when there is no story link, the story key
  as plain text.
- **Update test**: `edit_test` `{projectKey, testKey, summary?, description?, labels?}` (Jira fields).
- **Steps, replaced in full**: `get_test_steps {projectKey, testKey}`, `remove_test_step {projectKey, testKey, stepNumber}` from
  the last step to the first, then `add_test_steps {projectKey, testKey, steps: [{action, result?, data?}], position:
  {at: "end"}}`.
- **Area to folder**: `add_tests_to_folder {projectKey, path: "/<folder_root>/<area>", testKeys: [...]}` (the folder is
  created if missing; `create_folder {projectKey, path}` is idempotent). Areas can also be labels via `edit_test`.
- **Obsolete**: `set_lifecycle_label {projectKey, testKey, label: "obsolete"}` (needs the plugin's optional Jira token).
- **Set**: `create_test_set {projectKey, summary, description?, testKeys?}`; later members:
  `add_tests_to_test_set {projectKey, testSetKey, testKeys}`.
- **Plan**: `create_test_plan {projectKey, summary, description?, testKeys?, testSetKeys?}`; later:
  `add_tests_to_test_plan {projectKey, testPlanKey, testKeys?, testSetKeys?}`. An execution to a plan:
  `create_test_execution` with `testPlanKey`, or `add_test_executions_to_test_plan {projectKey, testPlanKey,
  testExecutionKeys}`.
- **Execution without results**: `create_test_execution {projectKey, summary, description?, testKeys?, testPlanKey?}`.
- **Results by file**: `assay tm results --execution <E> --format xray-json --out <file>` writes Xray JSON, then
  `import_execution_results {projectKey, format: "xray", filePath: "<absolute path of --out>", testExecKey?}`.
  First publish: no `testExecKey`; Xray creates the execution and returns its key: `assay tm link --tool xray-cloud
  --kind execution …`. Republish after a rerun: pass `testExecKey` (the linked key), so the same tool execution is
  updated. Limit 25 MB (the command's default); the server reads the file itself. If it answers `needs_answer`
  (unmatched or ambiguous tests), show it to the user; `allowCreateTests` only with the user's consent.
  Never pass `content` and never read the file.
- **Per-test statuses** (only when the file path cannot be used): `update_test_run {projectKey, testExecutionKey, testKey,
  status: "PASSED"|"FAILED"|"ABORTED"|"TODO", attachments?: [absolute paths]}`. Status names are those `assay tm
  results` uses: blocked and data_issue are ABORTED (data_issue with the comment `data issue: <note>`), not_run is TODO;
  `test_management.statuses` overrides them.
- **Capabilities**: tests, steps, sets, plans, executions, upload by path: yes. Requirement link: no.

## Linking a requirement (story): there is no link tool
The xray-cloud-plugin has no link tool. When the story is a Jira issue on the same Jira site as the Xray project,
make the link through the tracker's MCP inside the same publish operation, after the item exists: for example the
Atlassian MCP's issue-link operation (find it with its `discover` tool), link type "Tests", the test as the issue that
tests and the story as the issue that is tested. The same for the test execution and test plan where the link type
applies, once that plan or execution exists. It is a write to Jira: the preview names each link
(`ACME-T12 tests RND-915`), and after the user's one yes the skill runs `assay gate approve <story key> tracker_write` for each linked
story before the first link (the tracker gate denies `createIssueLink` and the execute-write route otherwise). When the story is not a Jira issue,
is on another site, or the tracker MCP has no link operation: no link; description names the story key, preview says
`not linked: <why>`. `get_requirement_coverage` reads a story's coverage (read only).

## Quirks
- All other tools of this server count as writes for the gate unless the catalog lists them as read tools:
  `search_*`, `get_*`, `list_*` are read.
- Step edits through `add_test_steps` before existing steps re-create later steps; replace in full as above.
- Tests are Manual; Assay's expected result goes into `result`.

## Reading tests (import and sync)

Assay's own code makes these read calls (assay:test-sync); in the carried way you make exactly the calls it names
and save each answer unchanged.

- `list_folders {projectKey, path: "/"}` → the folder tree (`name`, `path`, `testsCount`, `children`).
- `get_tests_in_folder {projectKey, path, limit: 100, start}` → the tests directly in that folder, a page at a time
  (`total` says when to stop). A test in no folder is in `/`.
- `get_test {projectKey, testKey, detail: true}` → summary, `status` (the Jira status), `testType`, labels,
  `description` (the preconditions) and `steps` (`action`, `data`, `result`).
- `get_test_steps {projectKey, testKey}` → asked only for a test with a step that calls another test: the called
  test's steps are written out in its place.
- Cucumber and Generic tests are automated: they are listed as skipped, not imported.
