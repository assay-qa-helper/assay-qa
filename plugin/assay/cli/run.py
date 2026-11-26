from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, read_text


@command("run", "start", help="Start a run of an approved test version",
         args=[arg("key"), arg("--version", type=int, required=True), arg("--env", required=True),
               arg("--method", default="agent_browser"), arg("--driver")])
def start(args):
    return {"run": backend().start_run(args.key, args.version, args.env, args.method, args.driver).to_dict()}


@command("run", "evidence", help="Attach a file (screenshot, snapshot, log) to a running run",
         args=[arg("run_id"), arg("file"), arg("--label", required=True)])
def evidence(args):
    return {"evidence": backend().add_evidence(args.run_id, args.file, args.label).to_dict()}


@command("run", "finish", help="Finish a run with a verdict (pass|fail|blocked)",
         args=[arg("run_id"), arg("--verdict", required=True), arg("--actual-file", required=True),
               arg("--observation", action="append", default=[])])
def finish(args):
    run = backend().finish_run(args.run_id, read_text(args.actual_file), args.verdict, args.observation)
    return {"run": run.to_dict()}


@command("run", "show", help="Show a run with its pinned test version and evidence", args=[arg("run_id")])
def show(args):
    return {"run": backend().get_run(args.run_id).to_dict()}


@command("run", "list", help="List runs", args=[PROJECT_ARG, arg("--test")])
def list_(args):
    return {"runs": [r.to_dict() for r in backend().list_runs(args.test, args.project)]}
