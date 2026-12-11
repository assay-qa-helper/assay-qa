# Driver contract

A driver is how an agent operates one app: an MCP server or a CLI, plus a reference like `driver-mcp.md` or
`driver-cli.md`. Every driver reference starts with a `## Contract` section that answers each item below, so the
explorer and test-executor can work the same way whatever the app is, and `assay setup check` can say what a driver
offers.

- **Session**: how a session starts and ends, how a role signs in, and how that login is saved and reused.
- **Observe**: what the agent reads to see the app: an element snapshot with refs (preferred: act on a ref from the
  latest snapshot), or a screenshot only.
- **Act**: the actions (click, fill, type, select, press, hover) and what they target: a ref, or coordinates for
  screen-only drivers.
- **Evidence**: which evidence it can produce: screenshots, page or window snapshot, video, console, network, app
  logs. A driver never promises evidence it cannot produce.
- **Place**: what identifies a place in the app map: a URL path for web apps, a window and screen for desktop apps
  (for a desktop app over CDP: the window title, then the screen inside it, e.g. `Acme Notes › Settings › Sharing`).
- **Safety boundary**: what the driver may touch: allowed origins for web, allowed windows or processes for desktop.
- **Where it runs**: on which machines it works (this computer, a VM, Docker, a remote screen) and whether several
  runs can go in parallel.
