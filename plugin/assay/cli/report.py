import subprocess
import sys

from assay import report
from assay.cli import arg, command
from assay.cli._common import backend


def _cmd(scope):
    def handler(args):
        svc = backend()
        out = report.build(svc, scope, args.key)
        if args.open:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.run([opener, str(out)], check=False)
        html = out.read_text(encoding="utf-8")
        return {"path": str(out), "tests": html.count('<details class="test"')}
    return handler


for _scope, _help in (("area", "an area: tests, runs, evidence, coverage and open questions"),
                      ("story", "a story's tests, runs and evidence"), ("test", "one test with all its runs"),
                      ("run", "one run with its evidence")):
    command("report", _scope, help=f"Write a local HTML report of {_help}",
            args=[arg("key"), arg("--open", action="store_true", help="open it in the browser")])(_cmd(_scope))
