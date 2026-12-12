---
name: setup
description: Use on first use of Assay, or when an assay command or hook reports that the database, project, tracker token or browser driver is missing. Installs the local environment and configures the project.
---

# Assay setup

`assay` below means `"${CLAUDE_PLUGIN_ROOT}/bin/assay"`. Every command prints one JSON object; read it
and act on `hints`.

Most of setup happens without this skill: when the plugin is installed, Claude Code asks for the
tracker, its URL and token, the project, the browser driver and the environments, and on the next
start Assay installs itself in the background and applies those answers. Assay keeps the answers, so
they still apply when the first install failed and is finished later. This skill finishes what is
left: start with `assay setup check` and skip every step it already shows as done; never ask again for
something the install form covered. Install answers can be changed with
`/plugin configure assay@assay`; Assay applies them on the next start, except answers that differ from
settings already saved (see step 0).

0. **Existing data.** Uninstalling the plugin never touches `~/.assay`: the database, config, secrets and
   saved answers stay, and a reinstall finds them. When `assay setup check` shows `existing_install`
   (projects with their test and run counts, where the config came from, the database), tell the user their
   data was found and will be reused. When it also shows `pending_changes`, the install answers differ from
   the saved settings and nothing was changed: show the user the fields (names; token and database URL
   values are never shown), and ask which they want: **keep** the saved settings
   (`assay setup reuse --keep`) or **replace** them with the install answers (`assay setup reuse --replace`,
   which first copies the saved settings to `~/.assay/backups/<timestamp>/`). Never choose for them. Then
   skip every step `assay setup check` shows as done.

1. **Install.** If `assay setup check` fails or reports no venv, run `"${CLAUDE_PLUGIN_ROOT}/bin/assay-setup"`.
   It finds Python 3.11 or 3.12; if the machine only has another version, it installs uv and a Python
   3.12 inside `~/.assay` by itself (nothing else on the machine changes). It then creates
   `~/.assay/venv`, starts the local database and applies the saved install answers. Only if it still
   fails, read `~/.assay/state/setup.failed` and `~/.assay/logs/setup.log` and fix the cause with the
   user (usually no network to PyPI or to the Python downloads).
2. **Who is testing.** If `assay config show` has no `user.name`, take the name and email from
   `git config user.name` and `git config user.email` and ask the user only to confirm them (ask for
   them only when git has none), then `assay config set user.name "<name>"` and
   `assay config set user.email "<email>"`. Every record they create carries this name.
3. **Project.** Skip this when `assay setup check` shows a project. Otherwise ask for a short project key (2–16 upper-case letters or digits) and a name.
   `assay project create KEY --name "<name>"`, then `assay project use KEY`.
4. **Tracker.** When no token was given and Claude Code already has the tracker's MCP server (YouTrack's,
   or the Atlassian plugin for Jira), Assay uses it and `assay setup check` shows `tracker: mcp`, or
   `tracker: mcp_available` with the one command that switches to it: run that, and never ask for a
   token then. If the install answers chose tracker access `mcp`, there is no token to store: check
   that `/mcp` lists the tracker's MCP server as connected. If it is missing, show the user how to add
   it and let them run it themselves (YouTrack:
   `claude mcp add --transport http youtrack https://<instance>/mcp --header "Authorization: Bearer <token>"`
   in their own terminal; Jira: install the Atlassian plugin). Skip the rest of this step.
   Otherwise (access `api`), set each value with `assay project set KEY <path> <value> --base-version N`,
   taking `N` from the previous command's `settings_version`.
   - **YouTrack:** ask for the base URL (for example `https://youtrack.example.com`), then
     `tracker.type youtrack`, `tracker.base_url <url>`, `tracker.token_alias youtrack`. If the team
     renamed the State or Sprint fields, also set `tracker.fields.status` / `tracker.fields.sprint`.
     The token is a permanent token (Profile → Account Security → Tokens); alias `youtrack`.
   - **Jira:** ask for the base URL (Jira Cloud: `https://<site>.atlassian.net`), then
     `tracker.type jira`, `tracker.base_url <url>`, `tracker.token_alias jira`. On Jira Cloud also
     `tracker.email <email of the account that owns the token>`; the token is an API token from
     id.atlassian.com → Security → API tokens. On Jira Server / Data Center leave the email unset; the
     token is a personal access token (Profile → Personal Access Tokens). If the sprint field is not
     called `Sprint`, set `tracker.fields.sprint` to its display name. Alias `jira`.
   If stories have fields where people put the branch name or pull request links, set
   `tracker.fields.branch` / `tracker.fields.pull_request` to those fields' names as the tracker
   shows them. Then ask the user to create the token and store it **themselves** so it never enters
   the chat: tell them to type `! "${CLAUDE_PLUGIN_ROOT}/bin/assay" secret set <alias>` (`youtrack`
   or `jira`) and paste the token. Never ask them to paste a token into the conversation.
