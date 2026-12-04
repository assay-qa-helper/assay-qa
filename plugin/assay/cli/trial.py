from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("trial", "start", help="Start a trial round: the draft tests it tries on one environment, and why "
                                "(the exploration it follows, or a goal); prints its key for `run start --round`",
         args=[arg("--env", required=True), arg("--test", action="append", default=[], required=True),
               arg("--goal"), arg("--exploration"), PROJECT_ARG])
def start(args):
    return {"round": backend().start_trial_round(project_key(args), args.env, args.test, args.goal, args.exploration)}


@command("trial", "finish", help="Finish a trial round once its drafts were tried", args=[arg("key")])
def finish(args):
    return {"round": backend().finish_trial_round(args.key)}


@command("trial", "show", help="Show a trial round: its drafts, environment, goal and runs", args=[arg("key")])
def show(args):
    return {"round": backend().get_trial_round(args.key)}
