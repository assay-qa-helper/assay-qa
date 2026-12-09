from assay.cli import arg, command
from assay.cli._common import backend


@command("review", "area", help="What exploration proposed for an area, grouped for one review", args=[arg("key"), arg("--session", help="a story's session: its approved planned knowledge stands in for current")])
def area(args):
    return backend().review_area(args.key, args.session)


@command("review", "confirm", help="Confirm an area and its proposed knowledge in one decision (user only)",
         args=[arg("key"), arg("--base-version", type=int, required=True),
               arg("--reviewed-at", required=True, help="the reviewed_at value of the `review area` the user saw"),
               arg("--except", dest="except_items", action="append", default=[], metavar="ITEM_ID")])
def confirm(args):
    return backend().confirm_area_review(args.key, args.base_version, args.except_items, args.reviewed_at)