5. **Browser driver.** Explain that Assay drives the browser through either the Playwright MCP
   plugin or the Playwright CLI, and that companies approve different tools. Ask which one their
   company allows. Set it for the project with `assay project set KEY browser_driver mcp|cli
   --base-version N` (a personal override is `assay config set browser_driver mcp|cli`).
6. **Apps (optional).** By default a project tests one web app, `web`. If the product has more (a second web
   app such as a back office, or a desktop client), ask for each a short name and what it is, and add it:
   `assay app add <name> --kind web|desktop --description "<text>" --base-version N`. Desktop apps need a
   driver. Their addresses come with the environments (6b). Their driver: `cdp` for an
   Electron or WebView2 app; `peekaboo` for any other macOS app: the user installs Peekaboo (`brew install
   openclaw/tap/peekaboo`) and adds its MCP server to Claude Code (`claude mcp add peekaboo -- peekaboo mcp`, then
   a new session), and grants Accessibility and Screen Recording to the program running Claude Code; `assay setup
   check` names what is missing (in a Terminal session macOS may attribute it to the `claude` program itself).
   A Peekaboo app's build is the full path of its `.app`. `flaui` for a native Windows app (Assay running on that
   Windows computer): the user installs FlaUI-MCP (a release `FlaUI.Mcp.exe`, or `dotnet build` with the .NET 8
   SDK from https://github.com/shanselman/FlaUI-MCP) and adds it to Claude Code (`claude mcp add flaui --
   <path>\FlaUI.Mcp.exe`, then a new session); WinPilot.Mcp works the same way. A FlaUI app's build is the full
   path of its `.exe`. Windows-MCP is known but not supported: its snapshots cover the whole desktop and it ships
   shell and registry tools.
6b. **Environments.** Ask which environments tests run against (for example `local`, `staging`) and
   their base URLs. Set each with `assay project set KEY environments.<name> <url> --base-version N`.
   Internal and local URLs are fine: the browser runs on this machine.
   With more than one app (6), give each other app its address per environment:
   `assay env app-set <env> <app> --url <url>` (web) or `--build <path or version> [--server <host>]`
   (desktop), with `--base-version N`. Where the user runs an app (a VM, Docker, a remote screen) is their
   own setting: `assay machine add …` and `assay machine use <machine> --env <env> --app <app>`; nothing
   but `local` drives anything yet.
   Then ask once whether there are rules for using an environment (reserve it first, connect a VPN, a
   deploy window). Team rules: `assay env rule-add <env> --id <id> --when before|while --do "<text>"
   [--undo "<text>"] --base-version N`; the user's own steps: the same with `--local` instead of
   `--base-version`. Rules can also be added any time later.
   Roles that log in with an authenticator app (2FA codes), **test accounts only** (whoever holds the key
   holds the second factor): register the login as `assay credential add <alias> --type login_totp`. The
   key is shown only while 2FA is being set up (QR code, often also a "can't scan?" key), so set it up
   (again) for that account, or add a second authenticator where the sign-in system allows several:
   - **Playwright CLI driver:** open the 2FA setup page in a CLI session (the user logs in), then
     `assay secret capture-totp <alias> --session $S`. Assay reads the key from the page itself and stores
     it; nobody sees it. Confirm the setup with `assay secret fill <alias> --field totp --target <ref>
     --session $S`. `totp_not_found`: the page shows no key (ask the user to reveal it, e.g. "can't
     scan?"); `totp_ambiguous`: more than one, show only the one being set up.
   - **Otherwise:** the user stores the key with `! assay secret set <alias>.totp` (never in chat). Only if
     the project allows it (`secrets.allow_visible_totp_capture`, which puts the key in the session log):
     `assay secret capture-totp <alias> --from-text "<otpauth:// link or key>"`.
   Setting up 2FA changes the account: do it only on the user's yes. SMS, e-mail or push codes cannot be
   generated: the user signs in once and the session is saved.
7. **Check.** Run `assay setup check` until `database` is `ok`, `tracker` is `ok` and
   `driver_available` is true. For each remaining hint, tell the user exactly what to do.
8. **Roles and exploration (optional).** For exploring the app, ask which roles matter (for example
   admin, member, guest) and save each: `assay project set KEY roles.<name>.description "<text>"
   --base-version N` (and `roles.<name>.login_url <url>` if the login page is not the start page).
   Explain each environment's exploration flag: names like local, dev, test, staging and sandbox are
   open to exploration; everything else (production included) is closed until the user says so with
   `assay project set KEY environments.<name> '{"url": "<url>", "exploration": "allowed"}' --base-version N`
   (`disposable` also allows destructive actions where an area permits them). Show the safety defaults
   (stay on the app's own address, look but never delete, pay, send or invite, 20 minutes or 40 pages
   per exploration) and change `exploration.*` only if the user asks. For each role, have the user log
   in once so the session can be saved (driver reference § Saved sessions).
9. **Evidence (optional).** Every step gets a screenshot, and every failure gets a final screenshot,
   the page snapshot, console errors and failed network requests. Runs can also be recorded on video:
   `failures` (default — kept only when something went wrong), `always`, or `off`:
   `assay project set KEY evidence.video failures --base-version N`. With the Playwright MCP driver,
   video needs the server started with `--caps devtools`; the Playwright CLI records out of the box.
   Evidence per passed step: `light` (default — screenshot and network list; faster) or `full` (also the page
   HTML after every step, for audits): `assay project set KEY evidence.steps full --base-version N`. Failing
   steps always get the full failure evidence.
10. **Code and automation (optional).** If the user wants code-level analysis, ask for local clones
   of the relevant repositories and save each: `assay project set KEY code.repos.<name>.path <path>
   --base-version N` (plus `code.repos.<name>.remote owner/name` for GitHub pull requests). If they
   hand tests to automation, save the automation code's local path: `assay project set KEY
   automation.repo <path> --base-version N`. Bug fields are learned on the first bug triage.
11. **Existing knowledge (optional).** If the team has documentation or a Markdown knowledge base,
   offer the assay:knowledge skill to bring it in.
12. **Agent models (optional).** Show the defaults: the tech analyst runs on Opus; the explorer on
   Sonnet with high effort; the test reviewer on Sonnet; the test executor on Sonnet with medium
   effort. A team changes one with `assay project set KEY agents.<agent>.model <model> --base-version N`;
   a tester with `assay config set agents.<agent>.model <model>`, which wins. `.effort` sets the
   thinking effort the same way, and the value `none` removes an override. If the account may not
   use a model, Claude Code or Assay falls back to an allowed one.

## Windows

Assay runs in Claude Code on Windows too. Claude Code there needs **Git for Windows**: its Bash tool and Assay's
hooks run in Git Bash. For the Playwright CLI driver install **Node.js** (then `npm install -g
@playwright/cli@latest`). The first start, or `/assay:setup`, installs an **x64 Python 3.12** for Assay through uv
(the local database ships only for that Python; Windows on ARM runs it under emulation), so nothing else is needed.
If `assay setup check` says Assay's Python is ARM64, run `/assay:setup` again, or point Assay at another Postgres
with `database_url`. Files under `~/.assay` are protected by the user profile's permissions there (Windows has no
`chmod 600`). Claude Code runs `bin/assay` in Git Bash; for typing Assay commands yourself in PowerShell or cmd
(for example `assay secret set`), use `bin\assay.cmd` in the same plugin folder (Claude can tell you the path:
`${CLAUDE_PLUGIN_ROOT}\bin\assay.cmd`).

## Moving to a shared database

Only when the user wants to move from the local database to a shared PostgreSQL. These commands are for the main
session only; never hand them to a helper agent. Walk the user through them in order:

1. `assay evidence sync` copies evidence held only in this machine's cache into the database and lists what is lost.
2. `assay backup --all --out <file>.assay` writes every project, its rows and its evidence bytes into one bundle.
   It is refused if a stored secret value appears in any row.
3. `assay db use remote --url <postgresql://…>` switches to the shared database (it runs the evidence sync first).
4. `assay restore <file>.assay` loads the bundle into the now-empty shared database, all or nothing, and verifies
   row counts and evidence hashes. A project that already exists there is refused unless the user replaces that one
   project with `--replace-project KEY --confirm KEY`; `--dry-run` checks first and changes nothing.

Switching databases never moves data by itself; the backup and restore do. `assay db use previous` goes back.

Finish with one line: project, tracker, browser driver and database status.
