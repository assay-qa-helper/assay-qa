from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, coerce, project_key, set_dotted
from assay.errors import Invalid


def _project_opt(args):
    return getattr(args, "project", None) or None


@command("session", "init", help="Start (or return) a subject's working session: a story's latest session (reopened when closed), "
              "otherwise the newest open one",
         args=[arg("key"), PROJECT_ARG, arg("--flow", required=True), arg("--mode", required=True),
               arg("--kind", default="story", choices=["story", "pr", "exploration", "bug", "adhoc"]),
               arg("--new", action="store_true", help="start another session even if one is open"),
               arg("--title")])
def init(args):
    s = backend().open_session(project_key(args), args.key, args.flow, args.mode, subject_kind=args.kind,
                               new=args.new, title=args.title)
    return {"session": s.to_dict()}


@command("session", "show", help="Show a session (by key or subject) and its approved gates",
         args=[arg("key"), PROJECT_ARG])
def show(args):
    svc = backend()
    s = svc.get_session(args.key, _project_opt(args))
    return {"session": s.to_dict(), "gates": {k: v.to_dict() for k, v in svc.gate_status(s.key, s.project_key).items()},
            "needs_credentials": svc.missing_credentials(s.key, s.project_key)}


@command("session", "set", help="Update session state: dotted.path=value pairs (value null deletes)",
         args=[arg("key"), PROJECT_ARG, arg("--base-version", type=int, required=True), arg("pairs", nargs="+")])
def set_(args):
    changes: dict = {}
    for pair in args.pairs:
        if "=" not in pair:
            raise Invalid(f"expected dotted.path=value, got '{pair}'")
        path, value = pair.split("=", 1)
        if path == "artifacts" or path.startswith("artifacts."):
            raise Invalid("artifacts are saved with: assay artifact save …")
        v = coerce(value)
        if v is None:
            # explicit delete marker survives set_dotted
            node = changes
            parts = path.split(".")
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = None
        else:
            set_dotted(changes, path, v)
    return {"session": backend().update_session(args.key, args.base_version, changes, _project_opt(args)).to_dict()}


@command("session", "list", help="Sessions updated in the last N days",
         args=[PROJECT_ARG, arg("--days", type=int, default=14),
               arg("--status", choices=["Running", "Waiting", "Ongoing", "Done", "Cancelled"]),
               arg("--kind", choices=["story", "pr", "exploration", "bug", "execution", "adhoc"])])
def list_(args):
    return {"sessions": [s.to_dict() for s in
                         backend().list_sessions(project_key(args), args.days, args.status, args.kind)]}


@command("session", "phase", help="Log that you entered a phase of the session (who is doing what); a new phase ends "
         "your previous one",
         args=[arg("key"), arg("phase"), PROJECT_ARG, arg("--step", help="what you are doing within the phase"),
               arg("--done", action="store_true", help="the phase is finished"),
               arg("--agent-run", help="agent run id (subagents only)")])
def phase(args):
    return {"phase": backend().log_phase(args.key, args.phase, step=args.step, done=args.done,
                                         agent_run_id=args.agent_run, project=_project_opt(args))}


@command("session", "close", help="Close a session (main session only)", args=[arg("key"), PROJECT_ARG])
def close(args):
    return {"session": backend().close_session(args.key, _project_opt(args)).to_dict()}


@command("session", "cancel", help="Cancel a session and abort its running agents (main session only)",
         args=[arg("key"), PROJECT_ARG])
def cancel(args):
    from assay import agent_bindings

    aborted: list[str] = []
    session = backend().close_session(args.key, _project_opt(args), cancel=True, aborted=aborted)
    for run_id in aborted:
        agent_bindings.remove_for_run(run_id)
    return {"session": session.to_dict(), "aborted_runs": aborted}


@command("gate", "approve", help="Record the user's approval of a gate (main session only)",
         args=[arg("key"), arg("gate"), PROJECT_ARG, arg("--note")])
def approve(args):
    return {"gate": backend().approve_gate(args.key, args.gate, args.note, _project_opt(args)).to_dict()}


@command("gate", "status", help="Approved gates for a session", args=[arg("key"), PROJECT_ARG])
def status(args):
    return {"gates": {k: v.to_dict() for k, v in backend().gate_status(args.key, _project_opt(args)).items()}}


@command("gate", "clear", help="Withdraw a gate approval", args=[arg("key"), arg("gate"), PROJECT_ARG])
def clear(args):
    return {"cleared": backend().clear_gate(args.key, args.gate, _project_opt(args))}
