from pathlib import Path

from assay.cli import arg, command
from assay.cli._common import backend


@command("backup", "",
         help="Export whole projects (--project KEY, repeatable, or --all) into a .assay bundle: their rows, the "
              "users they reference (name and email only), and their evidence bytes. Refs and rows that point "
              "outside the chosen projects are left out and counted. Refused when a stored secret value appears in "
              "any row. Main session only.",
         args=[arg("--project", action="append", default=None, help="project key; repeat for several"),
               arg("--all", action="store_true", help="every project in the database"),
               arg("--out", required=True, help="the bundle file to write, e.g. acme.assay"),
               arg("--allow-missing-evidence", action="store_true",
                   help="back up even though some evidence rows have no bytes anywhere"),
               arg("--force", action="store_true", help="overwrite --out if it already exists")])
def run(args):
    from assay.bundle.backup import backup
    out = Path(args.out).expanduser()
    manifest = backup(backend(), out, args.project, args.all, args.allow_missing_evidence,
                      args.force)
    return {"out": str(out), **manifest}
