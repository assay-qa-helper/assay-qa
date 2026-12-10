import os
from pathlib import Path

from assay.cli import arg, command


@command("ci", "prepare",
         help="Make Assay ready for a headless CI run: use the shared database when ASSAY_DATABASE_URL is usable "
              "for the project, else a throwaway local one; set the project, tracker and code checkout from the "
              "CLAUDE_PLUGIN_OPTION_* variables; write the CI state file.",
         args=[arg("--workspace", required=True, help="the checked-out repository folder"),
               arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number"),
               arg("--head-sha", required=True, help="the pull request's head commit")])
def prepare(args):
    from assay import ci

    state = ci.prepare(os.environ, Path(args.workspace).expanduser().resolve(), args.repo, args.pr, args.head_sha)
    return {"state": state}
