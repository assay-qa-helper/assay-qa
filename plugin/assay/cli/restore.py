from pathlib import Path

from assay.cli import arg, command
from assay.cli._common import backend


@command("restore", "",
         help="Load a .assay bundle into this database in one transaction, verified against its manifest (row "
              "counts and evidence hashes) and rolled back on any mismatch. Refused when a bundled project already "
              "exists here, unless it is the one named by --replace-project KEY and confirmed with --confirm KEY. "
              "Other projects are never touched. --dry-run reports what would happen. Main session only.",
         args=[arg("file", help="the bundle file, e.g. acme.assay"),
               arg("--dry-run", action="store_true", help="check the bundle and the target, change nothing"),
               arg("--replace-project", default=None, help="the one existing project to replace with the bundle's"),
               arg("--confirm", default=None, help="the key of the project being replaced here, to confirm")])
def run(args):
    from assay.bundle.restore import restore
    file = Path(args.file).expanduser()
    return {"file": str(file),
            **restore(backend(), file, args.dry_run, args.replace_project, args.confirm)}
