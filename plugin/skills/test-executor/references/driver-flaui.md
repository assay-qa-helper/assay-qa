# Driver: FlaUI (native Windows apps)

Use this reference for a desktop app whose driver is `flaui` (`assay app list`). The tools come from FlaUI-MCP (or
WinPilot.Mcp, which has the same tools); their names start with `windows_` (the server prefix varies). Only you, the
test-executor or explorer, may use them, and never `windows_launch` or `windows_close` (refused): Assay opens and
closes the app itself.

## Contract

The full list is in `driver-contract.md`.

- **Session**: `assay browser open --session $S-<app> --env <environment> --app <app>` starts the app (or uses it as
  the user left it, if it already runs) and returns its `pid` and `window` title. You find that window's handle once
  and pass it on every call. A role signs in at the start of the run: `assay secret fill` fills the focused field, or
  the user signs in.
- **Observe**: `windows_snapshot` with the handle: the window's accessibility tree, each element with a ref
  (`w1e5`), role, name and state. `windows_get_text` reads an element's text or value.
- **Act**: `windows_click`, `windows_fill`, `windows_type`, `windows_send_keys`, `windows_batch` on refs from the
  latest snapshot.
- **Evidence**: screenshots of the app's window (`windows_screenshot` with the handle). No console, network or
  video.
- **Place**: the window title, then the screen or dialog inside it, e.g. `Acme Client › Settings › Sharing`.
- **Safety boundary**: the app's own window: every call carries its handle; never a snapshot or screenshot without
  one (that falls back to whatever window is in front, which may hold the user's private content), never
  `fullScreen`.
- **Where it runs**: this Windows computer only, one session at a time per app.

## Open

`assay browser open --session $S-<app> --env <environment> --app <app>` → `pid`, `window` (its title) and
`launched`. Then `windows_list_windows` and take the handle of the line whose title is exactly `window` (when
several match, the one whose process is the app's). Keep that handle: every call below passes it. `launched: false`
means the user already had the app open: work in it as it is, and do not close it. If the window title changes
later (a document name, a dialog), list the windows again and pick the app's window by its new title.

## Snapshot

`windows_snapshot` with the handle and `maxDepth` 20. Read the window line first: if it is not the app's window,
stop and say so. Refs come from the latest snapshot only; take a new one after every action that changes the screen.

## Act

Act on refs from the latest snapshot. For a text field prefer `windows_fill` (sets the value, no keystrokes). When
a field does not take `windows_fill`, use `windows_type`, then `windows_get_text` on it: the text must be exactly
what you typed. If it is not (simulated keys can arrive changed), clear it (`windows_fill` with `""`, or
`windows_send_keys` `["Ctrl+A", "Delete"]`) and type once more; if it is still wrong, report the step as blocked
with what the field shows. `windows_click` for buttons, menu items and tabs; `windows_send_keys` for shortcuts.
A dialog the app opens is its own window: list the windows again and work in it by its handle.

## Login

`windows_click` the field first (focus must be in it), and check in a fresh snapshot that the focused element is
the field you mean (for a password, the password box). Then `assay secret fill <alias> --field username|password|totp
--session $S-<app> --app <app>`. Assay sets the value itself; you never see it, never type a secret with
`windows_type` or `windows_fill`, and never copy a value you read into a result. `focus_elsewhere` means focus left
the app (another window took it): click the field again and retry once. A password is not read back
(`confirmed: false` is normal): check in a fresh snapshot that the field shows it is filled before you go on.

## Screenshot to evidence

Save one per step: `windows_screenshot` with the handle and `savePath` set to an absolute path under
`~/.assay/tmp/<run_id>/` (e.g. `step-3-sharing.png`), then `assay run evidence <run_id> <path> --label "step 3:
sharing dialog" --step 3 --kind screenshot`.

## Console, network and timing after a step (explorer)

For the explorer's "Notice what is odd". A native app has no console and no request list to read here, and no
clock inside the app: check only what is on screen (an error dialog, a blank or frozen window, a progress indicator
that does not end, figures that disagree). The time between your own tool calls is never a measurement, so nothing
is recorded as `slow` here; a window that visibly hangs is an `error` with a screenshot. Say what could not be
checked: survey mode finishes with `--unchecked console --unchecked network --unchecked timing`; story mode names
all three in the Return.

## Close

`assay browser close --session $S-<app>` when the last test is finished: it closes the app only if Assay started
it.
