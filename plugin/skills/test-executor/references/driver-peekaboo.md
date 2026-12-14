# Driver: Peekaboo (native macOS apps)

Use this reference for a desktop app whose driver is `peekaboo` (`assay app list`). The tools come from Peekaboo's MCP
server; their names end in the operation shown (the server prefix varies). Only you, the test-executor or explorer,
may use them, and never `agent`, `browser`, `analyze`, `clipboard`, `paste`, `space`, `app`, `window` or `dock`
(refused): Assay opens and closes the app itself.

## Contract

The full list is in `driver-contract.md`.

- **Session**: `assay browser open --session $S-<app> --env <environment> --app <app>` launches the app (or uses it
  as the user left it, if it already runs) and returns its `app_target`: the exact process, `PID:<pid>`. A role
  signs in at the start of the run: `assay secret fill` types the password into the focused field, or the user signs
  in.
- **Observe**: `see` with `app_target`: the app's front window, every element with an ID (`elem_2`), role, label,
  current value and whether it can be acted on, plus a screenshot and a snapshot ID.
- **Act**: `click`, `type`, `press`, `set_value`, `action`, `menu`, `dialog` on element IDs from the latest snapshot.
- **Evidence**: screenshots (the `see` screenshot, or `image` with `app_target`); window recordings with `capture`.
  No console or network.
- **Place**: the window title, then the screen inside it, e.g. `Acme Notes › Settings › Sharing`.
- **Safety boundary**: the app's own windows: every call carries `app_target`; never a whole-screen `see` or `image`
  (other windows may hold the user's private content).
- **Where it runs**: this Mac only, one app session at a time per app; needs Accessibility and Screen Recording for the
  program running Claude Code (`assay setup check` says what is missing).

## Open

`assay browser open --session $S-<app> --env <environment> --app <app>` → `app_target` (for example `PID:4321`: the
exact process, so a same-named app is never confused with it).
Keep it: every Peekaboo call below passes it. `launched: false` means the user already had the app open: work in it
as it is, and do not quit it.

## Snapshot

`see` with `app_target`. Read the `Window:` line first: if it is not the app's window you expect, stop and say so
(another window may be in front). Element IDs come from the latest snapshot only; take a new one after every action.

## Act

Act on an element ID from the latest snapshot, passing its `snapshot` ID: `click` (`on`), `type` (`on`, `text`,
`clear`), `set_value` (`on`, `value`), `press` (`keys`, e.g. `["cmd+a", "delete"]`), `menu` (the app's menu bar,
e.g. `File > Export…`), `dialog` (a sheet or alert of the app). An action may come back "dispatched, unverified":
that is not a pass. Take a fresh `see` (or `verify_state` with the condition you expect) and judge from what it shows.
`accept_dispatched: true` only lets a chord sequence continue; the check after it is still yours.

## Login

`see` first and focus the field (`click` on it); check in that snapshot that the focused element is the password
(secure) field when you fill a password. Then `assay secret fill <alias> --field username|password|totp --session
$S-<app> --app <app> --window "<the Window: title from that see>"`. Assay types the value itself, exactly as stored;
you never see it, never type a secret with `type`, and never copy a value you read in a snapshot into a result.
`confirmed: false` is normal (Peekaboo delivers keystrokes without confirming them): take a fresh `see` and check the
field is filled (a password field shows dots) before you go on. A refusal means the window was not named or not
the one in front: `see` again and pass its title. While Assay types, the value is briefly visible in this Mac's
process list (the same as the browser driver's `secret fill`).

## Screenshot to evidence

Save one per step: `image` with `app_target` and `path` set to an absolute path under `~/.assay/tmp/<run_id>/`
(e.g. `step-3-sharing.png`), then `assay run evidence <run_id> <path> --label "step 3: sharing sheet" --step 3
--kind screenshot`.

## Console, network and timing after a step (explorer)

For the explorer's "Notice what is odd". A native app has no console and no request list to read here, and no
clock inside the app: check only what is on screen (an error dialog, a blank or frozen window, a progress indicator
that does not end, figures that disagree). The time between your own tool calls is never a measurement, so nothing
is recorded as `slow` here; a window that visibly hangs is an `error` with a screenshot. Say what could not be
checked: survey mode finishes with `--unchecked console --unchecked network --unchecked timing`; story mode names
all three in the Return.

## Close

`assay browser close --session $S-<app>` when the last test is finished: it quits the app only if Assay launched it.
