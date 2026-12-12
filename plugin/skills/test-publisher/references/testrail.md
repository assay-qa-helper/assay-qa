# TestRail

Tool name for the links: `testrail`. The catalog lists TestRail servers at level `known`: Assay recognises them, but the
tool map is thin and has not been tried, so what follows is the contract and where to look; it is not a verified
argument list. Read the server's own tool list and schemas (`assay integrations detect`, or the mapping saved at setup with
`assay integrations save-custom`) before the first call, and never guess a tool name. Whether the server uploads a
results file by path is to be confirmed at setup; until it is, publish statuses only.

## Contract operations
- Create / update test: a TestRail case in the suite and section under `test_management.folder_root` (section =
  area). Title, preconditions and the steps (action, expected) go in the case's fields. Update through the linked case id
  and replace all steps.
- Story link: the story key goes into the case's **References** field (the whole field is rewritten, keep keys that
  are already there). Not possible when the server cannot set it: `not linked: <why>`.
- Sets and plans: a TestRail run (set) or test plan (plan) holding the cases; create, then `assay tm link`.
- Execution results: `assay tm results --execution <E> --format testrail --out <file>` writes `results` and `attachments`
  referenced by path. Upload by path when the server has a tool that takes the file; otherwise per-test result
  calls with the same statuses and no evidence (`statuses only: this server cannot upload files`). `not_run` is not
  sent to TestRail. Case ids may be written as `C123`.
- Obsolete: no lifecycle state; leave the case and say so in the preview.

## Quirks
- A republish updates the same run through the existing execution link.
- Never base64 evidence into a call.
