import json
import os
from pathlib import Path

from assay.cli import arg, command
from assay.errors import Invalid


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


@command("ci", "outdated",
         help="Mark the PR's Assay review outdated after new commits: its reviewed line gets the commit count and a "
              "neutral 'Assay verdict' check is created. Reads GITHUB_TOKEN. No database, no AI.",
         args=[arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number")])
def outdated(args):
    from assay import ci

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise Invalid("GITHUB_TOKEN is not set")
    return ci.outdated(token, args.repo, args.pr)


@command("ci", "publish",
         help="Post the PR check artifact from this CI run as the pull request's one Assay comment (edited in place), "
              "and write the posted Markdown into --out. Reads GITHUB_TOKEN. Never fails because of Assay or Claude: "
              "without an artifact from this run it posts a 'could not complete' comment.",
         args=[arg("--out", required=True, help="folder for pr-check.md and pr-check-artifact.md"),
               arg("--failure", help="why the run did not produce a PR check, for the 'could not complete' comment")])
def publish(args):
    from assay import ci
    from assay.cli._common import backend

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise Invalid("GITHUB_TOKEN is not set")
    state = json.loads(ci.state_file().read_text(encoding="utf-8"))
    # A failed prepare may have left no usable database: the 'could not complete' comment needs none.
    svc = None if state.get("mode") == "failed" else backend()
    return ci.publish(svc, state, token, Path(args.out).expanduser(), args.failure)
