import json
import os
from pathlib import Path

from assay import code_hosts
from assay.cli import arg, command
from assay.errors import Invalid


@command("ci", "prepare",
         help="Make Assay ready for a headless CI run: use the shared database when ASSAY_DATABASE_URL is usable "
              "for the project, else a throwaway local one; set the project, tracker and code checkout from the "
              "CLAUDE_PLUGIN_OPTION_* variables; write the CI state file.",
         args=[arg("--workspace", required=True, help="the checked-out repository folder"),
               arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number"),
               arg("--head-sha", required=True, help="the pull request's head commit"),
               arg("--host", choices=code_hosts.names(), default="github", help="the code host of the repository"),
               arg("--host-url", help="the code host's organization or collection URL (Azure: "
                                      "$(System.CollectionUri)); not used for GitHub")])
def prepare(args):
    from assay import ci

    state = ci.prepare(os.environ, Path(args.workspace).expanduser().resolve(), args.repo, args.pr, args.head_sha,
                       args.host, host_url=args.host_url)
    return {"state": state}


@command("ci", "outdated",
         help="Mark the PR's Assay review outdated after new commits: its reviewed line gets the commit count and the "
              "'Assay verdict' status turns pending. Reads GITHUB_TOKEN. No database, no AI.",
         args=[arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number")])
def outdated(args):
    from assay import ci

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise Invalid("GITHUB_TOKEN is not set")
    return ci.outdated(token, args.repo, args.pr)


@command("ci", "resolve",
         help="Decide what the PR check action does for this GitHub event: mode review, outdated or skip (with the "
              "reason), the PR, its head and the triggering comment. Holds the whole gate: drafts, forks, bots, "
              "Assay's own comments, the trigger (/assay review, assay:, a quote of Assay's comment) and the "
              "commenter's write access. Reads GITHUB_TOKEN for comment events.",
         args=[arg("--event-path", required=True, help="the event JSON ($GITHUB_EVENT_PATH)"),
               arg("--event-name", help="the event name; default $GITHUB_EVENT_NAME"),
               arg("--no-api-key", action="store_true", help="there is no Anthropic API key: a review becomes a skip"),
               arg("--github-output", help="also append the fields as name=value lines to this file "
                                           "($GITHUB_OUTPUT)")])
def resolve(args):
    from assay import ci

    event = json.loads(Path(args.event_path).expanduser().read_text(encoding="utf-8"))
    name = args.event_name or os.environ.get("GITHUB_EVENT_NAME", "")
    result = ci.resolve(event, name, os.environ.get("GITHUB_TOKEN") or None, api_key=not args.no_api_key)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as fh:
            for key, value in result.items():
                fh.write(f"{key}={'' if value is None else value}\n")
    return result


@command("ci", "react",
         help="Put an eyes reaction on the comment that started the PR check. Reads GITHUB_TOKEN.",
         args=[arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--comment-id", required=True, type=int, help="the comment's id"),
               arg("--kind", required=True, choices=["conversation", "inline"],
                   help="a conversation comment or an inline review comment")])
def react(args):
    from assay.connectors.github_pr import GitHubPR

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise Invalid("GITHUB_TOKEN is not set")
    GitHubPR(token, args.repo).react(args.comment_id, "eyes", review_comment=args.kind == "inline")
    return {"reacted": args.comment_id}


@command("ci", "publish",
         help="Post the PR check artifact from this CI run as the pull request's one Assay comment (edited in place), "
              "and write the posted Markdown into --out. Reads the code host's token variable (GitHub: "
              "GITHUB_TOKEN, else GH_TOKEN). Never fails because of Assay or Claude: "
              "without an artifact from this run it posts a 'could not complete' comment.",
         args=[arg("--out", required=True, help="folder for pr-check.md and pr-check-artifact.md"),
               arg("--failure", help="why the run did not produce a PR check, for the 'could not complete' comment"),
               arg("--host-url", help="the code host's organization or collection URL, when the CI state has none "
                                      "(Azure: $(System.CollectionUri))")])
def publish(args):
    from assay import ci, code_hosts
    from assay.cli._common import backend

    state = json.loads(ci.state_file().read_text(encoding="utf-8"))
    host = state.get("host", "github")
    if host != "github" and not state.get("host_url") and ci.host_api(host, args.host_url):
        state["host_url"] = ci.host_api(host, args.host_url)
    if host == "github":
        token, bearer = code_hosts.token_from_env(host, os.environ), False
    else:  # one lookup for the token and its Bearer flag: a blank variable is skipped for both
        token, bearer = ci.host_token(host, os.environ)
    if not token:
        raise Invalid(f"{' or '.join(code_hosts.get(host).token_env)} is not set" if host != "github"
                      else "GITHUB_TOKEN is not set")
    # A failed prepare may have left no usable database: the 'could not complete' comment needs none.
    svc = None if state.get("mode") == "failed" else backend()
    if host == "github":
        return ci.publish(svc, state, token, Path(args.out).expanduser(), args.failure)
    # Bearer only for the pipeline's own token (Azure: SYSTEM_ACCESSTOKEN); a PAT goes with Basic.
    return ci.publish(svc, state, token, Path(args.out).expanduser(), args.failure, bearer=bearer)



@command("ci", "cleanup", help="Stop the throwaway local database this CI run started (for self-hosted runners, where "
                               "the machine outlives the job). Does nothing when none is running.")
def cleanup(args):
    from assay import ci

    return ci.stop_local_database()
