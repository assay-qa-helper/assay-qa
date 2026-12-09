from assay import config, dbswitch
from assay.cli import arg, command


@command("db", "status", help="Show which database Assay uses: mode, redacted address, server and schema versions, "
                              "projects, size and evidence blob bytes. Never prints a password.")
def status(args):
    return dbswitch.status(config.load())


@command("db", "use",
         help="Switch the database to local, remote (--url) or previous after checking the target (reachable, "
              f"PostgreSQL {dbswitch.MIN_SERVER_VERSION // 10000} or newer, schema not newer than this Assay, "
              "can create a temp table). Data is never moved or merged; there is no fallback to the other "
              "database. Switching to a remote first copies cached evidence into the current database.",
         args=[arg("target", choices=["local", "remote", "previous"]),
               arg("--url", default=None, help="the remote PostgreSQL connection string (required for remote)"),
               arg("--allow-missing-evidence", action="store_true",
                   help="switch to a remote even though some evidence rows have no bytes anywhere")])
def use(args):
    return dbswitch.use(args.target, args.url, args.allow_missing_evidence)
