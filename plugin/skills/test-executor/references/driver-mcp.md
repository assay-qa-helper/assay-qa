# Driver: Playwright MCP

Use this reference when `assay setup check` reports `browser_driver: mcp`. The tools come from the
Playwright MCP plugin; their names end in the operation shown (the server prefix varies).
There is one MCP browser per Claude Code session, so a second browser agent in the same session is refused at bind.
The prompt carries no `browser session` line for this driver: use the MCP browser of your Claude Code session.
If binding was refused for that reason, tell the main session to use the CLI driver.

## Contract

The full list is in `driver-contract.md`.

- **Session**: the Playwright MCP browser of this Claude Code session; one at a time. A role signs in by the user
  in that window; the login is saved per role and environment (**Saved sessions**).
- **Observe**: `browser_snapshot`: an element tree with refs (**Snapshot**).
- **Act**: click, type, fill, select, press, hover on a ref from the latest snapshot (**Act**).
- **Evidence**: screenshots, page snapshot, console and network; video only when the server runs with
  `--caps devtools` (**Video and failure evidence**).
- **Place**: a URL path on the environment's origin.
- **Safety boundary**: the environment's origin and the project's allowed origins; area exclusions.
- **Where it runs**: this computer. One run per Claude Code session (the MCP browser is shared).

## Open

`browser_navigate` with `url`. If a login page appears and the test needs an account, log in yourself:

1. `assay secret name <alias> --field <field>` for each field (for example `password`, and `username` if it is
   stored). It returns a `name` such as `ASSAY_SECRET_ACME_PASSWORD`, never the value.
2. Type that **name** as the text, with `browser_type` or `browser_fill_form`. Playwright MCP types the stored
   value instead, and every snapshot and result shows `<secret>NAME</secret>` where the value would be.
3. With a `login_totp` credential, when the login asks for the authenticator code, run `assay secret code <alias>`
   and type the `code` it returns (valid for `valid_for_seconds`; the authenticator key itself is never shown).

If `assay secret name` returns a `note` (this session's Playwright MCP does not read Assay's secrets file), typing
the name would type the name itself: stop and report it; the user runs `/assay:setup`. If the field still shows the
literal name after you typed it, the MCP started before the secret was stored: report "Playwright MCP needs a
reconnect (/mcp)". Never type a secret's value yourself and never print one. A credential that is not stored on
this machine is a `missing_prerequisite` step (see the skill). API tools that need a stored secret
(`assay secret env <alias> -- <command>`, registered credentials only) are for the main session only: a
subagent is refused, so record the step as `blocked` and say in the observation that the main session
has to make that call. A username can show in the snapshots you read; a stored password shows only as
`<secret>NAME</secret>`. Do not copy a username into an actual result, reason or label by hand.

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
`assay run evidence <run_id> <path> --label "step 3: share dialog" --step 3 --kind screenshot`. Save a snapshot as evidence
the same way when text matters more than pixels (write the snapshot text to a `.md` file first).

**Page HTML** (on a failing step; after every step only with `evidence.steps: full`): `browser_evaluate` with `function: "() => document.documentElement.outerHTML"`
and `filename: ~/.assay/tmp/<run_id>/step-NN.html` (NN = 01, 02, …). The result is saved as a JSON string;
Assay unquotes it on attach. Attach it with
`assay run evidence <run_id> ~/.assay/tmp/<run_id>/step-NN.html --label "step 3: page HTML" --step 3 --kind page_html`.
Never open or print that file: Assay redacts secrets on attach, and page HTML is never sent outside Assay.

## Fewer calls per step

Browser tools cannot be chained, but the `assay` side can: after you judged a step, attach its evidence and
record it in one Bash call (`assay run evidence … && assay run step …`). Use the snapshot the action tool returns
to judge the step instead of taking a separate one, and act on refs from it for the next step.

## Video and failure evidence

