from pathlib import Path

from assay.cli import arg, command
from assay.cli._common import backend
from assay.errors import Invalid


@command("import", "",
         help="Merge projects from a .assay bundle, or straight from the other configured database (--from "
              "local|previous), into this database without overwriting anything: new rows are added, differing "
              "rows are conflicts you decide (--decisions FILE, naming the bundle's sha256), keys that clash are "
              "renumbered with an alias. Each source project goes in with --map SRC=DST (DST an existing project "
              "key, or 'new'; repeatable, several sources may share a DST) or, for a bundle of one project, "
              "--into-project KEY. --dry-run shows the plan and saves it as an import_preview artifact. Archives "
              "the source project afterwards: in this database when the file's project also lives here (a "
              "same-database merge), in the source database with --from. Main session only.",
         args=[arg("file", nargs="?", default=None, help="the bundle file; or use --from"),
               arg("--from", dest="source", choices=["local", "previous"], default=None,
                   help="import from the database `db use local|previous` would switch to (it is not switched to)"),
               arg("--into-project", default=None, help="the existing project a one-project bundle goes into"),
               arg("--map", action="append", default=None, metavar="SRC=DST",
                   help="where a source project goes: an existing project key or 'new'; repeat per project"),
               arg("--dry-run", action="store_true", help="plan and report, change nothing but the preview artifact"),
               arg("--decisions", default=None, help="a JSON file of conflict decisions (keep_target|take_incoming)")])
def run(args):
    from assay.bundle import importer

    if bool(args.file) == bool(args.source):
        raise Invalid("give exactly one of FILE and --from local|previous")
    if bool(args.into_project) == bool(args.map):
        raise Invalid("give exactly one of --into-project KEY and --map SRC=DST (repeatable)")
    svc = backend()
    decisions = Path(args.decisions).expanduser() if args.decisions else None
    if args.source:
        if args.into_project:
            raise Invalid("--from needs --map SRC=DST: --into-project cannot name which source project to take")
        return importer.import_from(svc, args.source, importer.parse_mapping(args.map), args.dry_run, decisions)
    file = Path(args.file).expanduser()
    mapping = importer.into_mapping(svc, file, args.into_project) if args.into_project \
        else importer.parse_mapping(args.map)
    return {"file": str(file), **importer.import_bundle(svc, file, mapping, args.dry_run, decisions)}
