# Driver: Playwright CLI

Use this reference when `assay setup check` reports `browser_driver: cli`. Commands run in Bash.
`S` (`-s=$S` below) is the `browser session` value from your prompt (`assay-<8 hex>`), never a fixed
name: every run gets its own, so parallel runs never share a browser. Install: `npm install -g @playwright/cli@latest`, then
`playwright-cli install-browser`.

## Contract

The full list is in `driver-contract.md`.

- **Session**: a named `playwright-cli` session per run (`-s=$S`). Logins with `assay secret fill`; saved per role and
  environment (**Saved sessions**).
- **Observe**: `snapshot`: an element tree with refs (**Snapshot**).
- **Act**: click, fill, type, select, press, hover on a ref from the latest snapshot (**Act**).
- **Evidence**: screenshots, page HTML, snapshot, console, network and video (**Video and failure evidence**).
- **Place**: a URL path on the environment's origin.
- **Safety boundary**: the environment's origin and the project's allowed origins; area exclusions.
- **Where it runs**: this computer, or the user's machine for the app (a Playwright server, a Docker container, a
  CDP browser or desktop app), chosen by `assay browser open`. Runs can go in parallel, each in its own session.

## Open

`assay browser open --session $S --env <environment>` (add `--headed` when the user wants to watch). Assay
opens the session the way your machine for that app needs: a local browser, a Playwright server in a VM or
Docker, or a browser or desktop app over CDP. Another app of the test gets its own session:
`assay browser open --session $S-<app> --env <environment> --app <app>`. Later navigation:
`playwright-cli -s=$S goto <url>`. If a login page appears and the test needs an account, log in with the
credential the user stored (`assay credential list` shows the aliases and their fields): for each field,
`assay secret fill <alias> --field username|password --target <ref> --session $S` (`<ref>` is the field's
element ref from the latest snapshot). Assay types the value itself and prints nothing; never type a
secret with `fill` or `type`, and never print one. Only credentials registered with `assay credential add`
can be filled; any other stored secret is refused. A credential that is not stored on this machine is a
`missing_prerequisite` step (see the skill).
- **Authenticator 2FA** (a `login_totp` credential): after the password, fill the code field with
  `assay secret fill <alias> --field totp --target <ref> --session $S`. Assay types the current code; the
  authenticator secret is never shown. A code is valid for 30 seconds: fill it right before submitting.
- After `secret fill` the **username** can show in the snapshots you read (a textbox's current value is part
  of the snapshot), so it can reach the transcript. A password field's value is not shown. Do not copy a
  username into an actual result, reason or label by hand.
- **API tools** (curl, a test script) that need a stored secret: `assay secret env` is for the main session
  only, and a subagent is refused. Record the step as `blocked` and say in the observation that the main
  session has to make that call.
- The value is passed to `playwright-cli` as a command argument, so it is visible in the process list on
  this machine while the fill runs (fine on a single-user machine).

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
`assay run evidence <run_id> <path> --label "step 3: share dialog" --step 3 --kind screenshot`.

**Page HTML** (taken by `assay run step --capture`; by hand only for evidence outside a step record): `playwright-cli -s=$S eval "() => document.documentElement.outerHTML" --filename ~/.assay/tmp/<run_id>/step-NN.html`
(NN = 01, 02, …; `eval --filename` saves the result to a file instead of printing it). Attach it with
`assay run evidence <run_id> ~/.assay/tmp/<run_id>/step-NN.html --label "step 3: page HTML" --step 3 --kind page_html`.
Never open or print that file: Assay redacts secrets on attach, and page HTML is never sent outside Assay.

## Fewer calls per step

Every tool call is a model turn. A step takes two calls; Assay captures and attaches its evidence itself.

1. **Act and look** (one Bash call, chained with `&&`): the video chapter (when the video runs), the action(s)
   and a snapshot.
   `playwright-cli -s=<session> video-chapter "Step 3: <action>" && playwright-cli -s=<session> click e12 && playwright-cli -s=<session> snapshot`
   (a step with several actions, e.g. fill two fields and click, chains them all before the snapshot). Read the
   snapshot and judge the step against its expected result (browser-judgment). If the page is still loading,
   take one more snapshot; that is not a failure.
2. **Record with capture** (one call), only after you judged the step:
   `assay run step <run_id> 3 --status <status> --actual "<what you saw>" [--reason "…"] --capture --session <session> --label "<what the page shows>"`.
   Assay takes the screenshot and the step's network list, the page HTML (with `evidence.steps: full`, or on a
   failure), and on a failure, mismatch or block also the page snapshot and console errors; it attaches them to
   the step, then records it. The output lists the `evidence` attached and anything `not_captured`. A passed step
   whose screenshot could not be taken is refused and not recorded: check the browser session is open, then
   record again. Do not take screenshots, page HTML or network lists yourself for a step recorded this way.

