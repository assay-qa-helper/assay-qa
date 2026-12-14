"""`assay ci prepare`: make Assay ready for a headless CI run before Claude starts.

Knowledge mode uses the team's shared database (ASSAY_DATABASE_URL) when it is reachable, at this Assay's schema
version, and already has the project. Anything else falls back to a throwaway mode: the local database under the CI's
ASSAY_HOME, with the project created from the install settings. The result is written to a state file that
`assay ci publish` reads. No password or token is ever returned or written.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote

from assay import config, paths, plugin_config
from assay.errors import Invalid, SchemaMismatch, Unavailable

CONNECT_TIMEOUT_S = "10"
_URL_PASSWORD = re.compile(r"(postgres(?:ql)?://[^:/@\s]*:)[^@\s]*@", re.IGNORECASE)
_KEYWORD_PASSWORD = re.compile(r"(password\s*=\s*)('[^']*'|\S+)", re.IGNORECASE)


def redact(text: str) -> str:
    """Replace the password in any postgres(ql)://user:pass@ (and password=...) with ***."""
    return _KEYWORD_PASSWORD.sub(r"\1***", _URL_PASSWORD.sub(r"\1***@", text))


def state_file() -> Path:
    return paths.home() / "ci" / "state.json"


def _backend():
    from assay.backend import get_backend

    return get_backend(config.load())


def _short(exc: Exception, url: str) -> str:
    message = getattr(exc, "message", None) or str(exc)
    line = message.strip().splitlines()[0] if message.strip() else type(exc).__name__
    line = line.split("; ", 1)[0] if line.startswith("database unreachable") else line
    password = config.split_database_password(url)[1] if url else None
    if password:
        line = line.replace(password, "***")
    return redact(line)[:300]


def _category(detail: str) -> str:
    """A short, host- and user-free category for a connection failure: it goes into a public PR comment."""
    text = detail.lower()
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if "authentication failed" in text or "no password supplied" in text or "password" in text:
        return "authentication failed"
    if "connection refused" in text:
        return "connection refused"
    return "unreachable"


def _unreachable(exc: Exception, url: str) -> str:
    detail = _short(exc, url)
    sys.stderr.write(f"assay ci prepare: database not reachable: {detail}\n")  # the job log only, redacted
    return "database not reachable: " + _category(detail)


def _probe(url: str, key: str) -> str | None:
    """None when the shared database is usable for this project, else the reason it is not."""
    from assay.storage.db import Database

    previous = os.environ.get("PGCONNECT_TIMEOUT")
    os.environ["PGCONNECT_TIMEOUT"] = CONNECT_TIMEOUT_S
    try:
        db = Database.open({"database_url": url}, migrate_remote=False)
        with db.connect() as conn:
            found = conn.execute("select 1 from projects where key = %s", (key,)).fetchone()
    except SchemaMismatch as exc:
        return _short(exc, url)
    except Exception as exc:  # a connection or query failure is "not usable", never a failed CI run
        return _unreachable(exc, url)
    finally:
        if previous is None:
            os.environ.pop("PGCONNECT_TIMEOUT", None)
        else:
            os.environ["PGCONNECT_TIMEOUT"] = previous
    return None if found else f"project {key} not in the database"


def _write_state(state: dict) -> None:
    f = state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(state, indent=2), encoding="utf-8")


def host_api(host: str, host_url: str | None) -> str | None:
    """The API base a non-GitHub host is called at: the organization or collection URL for Azure."""
    if not host_url or not host_url.strip():
        return None
    if host == "azure":
        from assay.vendors.azure import org_url

        return org_url(host_url.strip())
    if host == "gitlab":
        from assay.vendors.gitlab import instance_url

        return instance_url(host_url)
    return host_url.strip().rstrip("/")


def prepare(env: Mapping[str, str], workspace: Path, repo: str, pr: int, head_sha: str,
            host: str = "github", host_url: str | None = None) -> dict:
    """Write a 'failed' state first so `publish` can always report; the full state replaces it on success. A repo on
    a host other than GitHub is kept in its reference form (`My%20Project/Web%20App`, R18)."""
    repo = host_repo(host, repo)
    started = datetime.now(timezone.utc).isoformat()
    failed = {"mode": "failed", "reason": None, "repo": repo, "pr": pr, "head_sha": head_sha, "started_at": started}
    if host != "github":
        failed["host"] = host
        if host_api(host, host_url):
            failed["host_url"] = host_api(host, host_url)
    _write_state(failed)
    paths.tmp_dir().mkdir(parents=True, exist_ok=True)
    try:
        return _prepare(env, workspace, repo, pr, head_sha, started, host, failed.get("host_url"))
    except Exception as exc:
        _write_state({**failed, "reason": redact(getattr(exc, "message", None) or str(exc))[:300]})
        raise


def host_repo(host: str, repo: str) -> str:
    """The repo as the host's pull request references write it: each path part percent-encoded (pr_ref_part,
    idempotent) on a host other than GitHub; a GitHub repo unchanged."""
    if host == "github":
        return repo
    from assay.code_hosts import pr_ref_part

    return "/".join(pr_ref_part(part.strip()) for part in repo.split("/"))


# The pipeline's own token per code host: an OAuth token, sent with Bearer. The host's other token variables hold a
# PAT, sent with Basic. With no tracker token, a tracker of the same vendor uses the host's token.
PIPELINE_TOKENS = {"azure": "SYSTEM_ACCESSTOKEN"}


