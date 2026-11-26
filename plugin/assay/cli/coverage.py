from assay.cli import arg, command
from assay.cli._common import backend


@command("coverage", "area", help="Every inventoried control and option of an area, with the tests that mention it",
         args=[arg("key")])
def area(args):
    return backend().coverage_area(args.key)
