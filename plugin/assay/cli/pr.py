from pathlib import Path

from assay.cli import arg, command


_REF_ARGS = [arg("ref", nargs="?", help="a pull request URL or owner/name#n (omit it to give --repo and --number)"),
             arg("--repo", help="the repository on its code host (OWNER/NAME on GitHub)"),
             arg("--number", type=int, help="the pull request number"),
             arg("--host", default="github", help="the code host type (default: github)")]


def _configured_web_host():
    """The web host of the active project's `code_hosts.github.base_url` (`https://api.github.com`, or
    `https://<host>[/api/v3]` for GitHub Enterprise), else None."""
    from assay import config
    from assay.cli._common import backend
    from assay.errors import NotFound
    from assay.vendors.github import configured_web_host

    key = config.load().get("active_project")
    if not key:
        return None
    try:
        settings = backend().get_project(key).settings or {}
    except NotFound:
        return None
    return configured_web_host(settings)


def _azure_host(host_type, url_host):
    """The Azure Repos client for the active project: the organization URL and token alias come from the tracker
    when it is Azure Boards, else from `code_hosts.azure`, else this CI run's host URL; the token is the secret
    stored under that alias (a PAT), else SYSTEM_ACCESSTOKEN (Bearer) or ASSAY_AZURE_TOKEN (Basic). A PR URL must
    be on that organization's host."""
    from urllib.parse import urlparse

    from assay import ci, code_hosts, config
    from assay.cli._common import backend
    from assay.errors import Invalid, NotFound
    from assay.trackers import active

    key = config.load().get("active_project")
    settings = {}
    if key:
        try:
            settings = active.with_local(key, backend().get_project(key).settings)
        except NotFound:
            pass
    conn = ci.with_run_host("azure", code_hosts.host_connection("azure", settings))
    if not conn.get("api"):
        raise Invalid("set the Azure DevOps organization URL: tracker.base_url (Azure Boards tracker) or "
                      "code_hosts.azure.base_url, with its token_alias")
    if url_host is not None and url_host != urlparse(conn["api"]).netloc.lower():
        raise Invalid(f"{url_host} is not the project's Azure DevOps host; set code_hosts.azure.base_url")
    return host_type.make(**conn)


def _azure_discussion_host(host_url):
    """The Azure Repos client for `pr discussion`: --host-url (with the CI run's token) when given, else the
    project's settings or this CI run's host, as for `pr view`."""
    from assay import ci, code_hosts

    host_type = code_hosts.get("azure")
    if not host_url:
        return _azure_host(host_type, None)
    from assay.vendors.azure import org_url

    return host_type.make(**ci.with_run_host("azure", {"api": org_url(host_url.rstrip("/"))}))


def _gitlab_discussion_host(host_url, default_api=None):
    """The GitLab client for `pr discussion` and `pr view|diff`: --host-url (with the CI run's token) when given, else
    the project's settings or this CI run's host, else `default_api` when the caller has one. The token is the secret
    stored under the settings' alias, else ASSAY_GITLAB_TOKEN (CI only); GitLab's client takes no bearer flag."""
    from assay import ci, code_hosts, config
    from assay.cli._common import backend
    from assay.errors import Invalid, NotFound
    from assay.trackers import active
    from assay.vendors.gitlab import instance_url

    host_type = code_hosts.get("gitlab")
    if host_url:
        conn = {"api": instance_url(host_url)}
    else:
        key = config.load().get("active_project")
        settings = {}
        if key:
            try:
                settings = active.with_local(key, backend().get_project(key).settings)
            except NotFound:
                pass
        conn = code_hosts.host_connection("gitlab", settings)
    conn = ci.with_run_host("gitlab", conn)
    conn.pop("bearer", None)
    if not conn.get("api") and default_api:
        conn["api"] = default_api
    conn.setdefault("token", None)
    if not conn.get("api"):
        raise Invalid("set the GitLab URL: tracker.base_url (GitLab tracker) or code_hosts.gitlab.base_url, or give "
                      "--host-url")
    return host_type.make(**conn)


def _gitlab_view_host(url_host):
    """The GitLab client for `pr view|diff`: the project's settings or this CI run's host, gitlab.com when nothing is
    configured. A merge request URL must be on that instance's host: the token never goes to a host named by text."""
    from urllib.parse import urlparse

    from assay.errors import Invalid

    host = _gitlab_discussion_host(None, default_api="https://gitlab.com")
    if url_host is not None and url_host != urlparse(host.api).netloc.lower():
        raise Invalid(f"{url_host} is not the configured GitLab host; set tracker.base_url or "
                      "code_hosts.gitlab.base_url")
    return host


