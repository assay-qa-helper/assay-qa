from assay import evidence_sweep
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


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


@command("evidence", "add",
         help="Store a file as evidence that belongs to no run (e.g. an explorer screenshot); link it with "
              "`question open --evidence`.",
         args=[arg("file"), arg("--label", required=True), arg("--kind", default=None), PROJECT_ARG,
               arg("--agent-run", default=None, help="the agent run this evidence comes from (subagents only)"),
               arg("--id-only", action="store_true", help="print only the evidence id (for `E=$(assay evidence add …)`)")])
def add(args):
    from pathlib import Path
    ev = backend().add_loose_evidence(project_key(args), Path(args.file).expanduser(), args.label, args.kind,
                                      agent_run_id=args.agent_run)
    if args.id_only:
        return {"_plain": str(ev.id)}
    return {"evidence": ev.to_dict()}


@command("evidence", "sync",
         help="Copy evidence bytes held only in this machine's cache into the database; lists what is lost.",
         args=[PROJECT_ARG])
def sync(args):
    return backend().sync_evidence(getattr(args, "project", None))