The snapshot from call 1 gives the element refs for the next step's call 1. At the end, `assay run network
<run_id> --dir ~/.assay/tmp/<run_id>/net --cli-session <session>` turns the captured network lists into evidence
(see below).

## Video and failure evidence

Verified with `@playwright/cli` (`video-start`, `video-chapter`, `video-show-actions`, `video-stop`,
`tracing-start`, `tracing-stop`, `console`, `requests`). Files go to `~/.assay/tmp/<run_id>/`.

- **Video** (project setting `evidence.video`: `failures` by default, `always` or `off`): before step 1,
  `playwright-cli -s=<session> video-start ~/.assay/tmp/<run_id>/run.webm` and
  `playwright-cli -s=<session> video-show-actions` (each action is labelled on screen). Before each step,
  `playwright-cli -s=<session> video-chapter "Step <n>: <action>"`. After the last step,
  `playwright-cli -s=<session> video-stop`. Right after `video-start`, tell Assay:
  `assay run video <run_id> started`; when it cannot start, `assay run video <run_id> unavailable --reason "<why>"`.
  Step records are refused until one of the two is set (unless `evidence.video` is `off`).
- **Network, every run** (project setting `evidence.network`: `full` by default, or `off`). Never print
  these files or read them: they hold secrets until Assay redacts them. `N` = `~/.assay/tmp/<run_id>/net`.
  - After each step: `assay run step --capture` saves the list as N/step-<NN>.txt itself (by hand:
    `playwright-cli -s=<session> requests --all > N/step-<NN>.txt` — redirect it, never let it print).
  - After the last step: `assay run network <run_id> --dir N --cli-session <session>`. Assay fetches
    every request's details and bodies itself, assigns requests to steps, redacts secrets
    (authorization, cookies, tokens, passwords, card data — presence is kept), attaches it and deletes N.
- **On a failure, mismatch or block**: `assay run step --capture` takes the final screenshot, page HTML, page
  snapshot and console errors itself. By hand (evidence outside a step record, or every step when
  `evidence.video` is `always`): `snapshot --filename=…` and `playwright-cli -s=<session> console error` into
  `console.txt`.
- **Trace** (optional, for developers): `tracing-start` before step 1 and `tracing-stop` at the end; attach
  the trace file only for failures.
- Attach each file: `assay run evidence <run_id> <file> --label "<what it shows>"`. Keep the video when the
  verdict is not `pass`/`runnable` or `evidence.video` is `always`; otherwise do not attach it.

## Console, network and timing after a step (explorer)

For the explorer's "Notice what is odd". Read-only, after a navigation or an action the exploration takes anyway.

- **Console:** `playwright-cli -s=$S console error`. Uncaught exceptions appear there too.
- **Network:** `playwright-cli -s=$S requests --filename ~/.assay/tmp/explore-<agent run>/requests.txt`, so the list
  goes to a file, never into the conversation. Then look only at the lines whose status is 4xx or 5xx or that failed
  with the Grep or Read tool (a shell search inside Assay's folder is refused to subagents). Never read request or response bodies: they hold
  secrets. A list line that shows a token in a URL is itself a `security` anomaly: describe it, do not copy the token.
- **Timing** is measured inside the page, in one call, after the result is on screen. The time between your own
  tool calls is never a measurement: it is mostly yours, not the app's.
  - A page that was loaded as a new document: `playwright-cli -s=$S eval
    "() => Math.round(performance.getEntriesByType('navigation')[0]?.duration || 0)"`. Use it once per
    document load; a route change inside a single-page app is an action, not a page load.
  - An action: after the snapshot that shows its result, `playwright-cli -s=$S eval
    "() => Math.max(0, ...performance.getEntriesByType('resource').filter(e => e.initiatorType === 'fetch' || e.initiatorType === 'xmlhttprequest').slice(-5).map(e => Math.round(e.duration)))"`:
    the slowest of the last requests the action made. No request was made → the action is not timed.
- Evidence for an anomaly: a screenshot (**Screenshot to evidence**), or the matching console or list lines saved to
  a file, stored with `assay evidence add`.

## Saved sessions

Verified with `@playwright/cli` (`state-save`, `state-load`, named sessions `-s=<name>`).

- **Path:** `assay role state-path <role> --env <environment>` prints where the role's session lives.
  Never print, copy or read that file; the CLI loads it itself.
- **Save (main session, with the user):** open the app, ask the user to log in as the role in the
  browser window, then `playwright-cli -s=<session> state-save <path>`.
- **Load:** `playwright-cli -s=<session> open`, then `playwright-cli -s=<session> state-load <path>`,
  then `goto` the page.
- **Switch role** inside one exploration: `state-load` the other role's path into the same session,
  then reload the page; or use one named session per role (`-s=assay-<role>`).
- **Expired:** a redirect to the login page or a 401 means the saved session no longer works. Stop
  that role and report "session expired: <role>"; the user logs in again and the session is saved
  again.

## Close

`assay browser close --session $S` (and each `$S-<app>`) when the last test is finished: it closes a browser
Assay opened, detaches from a remote one (which keeps running) and stops a desktop app Assay started.
