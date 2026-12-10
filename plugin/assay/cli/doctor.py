from assay.cli import command
from assay.cli._common import backend


@command("doctor", "imports",
         help="Drop the staging schemas (assay_import_*) that bundle imports left behind more than an hour ago, and "
              "list them. Never touches project data or a staging schema an import may still be using.")
def imports(args):
    from assay.bundle.staging import drop_stale
    with backend().db.connect() as conn:
        return {"dropped": drop_stale(conn)}
