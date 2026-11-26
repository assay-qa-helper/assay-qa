from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("area", "propose", help="Propose a feature area (a named part of the app)",
         args=[arg("name"), PROJECT_ARG, arg("--description", default=""), arg("--parent")])
def propose(args):
    return {"area": backend().propose_area(project_key(args), args.name, args.description, args.parent).to_dict()}


@command("area", "revise", help="New revision of an area (name, description, parent, status)",
         args=[arg("key"), arg("--base-version", type=int, required=True), arg("--name"), arg("--description"),
               arg("--parent"), arg("--status")])
def revise(args):
    a = backend().revise_area(args.key, args.base_version, name=args.name, description=args.description,
                              parent=args.parent, status=args.status)
    return {"area": a.to_dict()}


@command("area", "confirm", help="Confirm a proposed area (user decision)",
         args=[arg("key"), arg("--base-version", type=int, required=True)])
def confirm(args):
    return {"area": backend().confirm_area(args.key, args.base_version).to_dict()}


@command("area", "policy", help="Set an area's action policy: look | submit_safe | all (user decision)",
         args=[arg("key"), arg("--policy", required=True), arg("--base-version", type=int, required=True)])
def policy(args):
    return {"area": backend().set_area_action_policy(args.key, args.base_version, args.policy).to_dict()}


@command("area", "show", help="Show an area", args=[arg("key")])
def show(args):
    return {"area": backend().get_area(args.key).to_dict()}


@command("area", "list", help="List areas", args=[PROJECT_ARG, arg("--status")])
def list_(args):
    return {"areas": [a.to_dict() for a in backend().list_areas(project_key(args), args.status)]}
