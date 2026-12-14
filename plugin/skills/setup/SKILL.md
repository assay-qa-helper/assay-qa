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
settings already saved (see step 0). That form is Claude Code's and can come up empty although Assay still has
the answers (after a reinstall, for example): tell the user so before sending them there. Filling in only the
field to change is enough — the fields left blank keep the values Assay has.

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
   the Atlassian plugin for Jira, Microsoft's Azure DevOps MCP server for Azure Boards, or GitLab's own MCP server), Assay uses it and `assay setup check` shows `tracker: mcp`, or
   `tracker: mcp_available` with the one command that switches to it: run that, and never ask for a
   token then. If the install answers chose tracker access `mcp`, there is no token to store: check
   that `/mcp` lists the tracker's MCP server as connected. If it is missing, show the user how to add
   it and let them run it themselves (YouTrack:
   `claude mcp add --transport http youtrack https://<instance>/mcp --header "Authorization: Bearer <token>"`
   in their own terminal; Jira: install the Atlassian plugin; Azure Boards: the **Azure DevOps MCP** steps
   below; GitLab: the **GitLab MCP** steps below). Then skip the API part of this step.
   - **GitLab MCP** (tracker access `mcp`, GitLab). GitLab's own MCP server signs in with OAuth, not with a
     personal access token (it rejects legacy tokens). Set `tracker.type gitlab`, `tracker.base_url <instance url>`
     (default `https://gitlab.com`) and `tracker.default_repo <group/project>` so issue keys resolve.
     - The user runs this in their own terminal:
       `claude mcp add -s user --transport http GitLab https://<host>/api/v4/mcp` (`<host>` is `gitlab.com` or
       their self-managed host). Then they run `/mcp` in Claude Code and sign in to GitLab in the browser.
     - MCP access must be allowed: on GitLab.com, by an owner of the top-level group; on a self-managed
       instance, by an administrator. If the sign-in works but the tools are missing or refused, check that
       setting first.
     - After install, read the server's tool list (names and input schemas) into a JSON file `F` and run
       `assay integrations compare --category trackers --server gitlab-mcp --tools-file F`. `matches: true`:
       done, `assay integrations detect --category trackers` shows its status line. On a mismatch, map it the
       Other way, as in the Azure DevOps MCP steps above (`assay integrations map-other`, the user's yes, then
       `assay integrations save-custom --category trackers --tool gitlab ...`). Never save a custom entry for a
       server that matches.
   - **Azure DevOps MCP** (tracker access `mcp`, Azure Boards). Microsoft's MCP servers support only
     **Azure DevOps Services** (`dev.azure.com`, `*.visualstudio.com`). On an Azure DevOps Server (collection) URL,
     `assay setup check` says so: offer tracker access `api` only, explain why, and continue with the
     **Azure Boards** API steps below. Also set `tracker.type azure`, `tracker.base_url <org url>` and
     `tracker.project <team project>` so story keys and links resolve.
     - Recommended, the local server (the user runs it in their own terminal):
       `claude mcp add --transport stdio azure-devops -- npx -y @azure-devops/mcp <org>`, optionally limited
       with `-d core work work-items repositories`. Sign-in: `interactive` (the default, a browser sign-in),
       `azcli` (`--authentication azcli`, uses `az login`), or `pat` (`--authentication pat` with
       `PERSONAL_ACCESS_TOKEN` set to the base64 of `<any>:<pat>`).
     - Alternative, Microsoft's remote server:
       `claude mcp add --transport http ado https://mcp.dev.azure.com/<org> --client-id <id> --callback-port 3118`.
       It signs in with Entra ID only and needs a custom Entra app registration for Claude Code (the Learn page
       "Remote Azure DevOps MCP Server"); it has no verified map, so it always goes through the Other mapping below.
     - After install, read the server's tool list (names and input schemas) into a JSON file `F` and run
       `assay integrations compare --category trackers --server azure-devops-mcp --tools-file F`. `matches: true`:
       done, `assay integrations detect --category trackers` shows its status line. Never save a custom entry
       for a server that matches: the verified map already classifies every tool it names.
     - A mismatch (for example an install older than 2.9.0, whose tools were named like `wit_get_work_item`):
       map it the Other way. `assay integrations map-other --category trackers --server <configured name>
       --tools-file F`, show the user the proposal (reads, read actions, key arguments, creates, notes), and
       only after their yes `assay integrations save-custom --category trackers --tool azure --server
       <configured name> --mapping '<mapping>' --read-tools '<read_tools>' --read-actions '<read_actions>'
       --key-args '<key_args>' --create-tools '<create_tools>' --scope-tools '<scope_tools>' --tools-file F`.
       Save a custom entry only when compare reports a mismatch; `save-custom` refuses a tool list that
       matches the verified map. (Extra tools of a newer server do not make a mismatch: compare lists them, and
       until a later Assay maps them they count as tracker writes. Neither does a server started with a domain
       filter such as `-d core work work-items repositories`: compare matches when every tool of the contract
       map is present, and lists the tools of the omitted domains as `missing`; `required_missing` names the
       contract tools that are absent.)
     - Bug type: projects on the Basic process (or one inherited from it) have no Bug work item type. Check with
       the MCP tool `wit_work_item`, action `get_type`, `workItemType` `Bug` (and the team project). If it errors
       or returns no type, run `assay project set KEY bugs.type Issue --base-version N`, so bugs are filed as
       Issues.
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
   - **Azure Boards:** ask for the organization URL (`https://dev.azure.com/<org>`, or
     `https://<org>.visualstudio.com`); on Azure DevOps Server, the **collection URL** (for example
     `https://tfs.corp/tfs/DefaultCollection`), not a project or work item URL. Then `tracker.type azure`,
     `tracker.base_url <url>`, `tracker.token_alias azure` and `tracker.project <team project>` (the Azure DevOps
     team project the stories live in). The token is a personal access token: User settings › Personal access
     tokens, scopes **Work Items (Read & write)** and **Code (Read & write)**; the user stores it with
     `assay secret set azure`. Alias `azure`. Once it is stored, run `assay story process`: it prints the
     project's process and whether it has the Bug work item type. When `bugs_type` is `Issue` (the Basic
     process, or one inherited from it), run `assay project set KEY bugs.type Issue --base-version N`, so bugs
     are filed as Issues.
     Code host: when the team's repositories are on Azure Repos, each repo in `code.repos` (step 10) gets
     `host: azure` (`code.repos.<name>.host azure`) and its `remote` set to `project/repo`
     (`code.repos.<name>.remote "Acme Notes/acme-web"`); the token above (Code scope) reads it.
   - **GitLab:** ask for the instance URL (`https://gitlab.com`, or the self-managed host; default
     `https://gitlab.com`) and the default project as `group/project` (or `group/sub/project`). Then
     `tracker.type gitlab`, `tracker.base_url <url>`, `tracker.token_alias gitlab` and
     `tracker.default_repo <group/project>`. Without `tracker.default_repo`, `#12` is not a key and bug filing has
     no project; keys are then written `group/project#12`. Optional: `tracker.repos` (more projects to read
     issues from), `tracker.group` (a group to search across), `bugs.project` (the project bugs are filed in, when
     not the default) and `bugs.labels` (labels added to each bug). The token is a personal access token
     (Preferences › Access tokens) with the scope **`api`**, or **`read_api`** for read-only use; the user
     stores it in their terminal with `assay secret set gitlab`. Alias `gitlab`.
     Code host: when the team's repositories are on GitLab, each repo in `code.repos` (step 10) gets
     `host: gitlab` (`code.repos.<name>.host gitlab`) and its `remote` set to `group/sub/project`
     (`code.repos.<name>.remote acme/notes`); the same token reads merge requests.
     GitLab's command line `glab` is optional: Assay does not need it. If it is installed, issue writes through it
     (`glab issue note|update|close`, `glab api`) need the same approval as API and MCP writes (see
     docs/integrations.md, "GitLab: the `glab` command line").
   - **Code on GitLab, tracker not GitLab** (Jira, YouTrack or Azure Boards for the stories): each repo in
     `code.repos` gets `host: gitlab` (`code.repos.<name>.host gitlab`) and `remote` set to `group/project`
     (`code.repos.<name>.remote acme/notes`). Then `code_hosts.gitlab.base_url <url>` (the GitLab instance URL,
     `https://gitlab.com` or the self-managed host) and `code_hosts.gitlab.token_alias <alias>` (for example
     `gitlab`); the user stores a GitLab token (scope `read_api`, or `api` to post) in their terminal with
     `assay secret set <alias>`. Without them Assay cannot search the repository's merge requests.
   If stories have fields where people put the branch name or pull request links, set
   `tracker.fields.branch` / `tracker.fields.pull_request` to those fields' names as the tracker
   shows them. Then ask the user to create the token and store it **themselves** so it never enters
   the chat: tell them to run `assay secret set <alias>` (`youtrack`, `jira` or `azure`), or `gitlab` for GitLab, in their own terminal, not
   in this chat, and paste the token there. Assay installs that `assay` command at `~/.local/bin/assay` on macOS
   and Linux; when `assay setup check` has an `assay command:` hint, pass on its line. If the command is not found,
   give them the full path instead: `"<plugin root>/bin/assay" secret set <alias>`, with the plugin root written
   out (run `echo "${CLAUDE_PLUGIN_ROOT}"` to get it). Never ask them to paste a token into the conversation.