Verified with `@playwright/mcp` 0.0.86. Video tools (`browser_start_video`, `browser_video_chapter`,
`browser_video_show_actions`, `browser_stop_video`) exist only when the MCP server runs with
`--caps devtools`. If they are not among your tools, tell the user once that video is unavailable with
this setup (they can add `--caps devtools` to the Playwright MCP server's arguments) and continue with
the rest. Files go to `~/.assay/tmp/<run_id>/`.

- **Video** (project setting `evidence.video`: `failures` by default, `always` or `off`), when available:
  start it before step 1 with the action labels on, add a chapter "Step <n>: <action>" before each step,
  stop it after the last step. Right after starting it, tell Assay: `assay run video <run_id> started`;
  when it cannot start, `assay run video <run_id> unavailable --reason "<why>"`. Step records are refused
  until one of the two is set (unless `evidence.video` is `off`).
- **Network, every run** (project setting `evidence.network`: `full` by default, or `off`). Always pass
  `filename` so the content goes to a file, never into the conversation; never read those files — they
  hold secrets until Assay redacts them. `N` = `~/.assay/tmp/<run_id>/net` (files must be under the MCP's
  allowed roots; if a path is refused, use the folder the error names and pass that to `--dir`).
  - **Before step 1:** `assay run network <run_id> --dir N --scripts` puts Assay's two capture scripts into N and
    prints their paths. Run the first with the run code tool: `filename: N/net-start.js` and nothing else (no
    `code`). It answers `capturing`. From then on every request is recorded as it finishes, with its headers and
    its request and response bodies, in the browser server's memory — nothing comes into the conversation. The
    gate lets you run exactly these two files with that tool, unchanged; any other code is refused.
  - **After the last step:** the run code tool with `filename: N/net-flush.js` (it answers `<n> requests ready`),
    then the evaluate tool with `function: "() => { const d = window.__assayNet; delete window.__assayNet; return d; }"`
    and `filename: N/capture.json`.
  - Then `assay run network <run_id> --dir N`: it assigns the requests to steps by the time each step was recorded
    (so record each step right after verifying it), redacts secrets (authorization, cookies, tokens, passwords,
    card data — presence is kept), trims a very large body and says how large it was, attaches it and deletes N.
  - **When the server has no run code tool** (it is not in your tool list, or the call is refused by the server
    itself): after each step, the network requests tool with `all: true`, `static: false`,
    `filename: N/step-<NN>.txt` (NN = 01, 02, …); right then, for each request new in that list (numbers:
    `assay run network <run_id> --dir N --list-indexes`), the network request tool with `index: i` and
    `filename: N/<i>.txt`, again with `part: "request-body"` → `N/<i>.request` and `part: "response-body"` →
    `N/<i>.response` — a browser drops a response body once the page has moved on, so the end of the run is too
    late. Then `assay run network <run_id> --dir N`. Say in your report that the capture ran this slower way.
- **On a failure, mismatch or block** (and for every step when `evidence.video` is `always`): a final
  screenshot; the page snapshot saved as text (`snapshot.txt`); console errors (the console messages
  tool, errors only, into `console.txt`).
- Attach each file: `assay run evidence <run_id> <file> --label "<what it shows>"`. Keep the video when the
  verdict is not `pass`/`runnable` or `evidence.video` is `always`; otherwise do not attach it.

## Console, network and timing after a step (explorer)

For the explorer's "Notice what is odd". Read-only, after a navigation or an action the exploration takes anyway.

- **Console:** the console messages tool, errors only. Uncaught exceptions appear there too.
- **Network:** the network requests tool with `all: true`, `static: false` and a `filename` under
  `~/.assay/tmp/explore-<agent run>/` so the list goes to a file, never into the conversation. Then look only at
  the lines whose status is 4xx or 5xx or that failed with the Grep or Read tool (a shell search inside Assay's folder is refused to subagents).
  Never read request or response bodies: they hold secrets. A list line that shows a token in a URL is itself a
  `security` anomaly: describe it, do not copy the token.
- **Timing** is measured inside the page, in one call, after the result is on screen. The time between your own
  tool calls is never a measurement: it is mostly yours, not the app's.
  - A page that was loaded as a new document: `browser_evaluate` with
    `function: "() => Math.round(performance.getEntriesByType('navigation')[0]?.duration || 0)"`. Use it once per
    document load; a route change inside a single-page app is an action, not a page load.
  - An action: after the snapshot that shows its result, `browser_evaluate` with
    `function: "() => Math.max(0, ...performance.getEntriesByType('resource').filter(e => e.initiatorType === 'fetch' || e.initiatorType === 'xmlhttprequest').slice(-5).map(e => Math.round(e.duration)))"`:
    the slowest of the last requests the action made. No request was made → the action is not timed.
- Evidence for an anomaly: a screenshot (**Screenshot to evidence**), or the matching console or list lines saved to
  a file, stored with `assay evidence add`.

## Saved sessions

Verified with `@playwright/mcp` 0.0.86: a session file can only be loaded when the MCP server starts
(`--storage-state <path>` with `--isolated`); otherwise the server keeps one persistent browser
profile, so a login survives between sessions.

- **One browser profile, one role at a time:** log in as the role with its credential (see **Open**). The
  persistent profile keeps the login for later sessions.
- **Another role:** log out in the app, then log in with the other role's credential the same way.
- **Path for the CLI driver or a server started with `--storage-state`:** `assay role state-path
  <role> --env <environment>`. Never read that file.
- **Expired:** a redirect to the login page or a 401 means the login is gone. Stop and report
  "session expired: <role>"; the user logs in again.
- Never use a tool that runs arbitrary code in the page to read or change cookies or storage.

## Close

`browser_close` when the last test is finished.
