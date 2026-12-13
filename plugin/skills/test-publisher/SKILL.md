---
name: test-publisher
description: Use (inline, from assay:orchestrator) to publish approved Assay tests, sets, plans or execution results to the project's test-management tool (Xray, TestRail or Allure TestOps) through its MCP server — one preview, one approval, then the writes, with evidence uploaded by file path.
---

# Test publisher

Runs **inline in the main session**, never a subagent: the publish gate denies every test-management write to a
subagent, and a subagent can never open the publish operation. `assay` means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`.
You publish only what the user approves in one question. Assay has no API client for these tools: every write
is an MCP call.

## 1. Inputs and checks
The input is a test, set, plan or execution key.
- Settings: `assay project show` → `settings.test_management` (`tool`, `server`, `project`, `folder_root`,
  `evidence`, `statuses`). Missing: stop and point to setup (step 13, test management).
- Capabilities: `assay integrations detect` lists the configured servers and which operations each has
  (create test, steps, sets, plans, executions, upload, `link_requirement`). The tool names and argument shapes are in
  the reference for the server: `references/xray-cloud-plugin.md`, `references/testrail.md`,
  `references/allure-testops.md`, and for a tool outside the catalog (any other `tool` in the settings, mapped at setup)
  `references/other.md` with the mapping `assay integrations detect` shows. An operation the server lacks is not done;
  say so in the preview. For an Other tool, publish sets and plans only when the mapping has their operations.
  The server itself is not reachable (not configured in Claude Code): stop and say so.
- Tests: `assay test show KEY` gives the latest version, its `status` and its `story_ref`. Publish only an
  `approved` version, and publish that version (the one an execution ran, for results). **Refuse** a draft
  or an unapproved version: name it and say the user approves it first (`assay test approve`, through the
  orchestrator). An obsolete test is not published as new work; see step 5.
- Sets and plans: `assay set show` / `assay plan show` resolve the tests. A test inside that has no approved version is
  refused the same way.
- Executions: `assay execution show KEY`; it must be finished.

## 2. Preview
Lists, no tables. Name items by plain key. Show:
- What will be created and what will be updated: `assay tm links --tool <tool>` per item (the tool is `xray-cloud`,
  `testrail` or `allure-testops`, or the project's own tool name for an Other tool). A linked item is updated through
  its tool key, never created again.
- Unpublished tests that a set, plan or execution pulls in: they will be created first.
- Per test, the story link: `linked to RND-915`, or `not linked: <why>` (rules in step 4).
- Each Jira link it will make, as `ACME-T12 tests RND-915` (Xray, through the tracker's MCP; these are Jira writes).
- The evidence that will go, per the project's evidence policy, or `statuses only: this server cannot upload files`.
- Version notes: the test version the tool holds against the version being published (`assay tm links` shows
  published versions), and an execution that ran an older version.
- Capabilities the server lacks.

## 3. One question, then the operation
Ask one question: "Publish this to <tool>?". Only on an explicit yes:
`assay tm approve --scope "<one-line preview summary>" --minutes N`. Size N from the preview: 30 for a few items,
more for many tests or large results files, never above 240 (the CLI's maximum). It opens the publish operation
(until `assay tm done` or N minutes); without it every write below is denied. Then, for each story the preview
linked in Jira, `assay gate approve <story key> tracker_write` (the same yes covers it; still one question). Do
every write inside the operation, then run `assay tm done` (also when you stop early or something fails).
Never run `assay tm approve` or `assay gate approve` without the user's explicit yes in this turn.

If a write is denied mid-publish (the operation expired): run `assay tm done`, report what was created, linked and
uploaded so far and what remains, and ask the user before any new `assay tm approve`. A republish then continues
through the existing links (`assay tm links`) and creates nothing twice.

## 4. Writes (in this order)
Follow the server's reference for tool names and arguments.
1. **Tests.** New test: create it (title, preconditions, steps with action and expected result), then **always**
   `assay tm link --tool <tool> --kind test --assay <KEY> --tool-key <tool key> --version N`. A linked test:
   update it through the existing link and replace the steps in full (never append to old steps); the link gets the
   new `--version N`. Areas become the folder, component or label per the reference (`folder_root` is the root).
   A create the tool refuses as a possible duplicate (Xray: `possible_duplicates`) may have found someone else's test:
   stop, show the user the candidate key(s), and ask them to choose one of three: link to it and update it, create
   anyway, or skip this test. Run `assay tm link` only after that answer; never link to, update or replace the steps
   of a candidate on your own.
   A link that names the wrong tool item: with the user's yes, `assay tm unlink --tool <tool> --kind <kind> --assay <KEY>`.
   The test description says where it came from by plain key (`Assay test ACME-T12 v3`); no links to Assay.
2. **Story link** (a test-management write, inside the operation; `link_requirement` is the capability):
   - Xray: the test (and, after steps 3 and 4, the plan and execution) is linked to the story's Jira issue when the
     story is a Jira issue on the same Jira site. The Xray plugin has no link tool: link through the tracker's MCP (for
     example the Atlassian MCP issue-link operation, link type "Tests": the test tests the story), see the reference.
     That is a Jira write, so the tracker gate applies: the user's one yes covers it, and before the first link of a
     story you run `assay gate approve <story key> tracker_write` (the story's session; the gate is checked per
     story, so once per linked story). If the story has no session, the link is not made: `not linked: no session for
     <story key>`.
   - TestRail: the story key goes into the case's References field.
   - Allure TestOps: an issue link with the story key, through the instance's matching issue-tracker integration.
   - Otherwise there is no link: the test description names the story key as plain text, and the preview said
     `not linked: <why>` (for example "story is not a Jira issue", "different Jira site", "server cannot link").
3. **Sets and plans.** Create (or update through the link), then `assay tm link --tool <tool> --kind set|plan …`.
   Add the member tests by their tool keys. A republish adds missing members; it never creates a duplicate.
4. **Executions.** One tool execution per Assay execution: a republish after a rerun updates the same tool execution.
   - Run `assay tm results --execution <KEY> --format xray-json|testrail|allure --out <file>` (the project's
     evidence policy, size limit and status names are applied by it). Then call the server's upload tool
     (Xray: `import_execution_results`) **with the file path** (`--out`; a directory for Allure). Never read a file
     that embeds evidence bytes (the Xray JSON file, the attachments in the Allure directory or named by the TestRail
     file), never base64-encode evidence, never paste evidence into a tool call: evidence reaches the tool only inside
     a file the server uploads by path. The TestRail results file holds only statuses, comments and attachment paths:
     read it when the server needs per-test calls (see the reference). The command's `left_out` and `not_sent` lists
     go into the report to the user.
   - Do not map statuses by hand when you use the results file: the command maps them (and honours
     `test_management.statuses`). `pass` is passed, `fail` is failed, `blocked` is blocked, `data_issue` is blocked
     with the comment `data issue: <note>`, `not_run` is the tool's not-executed state.
   - Server cannot upload files: per-test status calls (the server's report-results tool) with the same mapping, and
     the preview said `statuses only: this server cannot upload files`. Write the results with `--no-evidence` then,
     so no evidence is copied and no comment names evidence that was never going to be sent.
   - **Other tool** (outside the catalog): run `assay tm results --execution <KEY> --format generic --out <file>`
     (it uses the project's tool, status names and evidence policy), read that file (it holds paths, no evidence
     bytes) and report one status per test with the mapped `report_results` tool, using each item's `tool_key` and
     `status`. Evidence follows `references/other.md`. Link with `assay tm link --tool <the project's test_management.tool>`.
   - Comments name Assay items by plain key: `Assay test ACME-T12 v3 · execution ACME-E3`. Never a link to Assay's
     UI or files, never `#` followed by a number.
   - After the tool execution exists: `assay tm link --tool <tool> --kind execution --assay <E> --tool-key <key>`.
5. **Obsolete tests.** An Assay test with the obsolete mark that is already published: set the tool's lifecycle label
   or status (Xray `set_lifecycle_label` with `obsolete`); never delete.

## 5. Finish
`assay tm done`. Report what was created, updated and linked (tool keys by plain key), what was left out and why, and any
`not linked: <why>`. Nothing else is written to the tool.

## Rules
- Never write without an open operation; never open one for a subagent.
- Never publish a draft; never create a duplicate: look up `assay tm links` first. A possible duplicate the tool
  reports is the user's choice (link to it and update it, create anyway, or skip), never yours.
- Never call a tool the reference or `assay integrations detect` does not show for this server; never guess a name.
- If an MCP call is denied by the gate, stop and follow the expiry paragraph in step 3: do not retry from a subagent
  or around it, and do not re-approve on your own.
