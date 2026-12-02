from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("set", "create", help="Create a test set (a named group of tests)",
         args=[arg("--name", required=True), arg("--description", default=""), arg("--area"), PROJECT_ARG])
def create(args):
    return {"set": backend().create_set(project_key(args), args.name, args.description, args.area).to_dict()}


@command("set", "add", help="Add tests to a set (already-members are left alone)",
         args=[arg("set_key"), arg("test_keys", nargs="+")])
def add(args):
    return {"set": backend().add_to_set(args.set_key, args.test_keys).to_dict()}


@command("set", "remove", help="Remove tests from a set", args=[arg("set_key"), arg("test_keys", nargs="+")])
def remove(args):
    return {"set": backend().remove_from_set(args.set_key, args.test_keys).to_dict()}


@command("set", "list", help="List the project's unarchived sets", args=[arg("--area"), PROJECT_ARG])
def list_(args):
    return {"sets": [s.to_dict() for s in backend().list_sets(project_key(args), args.area)]}


@command("set", "show", help="Show a set and its tests", args=[arg("set_key")])
def show(args):
    return {"set": backend().get_set(args.set_key).to_dict()}


@command("set", "archive", help="Archive a set (it leaves the list; history stays)", args=[arg("set_key")])
def archive(args):
    return {"set": backend().archive_set(args.set_key).to_dict()}


@command("set", "suggest", help="Propose one set per area that has tests and no set yet (creates nothing)",
         args=[PROJECT_ARG])
def suggest(args):
    return {"suggestions": backend().suggest_sets(project_key(args))}


@command("set", "rename", help="Rename a set (the description stays unless --description is given)",
         args=[arg("set_key"), arg("--name", required=True), arg("--description")])
def rename(args):
    return {"set": backend().rename_set(args.set_key, args.name, args.description).to_dict()}
