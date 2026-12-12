# TestRail

Tool name for the links: `testrail`. Recommended server: **@uarlouski/testrail-mcp-server** (registered as
`testrail-mcp-server`). Tool list and argument shapes below are from its v3.4.0 schemas. Other TestRail servers in the
catalog are `known`: read their own tool list before the first call, and never guess a tool name.

## Before the first write (reads, no approval needed)
- Project: `query_project {payload: {action: "many"}}`; the project id is stored in `test_management.project`.
- Suite and section: `query_suite` / `query_section` with `payload.action` `many`. The section is the area under
  `test_management.folder_root`. A missing section is created inside the publish operation with
  `mutate_section {payload: {action: "create", name, project_id, suite_id?, parent_id?}}` and named in the preview.
- Field names: `get_case_fields {project_id}` and `get_templates {project_id}`. Use the `system_name` values they
  return. Usually `custom_preconds` holds preconditions, `custom_steps_separated` holds the steps as
  `[{content, expected}]` with the steps template, and `refs` holds References. Never invent a field name; an unknown
  one is an error.
- Status ids: `get_statuses`. Map the status names from `assay tm results` (`passed`, `failed`, `blocked`, or the
  project's `test_management.statuses`) to their ids.

## Contract operations
- Create test: `add_case {section_id, title, fields: {template_id, custom_preconds, custom_steps_separated, refs}}`, then
  `assay tm link --tool testrail --kind test --assay <KEY> --tool-key C<id> --version <N>`.
- Update test: `update_case {case_id: "C<id>", fields: {...}}` through the existing link. Steps are replaced in full by
  sending the whole `custom_steps_separated` list.
- Story link: the story key goes into `refs` (comma-separated). Keep keys already there: read the case with `get_case`
  first. TestRail stores the key as text, so it works with any tracker.
- Sets and plans: not available through this server (a case lives in one suite, and no tool creates a test plan).
  The preview says so; publish the tests, and a plan's execution as a run.
- Execution: `mutate_run {payload: {action: "create", project_id, suite_id?, name, description, case_ids: [ids]}}`, then
  `assay tm link --tool testrail --kind execution --assay <EKEY> --tool-key R<id>`. A republish after a rerun updates
  that run (`action: "update", run_id`) and adds new results to it.
- Results: `assay tm results --execution <EKEY> --format testrail --out <file>` writes `results` (`case_id`, status name,
  comment) and `attachments` (`case_id`, `path`). This file holds no evidence bytes, so read it. Send
  `add_results_for_cases {run_id, results: [{case_id, status_id, comment}]}` with the status ids from `get_statuses`.
  `not_run` items are not in the file: they stay Untested.
- Evidence: for each attachment, `add_attachment {entity_type: "result", entity_id: <result id>, file_path: <path>}`.
  The result ids come from the `add_results_for_cases` response; if it has none, read them with
  `query_test` / `get_results`. Always pass the path. Never read or encode the evidence file. Limit 256 MB per file.
- Obsolete: no lifecycle state in TestRail. Leave the case and say so in the preview.

## Quirks
- `get_cases` (it can write an `output_file`) and `query_attachment` (it downloads) are gated like writes. Use
  `get_case` and `query_test` to read.
- Case ids may be written `C123`, and run ids `R12`; numeric fields take the bare number.
