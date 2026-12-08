from assay import evidence_sweep
from assay.cli import arg, command
from assay.cli._common import backend


@command("evidence", "sweep",
         help="List files in run tmp folders that were never attached as evidence. Files are listed only: nothing "
              "is read for display, copied or deleted; attaching comes later.",
         args=[arg("--project", default=None, help="only runs of this project"), arg("--run", default=None, help="only this run id")])
def sweep(args):
    return evidence_sweep.sweep(backend(), project=args.project, run_id=args.run)
