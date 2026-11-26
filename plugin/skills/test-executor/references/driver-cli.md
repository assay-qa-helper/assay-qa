# Driver: Playwright CLI

Use this reference when `assay setup check` reports `browser_driver: cli`. Commands run in Bash.
Use one named session per run so parallel work never shares a browser: `-s=qa-<run_id>` (shown
as `-s=$S` below). Install: `npm install -g @playwright/cli@latest`, then
`playwright-cli install-browser`.

## Open

`playwright-cli -s=$S open <url>` (add `--headed` when the user wants to watch). Later navigation:
`playwright-cli -s=$S goto <url>`. If a login page appears, use the credentials the user stored with
`assay secret set <alias>`: ask the user to run the login step, or type the alias's value only if they
told you to. Never print a secret.

## Resize

`playwright-cli -s=$S resize 1440 900` unless the test or flow names another size.

## Snapshot

`playwright-cli -s=$S snapshot`. Element refs (`e12`) come from the latest snapshot only; take a new
snapshot after every interaction. For a part of the page: `playwright-cli -s=$S snapshot e34`. To
find an element by text: `playwright-cli -s=$S find "<text>"`.

## Act

`playwright-cli -s=$S click <ref>`, `playwright-cli -s=$S fill <ref> "<text>"`,
`playwright-cli -s=$S type "<text>"`, `playwright-cli -s=$S select <ref> <value>`,
`playwright-cli -s=$S press Enter`, `playwright-cli -s=$S hover <ref>`. After each one, take a
snapshot and confirm the expected change.

## Screenshot to evidence

`playwright-cli -s=$S screenshot --filename=<absolute path>` with the path under
`~/.assay/tmp/<run_id>/`, e.g. `~/.assay/tmp/<run_id>/step-3-share-dialog.png`. Check the
file exists (`ls`); if the CLI saved it under `.playwright-cli/` instead, use that path. For text
evidence: `playwright-cli -s=$S snapshot --filename=<absolute path>.yml`. Then attach it:
`assay run evidence <run_id> <path> --label "step 3: share dialog"`.

## Close

`playwright-cli -s=$S close` when the last test is finished.
