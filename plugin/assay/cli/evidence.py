from assay import evidence_sweep
from assay.cli import arg, command
from assay.cli._common import backend


@command("evidence", "sweep",
         help="List files in run tmp folders that were never attached as evidence. Files are listed only: nothing "
              "is read for display, copied or deleted; attaching comes later.",
         args=[arg("--project", default=None, help="only runs of this project"), arg("--run", default=None, help="only this run id")])
def sweep(args):
    return evidence_sweep.sweep(backend(), project=args.project, run_id=args.run)


@command("evidence", "attach",
         help="Attach an unattached file from a finished run's tmp folder (see evidence sweep), or --network to "
              "redact and attach its raw network files. Marked as attached after the run.",
         args=[arg("run_id"), arg("file", nargs="?", default=None),
               arg("--step", type=int, default=None, help="step number; default: from a step-NN file name"),
               arg("--kind", default=None), arg("--label", default=None),
               arg("--network", action="store_true", help="attach the run's net/ folder as redacted network evidence")])
def attach(args):
    from pathlib import Path

    from assay import late_attach
    from assay.errors import Invalid
    if bool(args.file) == bool(args.network):
        raise Invalid("pass exactly one of a file or --network")
    return late_attach.attach(backend(), args.run_id, Path(args.file).expanduser() if args.file else None,
                              args.step, args.kind, args.label, network=args.network)
