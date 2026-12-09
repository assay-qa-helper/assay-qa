from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("flag", "set", help="Record a feature flag's state in an environment (declared, or observed in a run)",
         args=[arg("flag"), arg("state", choices=["on", "off", "partial"]), PROJECT_ARG,
               arg("--env", help="the environment (taken from --observed-run when given)"),
               arg("--note", help="what you know about it"),
               arg("--observed-run", help="the run that showed this state: it is the evidence"),
               arg("--agent-run", help="agent run id (subagents only): the evidence run must be in its session")])
def set_(args):
    return {"flag": backend().set_flag_state(project_key(args), args.flag, args.env, args.state, note=args.note,
                                              observed_run=args.observed_run, agent_run_id=args.agent_run)}


@command("flag", "list", help="The latest state of each flag per environment", args=[arg("flag", nargs="?"), PROJECT_ARG])
def list_(args):
    return {"flags": backend().flag_states(project_key(args), args.flag)}
