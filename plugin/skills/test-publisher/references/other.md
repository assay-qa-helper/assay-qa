# A test-management tool outside the catalog ("Other")

The project's `test_management.tool` is a name the user gave at setup (`qase`, `testlink`, …), and its server's
mapping was approved at setup and saved on this machine. `assay integrations detect` shows that mapping: the custom
entry's `tools` (contract operation → the server's tool), `read_tools` and capabilities. Use only the tools the
mapping names: never guess a tool name.
Read each tool's input schema in Claude Code before the first call. If this machine has no mapping for the server
(setup ran on another machine), stop and point to setup.

## Contract operations
- Create / update test: the mapped `create_test` / `update_test` (and `add_steps` when steps are separate). Then
  `assay tm link --tool <the project's test_management.tool> --kind test --assay <KEY> --tool-key <key> --version N`.
- Story link: the mapped `link_requirement` when there is one; otherwise the description names the story key as plain
  text and the preview says `not linked: server cannot link`.
- Sets and plans: only through the mapped `create_set` / `add_to_set` / `create_plan` / `add_to_plan`. When the mapping
  lacks them, the preview says they are not available for this tool.
- Execution: the mapped `create_execution` when there is one, then `assay tm link … --kind execution`.
- Results: `assay tm results --execution <KEY> --format generic --out <file>`. This file holds no evidence bytes, so
  read it. For each entry in `items`, call the mapped `report_results` with its `tool_key` and `status` (the tool's own
  status name from `test_management.statuses`) and its `comment`. Entries in `not_sent` are not reported (not
  published, or not run without a `not_run` status); name them in the report to the user.
- Evidence: through the mapped `attach_evidence`, only when that operation is verified (setup confirmed its schema
  takes `path`, `file_path` or `filepath`): pass the path from the entry's `evidence` list, one call per file. Never
  read, encode or paste an evidence file. When `attach_evidence` is missing or unverified, the preview says
  `statuses only: this server cannot upload files`, and the results command gets `--no-evidence`.
- Obsolete: only through a mapped `mark_obsolete`; otherwise leave the test and say so.
