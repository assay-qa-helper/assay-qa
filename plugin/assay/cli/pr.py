from pathlib import Path

from assay.cli import arg, command


@command("pr", "post",
         help="Post an artifact version as the pull request's one Assay comment (edited in place, with the findings "
              "block and the verdict check), the same path CI uses. Token: GITHUB_TOKEN, GH_TOKEN, else `gh auth token`.",
         args=[arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number"),
               arg("--artifact", required=True, help="the pr_check artifact key"),
               arg("--version", type=int, help="the version to post (default: the newest)")])
def post(args):
    from assay import ci
    from assay.cli._common import backend

    return ci.post_pr(backend(), ci.github_token(), args.repo, args.pr, args.artifact, args.version)


@command("pr", "discussion",
         help="Write the pull request's discussion (comments, reviews, the previous Assay review) to --out as "
              "Markdown, each comment tagged trusted or untrusted by code. Token: GITHUB_TOKEN, GH_TOKEN, else "
              "`gh auth token`.",
         args=[arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number"),
               arg("--out", required=True, help="file to write"),
               arg("--on-reply", default="keep", choices=["keep", "accept", "accept-from"],
                   help="whose replies may answer earlier findings: nobody (keep), anyone with write access "
                        "(accept), or only --accept-from"),
               arg("--accept-from", default="", help="comma-separated logins and team:ORG/SLUG entries"),
               arg("--authors", default="collaborators", choices=["collaborators", "all"],
                   help="whose comment text is shown: collaborators (OWNER, MEMBER, COLLABORATOR; anyone else's "
                        "body is withheld, the header kept) or all")])
def discussion(args):
    from assay import ci, pr_discussion
    from assay.connectors.github_pr import GitHubPR

    token = ci.github_token()
    accept_from = [s.strip() for s in args.accept_from.split(",") if s.strip()]
    collected = pr_discussion.collect(GitHubPR(token, args.repo), args.pr, args.on_reply, accept_from,
                                      authors=args.authors)
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(pr_discussion.render(collected), encoding="utf-8")
    return {"comments": len(collected["comments"]), "trusted": sum(c["trusted"] for c in collected["comments"]),
            "previous": collected["previous"] is not None, "warnings": collected["warnings"], "out": str(out)}
