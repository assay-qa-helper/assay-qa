import json

from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("explore", "start", help="Start an exploration (awaits the user's approval)",
         args=[PROJECT_ARG, arg("--env", required=True), arg("--role", action="append", required=True),
               arg("--area", action="append", default=[]), arg("--minutes", type=int), arg("--entries", type=int),
               arg("--goal", help="what the user wants learned, in their words"),
               arg("--story", help="run inside this story's session (without it: a survey with a session of its own)")])
def start(args):
    from assay.cli.env import require

    svc, key = backend(), project_key(args)
    require(key, args.env, "explore", args.area, svc)
    e = svc.start_exploration(key, args.env, args.role, args.area, args.minutes,
                                    args.entries, args.goal, args.story)
    return {"exploration": e.to_dict(), "session": e.session}


@command("explore", "approve", help="Approve an exploration (user decision; gate explore)",
         args=[arg("exploration_id"), arg("--note")])
def approve(args):
    return {"exploration": backend().approve_exploration(args.exploration_id, args.note).to_dict()}


@command("explore", "status", help="Show an exploration and its remaining budget", args=[arg("exploration_id")])
def status(args):
    svc = backend()
    e = svc.get_exploration(args.exploration_id)
    return {"exploration": e.to_dict(), "session": e.session,
            "budget_left": svc.budget_left(args.exploration_id),
            "area_action_policies": svc.effective_action_policies(args.exploration_id),
            "area_exclusions": svc.effective_exclusions(args.exploration_id),
            "slow": svc.slow_thresholds(e.project_key)}


@command("explore", "finish", help="Finish an exploration with its counts (JSON object)",
         args=[arg("exploration_id"), arg("--counts", default="{}"),
               arg("--unchecked", action="append", choices=["console", "network", "timing"],
                   help="a check the driver could not make (repeatable); recorded so that silence is not read as clean")])
def finish(args):
    e = backend().finish_exploration(args.exploration_id, json.loads(args.counts), args.unchecked)
    return {"exploration": e.to_dict(), "session": e.session}