def _host_and_target(args):
    """The code host client and (repo, number) a `pr view|diff` call names. The GitHub token comes from
    GITHUB_TOKEN, GH_TOKEN, else `gh auth token`, and goes only to github.com or the project's configured host."""
    from assay import ci, code_hosts
    from assay.errors import Invalid
    from assay.vendors.github import api_base

    url_host = None
    if args.ref:
        ref = code_hosts.parse_pr_ref(args.ref, default_host=args.host)
        host_name, repo, number = ref.host, ref.repo, ref.number
        parsed = code_hosts.get(host_name).parse_url(args.ref.strip())
        url_host = parsed[0].lower() if parsed else None
    elif args.repo and args.number:
        host_name, repo, number = args.host, args.repo, args.number
    else:
        raise Invalid("give a pull request URL or owner/name#n, or both --repo and --number")
    host_type = code_hosts.get(host_name)
    if host_name == "azure":
        return _azure_host(host_type, url_host), repo, number
    if host_name == "gitlab":
        return _gitlab_view_host(url_host), repo, number
    if host_name != "github":
        raise Invalid(f"{host_type.label} pull requests cannot be read yet")
    configured = _configured_web_host()
    web_host = configured
    if url_host is not None:
        if url_host not in ("github.com", "www.github.com", configured):
            raise Invalid(f"{url_host} is not a configured GitHub host; set code_hosts.github.base_url "
                          "for GitHub Enterprise")
        web_host = url_host
    return host_type.make(token=ci.github_token(), api=api_base(web_host)), repo, number


@command("pr", "view",
         help="Show a pull request as JSON under `gh pr view --json` field names (number, title, body, url, state, "
              "isDraft, baseRefName, headRefName, baseRefOid, headRefOid, files, commits). With a URL the API is "
              "that URL's host; otherwise the project's code_hosts.github.base_url, else github.com. Token: "
              "GITHUB_TOKEN, GH_TOKEN, else `gh auth token`. Azure Repos and GitLab merge requests read the same "
              "way (--host azure|gitlab; GitLab: group/project!n or a merge request URL on the configured GitLab "
              "host, gitlab.com when none is configured).",
         args=_REF_ARGS)
def view(args):
    host, repo, number = _host_and_target(args)
    return host.pull_request(repo, number).to_dict()


@command("pr", "diff",
         help="Print a pull request's (or a GitLab merge request's) unified diff as plain text. Same reference and "
              "token rules as `pr view`.",
         args=_REF_ARGS)
def diff(args):
    host, repo, number = _host_and_target(args)
    return {"_plain": host.diff(repo, number)}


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
                        "body is withheld, the header kept) or all"),
               arg("--host", default="github", choices=["github", "azure", "gitlab"],
                   help="the code host (default: github). Azure Repos: --repo is PROJECT/REPO; the organization "
                        "URL is --host-url, else the project's settings or this CI run's; the token is "
                        "SYSTEM_ACCESSTOKEN or ASSAY_AZURE_TOKEN in CI, else the configured alias. GitLab: --repo "
                        "is the project path (group/project); the instance URL is --host-url, else the project's "
                        "settings or this CI run's; the token is ASSAY_GITLAB_TOKEN in CI, else the configured "
                        "alias"),
               arg("--host-url", help="the Azure DevOps organization or collection URL, or the GitLab instance URL")])
def discussion(args):
    from assay import ci, pr_discussion

    accept_from = [s.strip() for s in args.accept_from.split(",") if s.strip()]
    if getattr(args, "host", "github") == "azure":
        source = pr_discussion.AzureDiscussion(_azure_discussion_host(getattr(args, "host_url", None))
                                               .comment_client(args.repo))
    elif getattr(args, "host", "github") == "gitlab":
        source = pr_discussion.GitLabDiscussion(_gitlab_discussion_host(getattr(args, "host_url", None))
                                                .comment_client(args.repo))
    else:
        from assay.connectors.github_pr import GitHubPR

        source = GitHubPR(ci.github_token(), args.repo)
    collected = pr_discussion.collect(source, args.pr, args.on_reply, accept_from, authors=args.authors)
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(pr_discussion.render(collected), encoding="utf-8")
    return {"comments": len(collected["comments"]), "trusted": sum(c["trusted"] for c in collected["comments"]),
            "previous": collected["previous"] is not None, "warnings": collected["warnings"], "out": str(out)}
