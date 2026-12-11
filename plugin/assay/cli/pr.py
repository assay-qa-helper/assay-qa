import os
from pathlib import Path

from assay.cli import arg, command
from assay.errors import Invalid


@command("pr", "discussion",
         help="Write the pull request's discussion (comments, reviews, the previous Assay review) to --out as "
              "Markdown, each comment tagged trusted or untrusted by code. Reads GITHUB_TOKEN, else GH_TOKEN.",
         args=[arg("--repo", required=True, help="OWNER/NAME of the repository"),
               arg("--pr", required=True, type=int, help="pull request number"),
               arg("--out", required=True, help="file to write"),
               arg("--on-reply", default="keep", choices=["keep", "accept", "accept-from"],
                   help="whose replies may answer earlier findings: nobody (keep), anyone with write access "
                        "(accept), or only --accept-from"),
               arg("--accept-from", default="", help="comma-separated logins and team:ORG/SLUG entries")])
def discussion(args):
    from assay import pr_discussion
    from assay.connectors.github_pr import GitHubPR

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        raise Invalid("GITHUB_TOKEN is not set (GH_TOKEN is also read)")
    accept_from = [s.strip() for s in args.accept_from.split(",") if s.strip()]
    collected = pr_discussion.collect(GitHubPR(token, args.repo), args.pr, args.on_reply, accept_from)
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(pr_discussion.render(collected), encoding="utf-8")
    return {"comments": len(collected["comments"]), "trusted": sum(c["trusted"] for c in collected["comments"]),
            "previous": collected["previous"] is not None, "warnings": collected["warnings"], "out": str(out)}
