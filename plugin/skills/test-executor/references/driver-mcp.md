# Driver: Playwright MCP

Use this reference when `assay setup check` reports `browser_driver: mcp`. The tools come from the
Playwright MCP plugin; their names end in the operation shown (the server prefix varies).

## Open

`browser_navigate` with `url`. If a login page appears and the test needs an account, use the
credentials the user stored with `assay secret set <alias>`: ask the user to run the login step, or
type the alias's value only if they told you to. Never print a secret.

## Resize

`browser_resize` to 1440×900 unless the test or flow names another size.

## Snapshot

`browser_snapshot`. Read the result from the tool response. Element refs (`e12`) come from the
latest snapshot only; take a new snapshot after every interaction.

## Act

`browser_click` (ref), `browser_type` (ref, text), `browser_fill_form` (several fields),
`browser_select_option` (ref, values), `browser_press_key` (key), `browser_hover` (ref),
`browser_wait_for` (text or time). After each one, take a snapshot and confirm the expected change.

## Screenshot to evidence

`browser_take_screenshot` with `filename` set to an absolute path under
`~/.assay/tmp/<run_id>/`, e.g. `~/.assay/tmp/<run_id>/step-3-share-dialog.png`. If the tool
reports a different saved path, use that one. Then attach it:
`assay run evidence <run_id> <path> --label "step 3: share dialog"`. Save a snapshot as evidence
the same way when text matters more than pixels (write the snapshot text to a `.md` file first).

## Close

`browser_close` when the last test is finished.