def host_token(host: str, env: Mapping[str, str]) -> tuple[str | None, bool]:
    """(the host's token from `env`, whether it is the pipeline's own token and so goes with Bearer)."""
    from assay import code_hosts

    for var in code_hosts.get(host).token_env:
        value = (env.get(var) or "").strip()
        if value:
            return value, var == PIPELINE_TOKENS.get(host)
    return None, False


def with_run_host(name: str, conn: dict | None, env: Mapping[str, str] | None = None) -> dict:
    """A non-GitHub host's `make()` arguments with this CI run's fallbacks: the state's `host_url` when the settings
    give no URL (the run's host is `name`), and the host token from the environment (SYSTEM_ACCESSTOKEN with Bearer,
    ASSAY_AZURE_TOKEN with Basic) when no alias secret was found. What the settings give is kept. Only inside CI
    (ASSAY_CI=1, set by the runner): on a laptop a leftover state file is never used."""
    env = os.environ if env is None else env
    conn = dict(conn or {})
    if env.get("ASSAY_CI") != "1":
        return conn
    if not conn.get("api"):
        try:
            state = json.loads(state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if isinstance(state, dict) and state.get("host") == name and state.get("host_url"):
            conn["api"] = state["host_url"]
    if conn.get("api") and not conn.get("token"):
        token, bearer = host_token(name, env)
        if token:
            conn.update(token=token, bearer=bearer)
    return conn


def _prepare(env: Mapping[str, str], workspace: Path, repo: str, pr: int, head_sha: str, started: str,
             host: str = "github", host_url: str | None = None) -> dict:
    from assay import trackers

    opts = plugin_config.read_options(env)
    pipeline_token, bearer = None, False  # the host token the tracker uses, and whether it goes with Bearer
    same_vendor = host != "github" and (opts.get("tracker") or "").lower() == host
    if same_vendor:
        if host_url and not opts.get("tracker_url"):
            opts["tracker_url"] = host_url
        if host == "gitlab" and not opts.get("tracker_repo"):
            opts["tracker_repo"] = unquote(repo)  # the merge request's project is where the issues live
        if not opts.get("tracker_token"):
            pipeline_token, bearer = host_token(host, env)
    try:
        has_default_url = trackers.get((opts.get("tracker") or "youtrack").lower()).default_base_url is not None
    except Invalid:  # an unknown tracker type is reported later, where it is used
        has_default_url = False
    required = [("project_key", "project")]
    if not has_default_url:
        required.append(("tracker_url", "tracker-url"))
    for option, action_input in required:
        if not opts.get(option):
            raise Invalid(f"{action_input} is not set (action input `{action_input}`, variable "
                          f"{plugin_config.PREFIX}{option.upper()}); the Assay PR check needs it")
    key = opts["project_key"].upper()
    workspace = Path(workspace)
    url = (env.get("ASSAY_DATABASE_URL") or "").strip()

    reason = _probe(url, key) if url else "no ASSAY_DATABASE_URL"
    opts.pop("database_url", None)
    notes = []
    from assay.trackers import active

    active.forget_local(key, "bearer")  # a reused ASSAY_HOME must not send this run's token with an old flag
    if reason is None:
        # The shared project is never written: only this machine's token, driver, active project and checkout.
        config.set_value("database_url", url)
        if opts.get("browser_driver"):
            config.set_value("browser_driver", opts["browser_driver"].lower())
        tracker = ((_backend().get_project(key).settings or {}).get("tracker")) or {}
        if opts.get("tracker_token"):
            from assay import secrets

            if tracker.get("token_alias"):
                secrets.provider().set(tracker["token_alias"], opts["tracker_token"])
            else:
                notes.append("shared project has no tracker token alias")
        elif host != "github" and tracker.get("type") == host:  # the shared tracker is the host's vendor
            from assay import secrets

            shared_token, shared_bearer = host_token(host, env)
            if shared_token:
                secrets.provider().set(tracker.get("token_alias") or host, shared_token)
                if shared_bearer:
                    # The shared project is never written: the Bearer flag holds on this machine only.
                    active.remember_local(key, bearer=True)
        config.set_value("active_project", key)
        try:
            from assay.trackers import active

            active.remember_settings(key, _backend().get_project(key).settings)  # the hooks read the tracker here
        except Exception:  # noqa: BLE001  (the hooks then read it from the database)
            pass
        cfg = config.load()
        cfg.setdefault("repo_paths", {})[repo] = str(workspace)
        config.save(cfg)
    else:
        config.set_value("database_url", None)  # a reused ASSAY_HOME must not keep a stale shared url
        plugin_config.apply({**opts, "tracker_token": pipeline_token} if pipeline_token else opts, _backend,
                            replace=False)
        config.set_value("active_project", key)
        svc = _backend()
        project = svc.get_project(key)
        settings = dict(project.settings or {})
        if same_vendor and isinstance(settings.get("tracker"), dict):
            tracker = {k: v for k, v in settings["tracker"].items() if k != "bearer"}
            settings["tracker"] = {**tracker, "bearer": True} if pipeline_token and bearer else tracker
        code = dict(settings.get("code") or {})
        repos = dict(code.get("repos") or {})
        entry = {"path": str(workspace), "remote": repo}
        if host != "github":
            entry["host"] = host
        repos[unquote(repo.split("/")[-1]) if host != "github" else repo.split("/")[-1]] = entry
        settings["code"] = {**code, "repos": repos}
        svc.update_project_settings(key, project.settings_version, settings)

    state = {"mode": "knowledge" if reason is None else "throwaway", "reason": reason, "project": key, "repo": repo,
             "pr": pr, "head_sha": head_sha, "started_at": started}
    if host != "github":
        state["host"] = host
        if host_url:
            state["host_url"] = host_url
    if host == "gitlab":
        if (env.get("ASSAY_VERDICT_STATUS") or "").strip().lower() == "on":
            state["verdict_status"] = "on"  # the verdict commit status is opt-in on GitLab
        pipeline = (env.get("CI_PIPELINE_ID") or "").strip()
        if pipeline.isdigit():
            state["pipeline_id"] = int(pipeline)
    if notes:
        state["notes"] = notes
    _write_state(state)
    return state


COMMENT_MARKER = "<!-- assay:pr-check -->"
QUESTIONS_MARKER = "<!-- assay:pr-questions -->"
QUESTIONS_HEADING = "### Assay — open questions"
QUESTIONS_DONE_HEADING = "### Assay — questions"
QUESTIONS_CLOSING = "Reply here and include assay: to re-check."
QUESTIONS_ALL_ANSWERED = "✅ All questions answered."
QUESTIONS_ANSWERED = f"{QUESTIONS_HEADING}\n{QUESTIONS_ALL_ANSWERED}"
# "**Question 1** text" (current), "**Question #1** text" (0.8.1-0.8.2) or "**Q1** text" (0.8.0).
QUESTION_LINE_RE = re.compile(r"^\*\*(?:Question #?(?P<num>\d+)|(?P<id>Q\d+))\*\* (?P<text>.+)$", re.M)
# "✅ ~~**Question 1** text~~ → [answered](url) by @login" — url and login optional; "#1" read too (0.8.2).
ANSWERED_LINE_RE = re.compile(r"^✅ ~~\*\*Question #?(?P<num>\d+)\*\* (?P<text>.+?)~~ → "
                              r"(?:\[answered\]\((?P<url>[^)\s]+)\)|answered)(?: by @(?P<by>[A-Za-z0-9-]+))?\s*$", re.M)


def _defuse(text: str) -> str:
    """AI-written text with our two markers made inert, so neither comment can be mistaken for the other."""
    for marker in (COMMENT_MARKER, QUESTIONS_MARKER):
        text = text.replace(marker, marker.replace("<!--", "&lt;!--"))
    return text


def _is_answered(q: dict) -> bool:
    return str(q.get("status") or "open").strip().lower() == "answered"


def _question_text(q: dict) -> str:
    return _defuse(" ".join(str(q.get("text") or "").replace("~~", "").split()))


def _answered_line(q: dict, num: str) -> str:
    url = str(q.get("answer_url") or "").strip()
    by = re.sub(r"[^A-Za-z0-9-]", "", str(q.get("answered_by") or "").lstrip("@"))
    link = f"[answered]({url})" if re.fullmatch(r"https://\S+", url) else "answered"
    return f"✅ ~~**Question {num}** {_question_text(q)}~~ → {link}" + (f" by @{by}" if by else "")


def render_questions(questions: list[dict]) -> str:
    """The questions comment: the open questions, then the answered ones ticked off with a link to the answer;
    "All questions answered" once none is open. The closing line only while something is open."""
    open_qs = [q for q in questions if not _is_answered(q)]
    answered = [q for q in questions if _is_answered(q)]
    lines = [QUESTIONS_HEADING if open_qs else QUESTIONS_DONE_HEADING, ""]
    if not open_qs:
        lines += [QUESTIONS_ALL_ANSWERED, ""]
    for q in open_qs:
        num = re.sub(r"\D", "", str(q.get("id") or ""))
        lines.append(f"**Question {num}** {_question_text(q)}" if num else f"**Question** {_question_text(q)}")
        lines.append("")
    if answered:
        lines += ["Answered:", ""]
        for q in answered:
            lines.append(_answered_line(q, re.sub(r"\D", "", str(q.get("id") or "")) or "?"))
        lines.append("")
    if open_qs:
        lines += [QUESTIONS_CLOSING, ""]
    return "\n".join(lines + [QUESTIONS_MARKER])


def parse_questions(comment_body: str) -> list[dict]:
    """[{"id", "text"}] — the OPEN questions in our questions comment (empty when all were answered)."""
    return [{"id": m["id"] or f"Q{m['num']}", "text": m["text"].strip()}
            for m in QUESTION_LINE_RE.finditer(comment_body or "")]


def parse_answered_questions(comment_body: str) -> list[dict]:
    """[{"id", "text", "status": "answered", "answered_by", "answer_url"}] — the ticked-off questions."""
    return [{"id": f"Q{m['num']}", "text": m["text"].strip(), "status": "answered",
             "answered_by": m["by"], "answer_url": m["url"]}
            for m in ANSWERED_LINE_RE.finditer(comment_body or "")]


def _post_questions(client, pr: int, version) -> dict | None:
    """Upsert the separate open-questions comment: the open questions, else "all answered" when an earlier one
    exists, else nothing. None when there was no review to take questions from."""
    if not version:
        return None
    questions = [q for q in _as_list((version.data or {}).get("questions")) if isinstance(q, dict) and q.get("text")]
    open_count = sum(1 for q in questions if not _is_answered(q))
    if open_count:
        return {"state": "open", "count": open_count, "answered": len(questions) - open_count,
                "url": client.upsert(pr, render_questions(questions), QUESTIONS_MARKER)}
    found = client.find(pr, QUESTIONS_MARKER)
    if not found:  # nothing was ever asked on this pull request
        return {"state": "none", "count": 0, "answered": 0, "url": None}
    body = render_questions(questions) if questions else f"{QUESTIONS_ANSWERED}\n\n{QUESTIONS_MARKER}"
    return {"state": "answered", "count": 0, "answered": len(questions), "url": client.edit(found["id"], body)}


def _as_list(value) -> list:
    """`value` when it is a list, else [] (AI-written data may hold anything)."""
    return value if isinstance(value, list) else []


DISCLAIMER = ("> ⚠️ **Not knowledge-aware.** This check ran without Assay's database ({reason}), so it did not use "
              "approved analyses, product knowledge, Assay tests or recorded bugs. It judged the change against the "
              "diff, the code and the tracker item only.")


FINDINGS_RE = re.compile(r"<!-- assay:findings (?P<b64>[A-Za-z0-9+/=]+) -->")
FINDINGS_VERSION = 1


def encode_findings(sha: str, findings: list[dict]) -> str:
    """The hidden comment line carrying the review's finding IDs, kinds, summaries and statuses (when set), never
    resolutions. The next review shows the status as context only; it re-judges every status itself."""
    kept = [{**{k: f.get(k) for k in ("id", "kind", "summary")},
             **({"status": f["status"]} if f.get("status") else {})} for f in _as_list(findings) if isinstance(f, dict)]
    payload = json.dumps({"v": FINDINGS_VERSION, "sha": sha, "findings": kept}, ensure_ascii=False)
    return f"<!-- assay:findings {base64.b64encode(payload.encode('utf-8')).decode('ascii')} -->"


def decode_findings(comment_body: str) -> dict | None:
    """{"v", "sha", "findings"} from the comment's findings block; None when absent or unreadable."""
    found = _findings_block(comment_body)
    return found[1] if found else None


def _findings_block(comment_body: str):
    """(the block's match, its decoded data) for the last findings block above the marker; None when absent or
    unreadable."""
    body = comment_body or ""
    end = body.rfind(COMMENT_MARKER)
    matches = list(FINDINGS_RE.finditer(body if end < 0 else body[:end]))
    if not matches:
        return None
    match = matches[-1]
    try:
        data = json.loads(base64.b64decode(match["b64"], validate=True).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("v") != FINDINGS_VERSION or not isinstance(data.get("findings"), list):
        return None
    return match, data


CLOSED_STATUSES = {"fixed", "resolved by discussion", "moved out of scope by discussion", "answered"}
MET_VERDICTS = {"implemented", "pre-existing"}


def _norm(value) -> str:
    return " ".join(str(value or "").split()).casefold()


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def tally_line(findings) -> str | None:
    """The review's tally, computed from its findings so every run counts the same way. A criterion is met when it is
    implemented or pre-existing (a missing test is a test finding, not an unmet criterion); an open criterion that is
    `partial`, `differs` or `not found` is a defect ("criteria not met"), one that is `unclear` or `not code-visible`
    is "not verified". Other defects, test gaps, risks, flag gaps and root-cause concerns count while open. None when
    the findings hold nothing to count (the review's own line is kept)."""
    open_by_kind: dict[str, int] = {}
    total = met = not_met = unverified = 0
    for f in _as_list(findings):
        if not isinstance(f, dict):
            continue
        kind, status, verdict = _norm(f.get("kind")), _norm(f.get("status")), _norm(f.get("verdict"))
        if kind == "criterion":
            if status == "moved out of scope by discussion":
                continue
            total += 1
            if verdict in MET_VERDICTS or status in ("fixed", "resolved by discussion"):
                met += 1
            elif verdict.startswith("unclear") or verdict == "not code-visible":
                unverified += 1
            else:
                not_met += 1
        elif status not in CLOSED_STATUSES:
            open_by_kind[kind] = open_by_kind.get(kind, 0) + 1
    other = open_by_kind.get("defect", 0)
    parts = []
    if total:
        parts.append(f"all {total} criteria met" if met == total else f"{met} of {total} criteria met")
    if not_met or other:
        defects = _plural(not_met + other, "defect", "defects")
        if not_met and other:
            defects += f" ({not_met} {'criterion' if not_met == 1 else 'criteria'} not met, {other} other)"
        elif not_met:
            defects += f" ({'criterion' if not_met == 1 else 'criteria'} not met)"
        parts.append(defects)
    if unverified:
        parts.append(f"{_plural(unverified, 'criterion', 'criteria')} not verified")
    for kind, one, many in (("test", "test missing", "tests missing"), ("regression", "regression risk", "regression risks"),
                            ("flag", "flag gap", "flag gaps"), ("root-cause", "root-cause concern", "root-cause concerns"),
                            ("security", "security risk", "security risks"),
                            ("performance", "performance risk", "performance risks")):
        if open_by_kind.get(kind):
            parts.append(_plural(open_by_kind[kind], one, many))
    if not parts:
        return None
    if parts == [f"all {total} criteria met"]:
        parts.append("no findings")
    return " · ".join(parts)


def apply_tally(body: str, findings) -> str:
    """`body` with the line under its `## ` headline replaced by the computed tally (inserted when the review wrote
    none); `body` unchanged when there is no headline or nothing to count."""
    line = tally_line(findings)
    lines = (body or "").split("\n")
    head = next((i for i, text in enumerate(lines) if text.startswith("## ")), None)
    if line is None or head is None:
        return body
    nxt = next((i for i in range(head + 1, len(lines)) if lines[i].strip()), None)
    if nxt is not None and not lines[nxt].lstrip().startswith(("#", "<", ">", "-", "**", "{")) \
            and "open question(s)" not in lines[nxt]:
        lines[nxt] = line
    else:
        lines[head + 1:head + 1] = ["", line]
    return "\n".join(lines)


def _check_title(title: str | None, host: str) -> str:
    """A pr_check title as find_pr_check compares it: casefolded; on a host other than GitHub, a `PR check <ref>`
    title has its reference rewritten in the encoded form."""
    text = (title or "").strip()
    prefix = "PR check "
    if host != "github" and text.casefold().startswith(prefix.casefold()):
        from assay.code_hosts import format_pr_ref, parse_pr_ref

        try:
            ref = parse_pr_ref(text[len(prefix):], default_host=host)
        except Exception:  # noqa: BLE001  (not a reference: compared as written)
            return text.casefold()
        if ref.host == host:
            text = f"{prefix}{format_pr_ref(host, ref.repo, ref.number)}"
    return text.casefold()


def find_pr_check(svc, state: dict):
    """The newest pr_check artifact version for this PR that this run saved, else None. The title is matched without
    regard to case; in throwaway mode, where the database holds only this run, any pr_check saved since the run
    started is taken when none has the expected title. On a host other than GitHub the reference in a title is
    compared in its encoded form, so `My Project/Web App!12` and `My%20Project/Web%20App!12` are the same PR."""
    from assay.code_hosts import format_pr_ref

    host = state.get("host", "github")
    title = f"PR check {format_pr_ref(host, host_repo(host, state['repo']), state['pr'])}".casefold()
    started = datetime.fromisoformat(state["started_at"])
    recent = [a.latest for a in svc.list_artifacts(state["project"], kind="pr_check")
              if a.latest.created_at >= started]
    found = [v for v in recent if _check_title(v.title, host) == title]
    if not found and state.get("mode") == "throwaway":
        found = recent
    return max(found, key=lambda v: v.created_at, default=None)


def render_comment(body: str | None, state: dict, failure: str | None = None) -> str:
    parts = []
    if state.get("mode") == "throwaway":
        parts.append(DISCLAIMER.format(reason=state.get("reason") or "unavailable"))
    parts.append(_defuse(body) if body is not None
                 else f"**Assay PR check could not complete:** {failure or 'no result was produced'}")
    return "\n\n".join(parts) + f"\n\n{COMMENT_MARKER}\n<sub>Assay reviewed {state['head_sha'][:7]}</sub>"


def publish(svc, state: dict, token: str, out_dir: Path, failure: str | None = None, transport=None,
            bearer: bool = False) -> dict:
    """Post (or edit) the PR's one Assay comment and write what was posted into `out_dir`. `bearer`: the token is the
    pipeline's own (Azure: SYSTEM_ACCESSTOKEN), sent with Bearer; else a PAT, sent with Basic."""
    from assay import code_hosts

    if state.get("mode") == "failed":
        failure = state.get("reason") or failure
        version = None
    else:
        version = find_pr_check(svc, state)
    name = state.get("host", "github")
    host = code_hosts.get(name)
    if name == "github":
        client = host.make(token=token, transport=transport).comment_client(state["repo"])
        return post_review(client, svc, version, state, out_dir, failure)
    extra = {"bearer": bearer} if name == "azure" else {}
    made = host.make(token=token, api=state.get("host_url"), transport=transport, **extra)
    client = made.comment_client(state["repo"])
    if name == "gitlab":
        client.pipeline_id = state.get("pipeline_id")
    try:
        return post_review(client, svc, version, state, out_dir, failure)
    except Unavailable as exc:
        message = getattr(exc, "message", None) or str(exc)
        if name == "azure" and _REFUSED.match(message):
            raise Unavailable(AZURE_POST_REFUSED.replace("<Project>", unquote(state["repo"].split("/")[0]))) from None
        if name == "gitlab" and _GITLAB_REFUSED.match(message):
            raise Unavailable(GITLAB_POST_REFUSED) from None
        raise


_REFUSED = re.compile(r"Azure DevOps refused the request \((401|403)\)")
_GITLAB_REFUSED = re.compile(r"GitLab refused the request \((401|403)\)")
GITLAB_POST_REFUSED = ("could not post: ASSAY_GITLAB_TOKEN needs the api scope and at least the Reporter role on the "
                       "project")
GITLAB_STATUS_OFF = 'off: set the CI variable ASSAY_VERDICT_STATUS to "on" to post it'
GITLAB_STATUS_REFUSED = "skipped: ASSAY_GITLAB_TOKEN needs at least the Developer role to set a commit status"
AZURE_POST_REFUSED = ("could not post: the pipeline identity needs \"Contribute to pull requests\" on the repository "
                      "(Project Settings › Repositories › Security › <Project> Build Service)")


PREVIOUS_REVIEW_OPEN = "<details><summary>Previous review</summary>"
CHECK_SKIPPED_CI = "skipped: the workflow token lacks the statuses: write permission"
CHECK_SKIPPED_LAPTOP = "skipped: this token may not set commit statuses on the repository"


def _keep_previous(text: str, old_body: str) -> str:
    """The could-not-complete comment `text` over our previous review `old_body`: the failure line, the previous
    review text collapsed below it, then the previous findings block and reviewed line, unchanged. `text` alone when
    the previous comment has no readable findings block."""
    found = _findings_block(old_body)
    if not found:
        return text
    match, data = found
    prior = old_body[:match.start()].rstrip()
    if PREVIOUS_REVIEW_OPEN in prior:  # the previous run failed too: keep the review it was keeping, not nested
        prior = prior.split(PREVIOUS_REVIEW_OPEN, 1)[1].rsplit("</details>", 1)[0].strip()
    footer = old_body[old_body.rfind(COMMENT_MARKER):]
    lines = list(REVIEWED_LINE_RE.finditer(footer))
    reviewed = lines[-1].group(0) if lines else f"<sub>Assay reviewed {str(data.get('sha'))[:7]}</sub>"
    head = text[:text.rfind(f"\n\n{COMMENT_MARKER}\n")]
    return (f"{head}\n\n{PREVIOUS_REVIEW_OPEN}\n\n{prior}\n\n</details>\n{match.group(0)}\n{COMMENT_MARKER}\n"
            f"{reviewed}")


def post_review(client, svc, version, state: dict, out_dir: Path, failure: str | None = None,
                check_skipped: str = CHECK_SKIPPED_CI) -> dict:
    """Render the comment (with the findings block), upsert it by the marker, create the verdict check and, in
    knowledge mode, record the post. Shared by `ci publish` and `pr post`. `check_skipped`: the result when the
    token may not create the verdict check."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    body = apply_tally(version.body_md, (version.data or {}).get("findings")) if version else None
    text = render_comment(body, state, failure)
    previous = None
    if version:
        block = encode_findings(state["head_sha"], (version.data or {}).get("findings"))
        at = text.rfind(f"\n{COMMENT_MARKER}\n")
        text = f"{text[:at]}\n{block}{text[at:]}"
    else:  # a failed run keeps the previous review's findings block, so the next review and `ci outdated` still work
        previous = client.find(state["pr"], COMMENT_MARKER)
        if previous:
            text = _keep_previous(text, previous.get("body") or "")
    (out_dir / "pr-check.md").write_bytes(text.encode("utf-8"))
    bare = out_dir / "pr-check-artifact.md"
    if version:
        bare.write_bytes(version.body_md.encode("utf-8"))  # must hash-match the saved version for record_post
    url = client.edit(previous["id"], text) if previous else client.upsert(state["pr"], text, COMMENT_MARKER)
    if version and state.get("mode") == "knowledge":
        from assay.code_hosts import format_pr_ref

        ref = format_pr_ref(state.get("host", "github"), state["repo"], state["pr"])
        svc.record_post(version.artifact_key, version.version, bare, ref, url)
    verdict_check = _verdict_check(client, state, version, url, check_skipped)
    return {"url": url, "mode": state.get("mode"), "completed": version is not None,
            "artifact": version.artifact_key if version else None, "version": version.version if version else None,
            "verdict_check": verdict_check, "questions": _post_questions(client, state["pr"], version)}


def github_token(env=None) -> str:
    """GITHUB_TOKEN, else GH_TOKEN, else the output of `gh auth token`. Never printed."""
    import subprocess

    env = os.environ if env is None else env
    token = env.get("GITHUB_TOKEN") or env.get("GH_TOKEN")
    if token:
        return token
    try:
        done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        done = None
    token = (done.stdout or "").strip() if done and done.returncode == 0 else ""
    if not token:
        raise Invalid("no GitHub token: set GITHUB_TOKEN or GH_TOKEN, or run `gh auth login`")
    return token


def post_pr(svc, token: str, repo: str, pr: int, artifact: str, version: int | None = None, transport=None) -> dict:
    """Post an artifact version as the PR's one Assay comment from a laptop: the same path as CI knowledge mode."""
    from assay.connectors.github_comments import GitHubComments
    from assay.connectors.github_pr import GitHubPR

    _, found = svc.get_artifact(artifact, version)
    if found.kind != "pr_check":
        raise Invalid(f"{artifact} is a {found.kind} artifact, not a pr_check")
    data = found.data if isinstance(found.data, dict) else {}
    if not (isinstance(data.get("verdict"), str) and data["verdict"].strip()):
        raise Invalid("this version has no verdict data; save it with --data from the review")
    client = GitHubComments(token, repo, transport=transport)
    _one_posting_identity(client, pr)
    reviewed = data.get("head_sha")
    if isinstance(reviewed, str) and SHA_RE.fullmatch(reviewed):
        head = reviewed  # the commit the review analysed, not whatever the head is now
    else:
        head = GitHubPR(token, repo, transport=transport).pull(pr)["head_sha"]
    state = {"mode": "knowledge", "reason": None, "project": None, "repo": repo, "pr": pr, "head_sha": head}
    skipped = CHECK_SKIPPED_CI if os.environ.get("ASSAY_CI") == "1" else CHECK_SKIPPED_LAPTOP
    return post_review(client, svc, found, state, paths.tmp_dir() / "pr-post", check_skipped=skipped)


SHA_RE = re.compile(r"[0-9a-fA-F]{7,40}")


def _one_posting_identity(client, pr: int) -> None:
    """Refuse when the PR's Assay review comment was posted by another identity than this token's (for example the
    workflow's github-actions[bot]): two identities would keep two review comments on one pull request."""
    login = client.login()
    if not login:
        return
    for c in client.comments(pr):
        author = (c.get("user") or {}).get("login")
        if author and author != login and f"{COMMENT_MARKER}\n<sub>Assay reviewed" in (c.get("body") or ""):
            raise Invalid(f"This pull request's Assay review is posted by {author}; comment /assay review to "
                          "re-review it there.")


REVIEWED_LINE_RE = re.compile(r"<sub>Assay reviewed (?P<sha>[0-9a-fA-F]+).*?</sub>")
OUTDATED_TITLE = "Outdated — comment /assay review"


def outdated(token: str, repo: str, pr: int, transport=None) -> dict:
    """Mark our review comment outdated (no database, no AI): rewrite its reviewed line with the number of commits
    since, and create a neutral verdict check on the new head."""
    from assay.connectors.github_comments import GitHubComments
    from assay.connectors.github_pr import GitHubPR

    client = GitHubComments(token, repo, transport=transport)
    found = client.find(pr, COMMENT_MARKER)
    if not found:
        return {"ok": True, "skipped": "no review yet"}
    body = found.get("body") or ""
    lines = list(REVIEWED_LINE_RE.finditer(body))
    block = decode_findings(body)
    reviewed = (block or {}).get("sha")
    if not reviewed:
        return {"ok": True, "skipped": "no completed review"}
    github = GitHubPR(token, repo, transport=transport)
    head = github.pull(pr)["head_sha"]
    if head.startswith(reviewed) or reviewed.startswith(head):
        return {"ok": True, "skipped": "the review is current"}
    count = len(github.commits_since(reviewed, head))
    since = ("new commits since (history rewritten)" if count == 0
             else f"{count} new {'commit' if count == 1 else 'commits'} since")
    new_line = (f"<sub>Assay reviewed {reviewed[:7]} · {since} — "
                "comment <code>/assay review</code> for a fresh review</sub>")
    if lines:
        last = lines[-1]
        body = body[:last.start()] + new_line + body[last.end():]
    else:
        body = f"{body.rstrip()}\n{new_line}"
    url = client.edit(found["id"], body)
    made = client.commit_status(head, "pending", VERDICT_CHECK, OUTDATED_TITLE, url)
    return {"ok": True, "url": url, "commits_since": count, "head_sha": head, "reviewed_sha": reviewed,
            "verdict_check": "pending" if made else CHECK_SKIPPED_CI}


VERDICT_CHECK = "Assay verdict"
# verdict prefix -> (commit status state, status description). A commit status has no neutral state, so "Ready with
# concerns" is green with a description that says so; "Needs QA or changes" is red.
VERDICT_STATUSES = (("ready — no qa needed", "success", "Ready — no QA needed"),
                    ("ready - no qa needed", "success", "Ready — no QA needed"),
                    ("ready with concerns", "success", "Ready with concerns — see the review comment"),
                    ("needs qa or changes", "failure", "Needs QA or changes"))


def verdict_status(verdict: str | None) -> tuple[str, str] | None:
    """(state, description) of the "Assay verdict" commit status for a PR-check verdict; None for anything else."""
    text = " ".join((verdict or "").split()).casefold()
    return next(((state, desc) for prefix, state, desc in VERDICT_STATUSES if text.startswith(prefix)), None)


def verdict_conclusion(verdict: str | None) -> str | None:
    """The commit status state for a PR-check verdict (success / failure); None for anything else."""
    found = verdict_status(verdict)
    return found[0] if found else None


def _summary(body: str, url: str) -> str:
    """The review's first prose paragraph, then a link to the comment."""
    first = next((p.strip() for p in body.split("\n\n") if p.strip() and p.lstrip()[0] not in "#>|<"), "")
    return f"{first}\n\n[Full Assay review]({url})".strip()


def _verdict_check(client, state: dict, version, url: str, skipped: str = CHECK_SKIPPED_CI) -> str | None:
    """Set the non-blocking "Assay verdict" commit status; its state, a "skipped: …" reason, or None when there is no
    recognisable verdict (no review, or the review could not complete)."""
    verdict = ((version.data or {}).get("verdict") if version else None) or None
    found = verdict_status(verdict)
    if not found:
        return None
    status, description = found
    gitlab = state.get("host") == "gitlab"
    if gitlab and state.get("verdict_status") != "on":
        return GITLAB_STATUS_OFF
    if not client.commit_status(state["head_sha"], status, VERDICT_CHECK, description, url):
        return GITLAB_STATUS_REFUSED if gitlab else skipped
    return status


# `assay ci resolve`: what the action does for one GitHub event. Every reason is a fixed string: none carries text
# from the event, so the action can print it as a workflow notice.
REVIEW_ACTIONS = ("opened", "reopened", "ready_for_review")
COMMENT_EVENTS = {  # event name -> (payload key, comment kind, actions that count)
    "issue_comment": ("comment", "conversation", ("created",)),
    "pull_request_review_comment": ("comment", "inline", ("created",)),
    "pull_request_review": ("review", "review", ("submitted",)),
}
WRITE_PERMISSIONS = ("write", "maintain", "admin")
TRIGGER_COMMAND_RE = re.compile(r"^/assay review\b")
TRIGGER_KEYWORD = "assay:"
MIN_QUOTE = 12


def _plain(text: str) -> str:
    """Text without Markdown emphasis or code ticks, whitespace collapsed: how a quote reply compares to a comment."""
    return " ".join(re.sub(r"[*_`]", "", text).split())


def _quotes(body: str) -> list[str]:
    """The quoted lines of a comment (any depth), de-quoted; only those long enough to identify their source."""
    out = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith(">"):
            text = _plain(line.lstrip("> \t"))
            if len(text) >= MIN_QUOTE:
                out.append(text)
    return out


def _trigger(body: str, ours) -> bool:
    """`/assay review` at the start, `assay:` anywhere (any case), or a quote of one of our comments. `ours()` returns
    the bodies of our review and questions comments; it is called only when the comment quotes something."""
    if TRIGGER_COMMAND_RE.match(body.lstrip()) or TRIGGER_KEYWORD in body.casefold():
        return True
    quotes = _quotes(body)
    if not quotes:
        return False
    texts = [_plain(b) for b in ours() if b]
    return any(q in t for q in quotes for t in texts)


def resolve(event: dict, event_name: str, token: str | None = None, api_key: bool = True, transport=None) -> dict:
    """{"pr", "head_sha", "head_repo", "comment_id", "comment_kind", "mode", "reason"}: mode is review (run the PR
    check), outdated (mark the review outdated, no AI) or skip (with the reason)."""
    out = {"pr": None, "head_sha": None, "head_repo": None, "comment_id": None, "comment_kind": None,
           "mode": "skip", "reason": None}

    def skip(reason: str) -> dict:
        return {**out, "mode": "skip", "reason": reason}

    def review() -> dict:
        if not api_key:
            return skip("no Anthropic API key available")
        return {**out, "mode": "review"}

    action = event.get("action")
    if event_name == "pull_request":
        pull = event.get("pull_request") or {}
        head, base = pull.get("head") or {}, pull.get("base") or {}
        out.update(pr=pull.get("number"), head_sha=head.get("sha"), head_repo=(head.get("repo") or {}).get("full_name"))
        base_repo = (base.get("repo") or {}).get("full_name") or (event.get("repository") or {}).get("full_name")
        if not out["head_repo"] or out["head_repo"] != base_repo:
            return skip("pull request comes from a fork")
        if action == "synchronize":  # drafts too: marking an earlier review outdated is free (no AI)
            return {**out, "mode": "outdated"}
        if pull.get("draft"):
            return skip("draft pull request")
        if action in REVIEW_ACTIONS:
            return review()
        return skip("this pull_request action does not start a check")

    if event_name not in COMMENT_EVENTS:
        return skip("not a pull request event")
    key, kind, actions = COMMENT_EVENTS[event_name]
    if action not in actions:
        return skip("this comment action does not start a check")
    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        if not issue.get("pull_request"):
            return skip("comment is not on a pull request")
        pr = issue.get("number")
    else:
        pr = (event.get("pull_request") or {}).get("number")
    item = event.get(key) or {}
    out.update(pr=pr, comment_id=item.get("id"), comment_kind=kind)
    user = item.get("user") or {}
    body = item.get("body") or ""
    if user.get("type") == "Bot":
        return skip("comment by a bot")
    if COMMENT_MARKER in body or QUESTIONS_MARKER in body:
        return skip("comment is Assay's own")
    if not (TRIGGER_COMMAND_RE.match(body.lstrip()) or TRIGGER_KEYWORD in body.casefold() or _quotes(body)):
        return skip("no trigger (/assay review, assay: or a quote of Assay's comment)")
    if not api_key:
        return skip("no Anthropic API key available")
    if not token:
        raise Invalid("GITHUB_TOKEN is not set")

    from assay.connectors.github_comments import GitHubComments
    from assay.connectors.github_pr import GitHubPR

    repo = (event.get("repository") or {}).get("full_name")

    def ours() -> list[str]:
        found = GitHubComments(token, repo, transport=transport).find_many(pr, [COMMENT_MARKER, QUESTIONS_MARKER])
        return [(c or {}).get("body") or "" for c in found.values()]

    if not _trigger(body, ours):
        return skip("no trigger (/assay review, assay: or a quote of Assay's comment)")
    github = GitHubPR(token, repo, transport=transport)
    if not user.get("login") or github.permission(user["login"]) not in WRITE_PERMISSIONS:
        return skip("commenter has no write access")
    pull = github.pull(pr)
    out.update(head_sha=pull["head_sha"], head_repo=pull["head_repo"])
    if not pull["head_repo"] or pull["head_repo"] != pull["base_repo"]:
        return skip("pull request comes from a fork")
    if pull["draft"]:
        return skip("draft pull request")
    return review()


def stop_local_database(wait_s: float = 30.0) -> dict:
    """Stop the throwaway PostgreSQL this run started under ASSAY_HOME, if it is still running.

    On GitHub's hosted runners the machine is discarded after the job, so a left-over server never mattered; on a
    self-hosted runner it would keep running after every job. A fast shutdown (SIGINT) ends it cleanly."""
    import time

    from assay import procs

    try:
        from pgserver.utils import PostmasterInfo
    except ImportError:
        return {"stopped": False, "reason": "pgserver is not installed"}
    info = PostmasterInfo.read_from_pgdata(paths.pg_dir())
    if info is None or not info.is_running():
        return {"stopped": False, "reason": "no local database is running"}
    if sys.platform == "win32":  # pg_ctl stops it cleanly there (no SIGINT on Windows)
        return _stop_local_database_windows(info.pid, wait_s)
    if not procs.alive(info.pid):
        return {"stopped": False, "reason": "no local database is running"}
    procs.interrupt(info.pid)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not procs.alive(info.pid):
            return {"stopped": True, "pid": info.pid}
        time.sleep(0.2)
    return {"stopped": False, "pid": info.pid, "reason": f"still running after {wait_s:.0f}s"}


def _stop_local_database_windows(pid: int, wait_s: float) -> dict:
    import math
    import subprocess

    from pgserver._commands import pg_ctl

    wait = max(1, math.ceil(wait_s))
    try:  # pg_ctl's own -t ends its wait; the process timeout is only a backstop a little later
        pg_ctl(["-w", "-t", str(wait), "-m", "fast", "stop"], pgdata=paths.pg_dir(), timeout=wait + 10)
    except subprocess.TimeoutExpired:
        return {"stopped": False, "pid": pid, "reason": f"still running after {wait_s:.0f}s"}
    except subprocess.CalledProcessError:
        return {"stopped": False, "pid": pid, "reason": "pg_ctl could not stop the local database"}
    except OSError as exc:
        return {"stopped": False, "pid": pid, "reason": f"pg_ctl could not be started: {exc.strerror or exc}"}
    return {"stopped": True, "pid": pid}