5. **Browser driver.** Explain that Assay drives the browser through either the Playwright MCP
   plugin or the Playwright CLI, and that companies approve different tools. Ask which one their
   company allows. Set it for the project with `assay project set KEY browser_driver mcp|cli
   --base-version N` (a personal override is `assay config set browser_driver mcp|cli`). Both log in by
   themselves with the stored credentials. With the MCP driver, `assay setup check` then gives a
   `playwright_mcp` hint until Claude Code passes Assay's secrets file to Playwright MCP: show the user the
   `env` entry it names, and with their consent add it to `~/.claude/settings.json` (merge it into an existing
   `env` block; Read the file first and keep everything else), then ask them to start a new Claude Code
   session. That file holds the stored credential fields (not tokens, not authenticator keys), mode 0600 like
   `secrets.yml`; Assay rewrites it when a secret changes, and Playwright MCP reads it when it starts, so after
   `assay secret set` the user reconnects it (`/mcp` → playwright → Reconnect).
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
   --base-version N` (plus `code.repos.<name>.remote owner/name` for GitHub pull requests; on Azure Repos
   `code.repos.<name>.host azure` and `code.repos.<name>.remote project/repo`). If they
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
13. **Test management (optional).** Assay publishes tests and results to Xray, TestRail, Allure TestOps or another
   test-management tool only through the tool's MCP server (Assay has no API client for them). Skip this when the project already has
   `test_management` (`assay setup check` shows it) and the user wants nothing changed.
   1. Ask: "Which test-management tool does your team use?" with the options Xray (Cloud) · TestRail · Allure
      TestOps · None · Other. **None**: stop here, nothing is saved. Xray (Cloud), TestRail and Allure TestOps
      are the tools `xray-cloud`, `testrail` and `allure-testops`. **Other** means a test-management tool that is
      none of these (Qase, TestLink, …): ask for a short lowercase name for the tool (`qase`, `testlink`:
      letters, digits and dashes; Assay refuses a name that looks like a catalog tool or a tracker and says which to
      use), and ask which MCP server in Claude Code is that tool's; then map it as in step 4. When the project already has a
      `test_management.tool` that is not a catalog tool, reuse that name and its `test_management.server` (a
      teammate set it up): do not ask for a new name, save only this machine's mapping (step 4) under that server
      name, and change no project setting; links recorded under that tool name stay valid only if the name stays.
   2. Run `assay integrations detect` and look for a configured server of the chosen tool (it matches Claude
      Code's MCP list by the catalog's `recognise` hints and reports its capabilities). A `recommended` server is
      used as it is. A `known` server is recognised but its catalog map is not verified (often empty, so every one
      of its tools is gated): explore and map it exactly as in step 4, under its configured name from the detect
      output. The mapping the user approves then replaces the catalog's entry for that server.
   3. None found: show the recommended server (the official one when it exists and is usable; otherwise the best
      known one, with why), its install steps, and the known alternatives, from the catalog
      (read the tool's entries in `${CLAUDE_PLUGIN_ROOT}/assay/integrations/catalog.yml`: each server's label,
      `level` recommended or known, `official`, `install`). The user installs it themselves; setup waits, or the user continues later (run this step again then).
      Never install a server or run its install command for them.
   4. **Other** (a server the catalog does not list), or a `known` server from step 2: read the server's tool list
      from Claude Code's MCP list (names and input schemas) into a JSON file, run `assay integrations map-other
      --server <name> --tools-file <file>`. The proposal is matched by tool names; check it against the schemas and
      descriptions, fill in an operation it missed when a tool plainly does it (for example a `mutate_run` that
      creates runs), and remove a match that is wrong. Show the user the mapping, the read tools and the
      capabilities (for example "no file upload: results without evidence"; the report says the same for any
      operation the server lacks). Save it only after the user's approval, under the server's configured name:
      `assay integrations save-custom --tool <xray-cloud|testrail|allure-testops> --server <name> --mapping '<json>'`,
      or for an Other tool `assay integrations save-custom --tool <name> --server <server name> --mapping '<json>'`
      with the tool name from step 1.
      Pass `--verified '["upload_results_file"]'` (or `attach_evidence`) only for an evidence operation whose
      input schema was confirmed to take a file path (`path`, `file_path` or `filepath`); every other evidence
      operation stays unverified and Assay then publishes without that evidence. The mapping stays in this
      machine's config, never in the project.
   5. Check: call the server's `list_projects` (or its equivalent) through Claude Code and let the user choose the
      project or space. Then store, each with `--base-version N` taken from the previous command:
      `assay project set KEY test_management.tool <tool>`, `test_management.server <server id or custom name>`,
      `test_management.project <key>`, and `test_management.folder_root <folder>` if tests go under a folder.
      Then `assay tm reach`: it says whether Assay can read the tool itself (direct) or an agent carries the
      answers (carried); neither needs a token. Tell the user which, and that existing tests can be brought in
      and sync configured with "set up sync" (assay:test-sync).
      Evidence defaults to passed `final` (the final screenshot), failed `full` (step screenshots, page snapshot,
      console errors, failed requests, video) and video `failed`; change one only if asked, with
      `test_management.evidence.passed final|steps|none`, `test_management.evidence.failed full|screenshots|none`,
      `test_management.evidence.video failed|never`. If the team renamed the tool's result statuses, map them with
      `test_management.statuses.<pass|fail|blocked|data_issue|not_run> "<status name>"`. For an Other tool Assay
      knows no status names: read them from the server when it has a plainly-read status tool (a `get_statuses`,
      `list_statuses` or similar read tool from step 4), otherwise ask the user, and store them;
      `test_management.statuses.pass`, `test_management.statuses.fail` and `test_management.statuses.blocked` are required
      (data issues use blocked's name unless `data_issue` is set; without `not_run`, tests that did not run are not
      sent). The values are plain text (`none` is a real choice); `null` removes a setting. Evidence over the
      server's size limit is left out and named in the item's comment. Then report the capabilities, for example
      "Xray via xray-cloud-plugin: tests ✓ sets ✓ plans ✓ executions ✓ evidence ✓" (`assay integrations detect`
      prints the report).

## Windows

Assay runs in Claude Code on Windows too. Claude Code there needs **Git for Windows**: its Bash tool and Assay's
hooks run in Git Bash. For the Playwright CLI driver install **Node.js** (then `npm install -g
@playwright/cli@latest`). The first start, or `/assay:setup`, installs an **x64 Python 3.12** for Assay through uv
(the local database ships only for that Python; Windows on ARM runs it under emulation), so nothing else is needed.
If `assay setup check` says Assay's Python is ARM64, run `/assay:setup` again, or point Assay at another Postgres
with `database_url`. Files under `~/.assay` are protected by the user profile's permissions there (Windows has no
`chmod 600`). Claude Code runs `bin/assay` in Git Bash; for typing Assay commands yourself in PowerShell or cmd
(for example `assay secret set`), Assay keeps `%USERPROFILE%\.local\bin\assay.cmd` at each start and puts that folder on the user's Path itself;
when `assay setup check` has an `assay command:` hint (open a new window, or add the folder by hand when that
failed), pass it on.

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
