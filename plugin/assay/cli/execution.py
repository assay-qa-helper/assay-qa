from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("execution", "start", help="Start an execution from tests, sets and plans (pins approved versions; "
                                    "the user then approves the `execution` gate on its key)",
         args=[arg("keys", nargs="+"), arg("--env", required=True), arg("--title"), PROJECT_ARG])
def start(args):
    out = backend().start_execution(project_key(args), args.keys, args.env, args.title)
    return {"execution": out["execution"].to_dict(), "skipped": out["skipped"]}


@command("execution", "show", help="Show an execution: its items, each with verdict and runs", args=[arg("key")])
def show(args):
    return {"execution": backend().get_execution(args.key).to_dict()}


@command("execution", "list", help="List the project's executions, newest first",
         args=[arg("--plan"), arg("--status", choices=["open", "finished"]), PROJECT_ARG])
def list_(args):
    return {"executions": [e.to_dict() for e in backend().list_executions(project_key(args), args.plan, args.status)]}


@command("execution", "rerun", help="Rerun part of an execution's round as a sub-execution of its top-level "
                                    "execution (failed and blocked by default; it needs its own `execution` gate)",
         args=[arg("key"), arg("--not-run", action="store_true", help="rerun the tests still not run"),
               arg("--tests", nargs="+", help="rerun these tests of the round"), arg("--env"), arg("--title")])
def rerun(args):
    out = backend().rerun_execution(args.key, args.tests, args.not_run, args.env, args.title)
    return {"execution": out["execution"].to_dict(), "skipped": out["skipped"]}


@command("execution", "finish", help="Finish an execution (items not run stay not_run)", args=[arg("key")])
def finish(args):
    return {"execution": backend().finish_execution(args.key).to_dict()}
