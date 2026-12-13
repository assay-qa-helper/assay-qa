"""Portable runner for Assay's PR check: render the prompt, run Claude Code with a timeout that kills the whole
process tree, install Claude Code into a folder, and run the whole pipeline on CIs other than GitHub Actions.

Stdlib only, and no GNU tools, so it runs the same on Linux, macOS and Windows. It works both as
`python -m assay.ci_runner …` and as `python plugin/assay/ci_runner.py …` (before Assay is installed).
"""
import sys

if __name__ == "__main__" and __package__ in (None, ""):
    # Run as a script: its own folder is first on sys.path, and Assay's modules there (secrets.py, …) would shadow
    # the standard library.
    import os.path as _p

    sys.path = [x for x in sys.path if _p.abspath(x or ".") != _p.dirname(_p.abspath(__file__))]

import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import quote, unquote  # noqa: E402

CLAUDE_CODE_VERSION = "2.1.341"
HOST_LABELS = {"github": "GitHub", "azure": "Azure Repos", "gitlab": "GitLab"}
# A pull request reference's separator per host, like code_hosts' format_pr_ref (the runner cannot import Assay).
REF_SEP = {"github": "#", "azure": "!", "gitlab": "!"}
DEFAULT_REF_SEP = "!"
ALLOWED_TOOLS = "Bash,Read,Grep,Glob,Agent,Task,Skill,Write,Edit"
DEFAULT_TIMEOUT_S = 1200
TIMEOUT_EXIT = 124
NOT_FOUND_EXIT = 127
GRACE_S = 10

# The publish warnings and failure texts are the PR check action's own wording.
WARN_NOT_POSTED = "Assay could not post the PR check comment"
WARN_NOT_COMPLETED = "Assay PR check could not complete"
WARN_VERDICT_SKIPPED = "Assay verdict status skipped: add `statuses: write` to the workflow permissions"
PREPARE_FAILURE = "Prepare step failure"
CLAUDE_FAILURE = "Claude step failure"


def host_repo(host: str, repo: str) -> str:
    """The repository as the host's pull request references write it: on a host other than GitHub each path part is
    percent-encoded (`My Project/Web App` is `My%20Project/Web%20App`), idempotently, like code_hosts.pr_ref_part
    (the runner cannot import Assay). GitHub repositories are unchanged."""
    if host == "github":
        return repo
    return "/".join(quote(unquote(part.strip()), safe="-._~") for part in repo.split("/"))


def render_prompt(template: str, repo: str, pr, discussion: Path | None, host: str = "github") -> str:
    """The prompt exactly as the action's bash step built it, plus the code host's label and its pull request
    reference: `{ref}` is `repo#n` on GitHub and `repo!n` elsewhere. On a host the runner knows, the template's
    `{repo}#{pr}` is that reference too, so a GitHub prompt renders unchanged."""
    if discussion is not None and Path(discussion).is_file() and Path(discussion).stat().st_size > 0:
        prompt = template.replace("{discussion}", str(discussion))
    else:
        prompt = "\n".join(line for line in template.split("\n") if "{discussion}" not in line)
    if host in REF_SEP:
        prompt = prompt.replace("{repo}#{pr}", "{ref}")
    prompt = prompt.replace("{ref}", f"{repo}{REF_SEP.get(host, DEFAULT_REF_SEP)}{pr}")
    prompt = prompt.replace("{repo}", repo).replace("{pr}", str(pr)).replace("{host}", HOST_LABELS.get(host, host))
    return prompt.rstrip("\n")


def run_with_timeout(cmd: list[str], timeout_s: float, cwd: str | None = None, env: dict | None = None,
                     input_text: str | None = None) -> int:
    """Run cmd; return its exit code, or 124 when it ran out of time. input_text: written to the child's stdin,
    which is then closed. The whole process tree is killed on a timeout, and also when the runner itself is
    interrupted (Ctrl-C, or SIGTERM from a CI cancel) before the exception goes on. A child killed by a signal
    returns 128 + the signal, like a shell."""
    stdin = subprocess.PIPE if input_text is not None else None
    if os.name == "nt":
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=stdin,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=stdin, start_new_session=True)
    previous = _raise_on_sigterm()
    try:
        proc.communicate(input=None if input_text is None else input_text.encode("utf-8"), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree_ignoring_sigterm(proc, previous)
        return TIMEOUT_EXIT
    except BaseException:
        _kill_tree_ignoring_sigterm(proc, previous)
        raise
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
    return _exit_code(proc.returncode)


def _exit_code(code: int) -> int:
    return 128 - code if code < 0 else code


def _raise_on_sigterm():
    """POSIX, main thread: make SIGTERM raise SystemExit(143) so the child's tree is killed on the way out.
    Returns the previous handler to restore, or None when nothing was installed."""
    if os.name == "nt" or threading.current_thread() is not threading.main_thread():
        return None

    def handler(signum, frame):
        raise SystemExit(128 + signum)

    return signal.signal(signal.SIGTERM, handler)


def _kill_tree_ignoring_sigterm(proc: subprocess.Popen, previous) -> None:
    """Kill the tree with SIGTERM ignored when the runner installed its handler (previous is not None): a second
    SIGTERM would otherwise raise inside _kill_tree and skip the SIGKILL escalation. The caller restores previous."""
    if previous is not None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    _kill_tree(proc)


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:            # taskkill failed: at least end the direct child
            proc.kill()
            proc.wait(timeout=30)
        return
    pgid = proc.pid                                  # start_new_session: the child leads its own process group
    if not _signal_group(pgid, signal.SIGTERM):
        proc.wait()
        return
    deadline = time.monotonic() + GRACE_S
    while time.monotonic() < deadline:
        proc.poll()                                  # reap the leader so an exited group reads as empty
        if not _signal_group(pgid, 0):
            break
        time.sleep(0.1)
    else:
        _signal_group(pgid, signal.SIGKILL)
    proc.wait()


def _signal_group(pgid: int, sig: int) -> bool:
    """Signal the process group; False when it has no process left."""
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:                          # macOS: a group holding only zombies
        return False
    return True


def _run(cmd: list[str], env: dict | None = None, cwd: str | None = None, timeout_s: float | None = None,
         capture: bool = False, input_text: str | None = None) -> subprocess.CompletedProcess:
    """The runner's one way to start a process. timeout_s: kill the tree after it (exit 124). capture: keep
    stdout as text. input_text: sent on stdin (with timeout_s). A missing program exits 127, like a shell."""
    try:
        if timeout_s is not None:
            code = run_with_timeout(cmd, timeout_s, cwd=cwd, env=env, input_text=input_text)
            return subprocess.CompletedProcess(cmd, code, None)
        done = subprocess.run(cmd, env=env, cwd=cwd, stdout=subprocess.PIPE if capture else None,
                              text=True, encoding="utf-8", errors="replace")
        return subprocess.CompletedProcess(cmd, _exit_code(done.returncode), done.stdout)
    except FileNotFoundError:
        print(f"{cmd[0]}: command not found", file=sys.stderr)
        return subprocess.CompletedProcess(cmd, NOT_FOUND_EXIT, "" if capture else None)


def claude_command(prompt: str, plugin_dir: str, max_turns, permission_mode: str = "acceptEdits",
                   path: str | None = None, prompt_via_stdin: bool = os.name == "nt") -> list[str]:
    """The Claude Code command line of the PR check. path: the PATH to find claude on (default: this process's).
    prompt_via_stdin (default on Windows): leave the prompt out of argv, the caller sends it on stdin. On Windows
    claude is npm's .cmd shim, and cmd.exe can neither carry a newline through %* nor quote arbitrary text safely.
    Exits 127 when claude is not installed."""
    claude = shutil.which("claude", path=path)
    if not claude:
        print("claude: command not found", file=sys.stderr)
        sys.exit(NOT_FOUND_EXIT)
    return [claude, "-p", *([] if prompt_via_stdin else [prompt]), "--plugin-dir", str(plugin_dir),
            "--permission-mode", permission_mode, "--allowedTools", ALLOWED_TOOLS, "--max-turns", str(max_turns)]


def install_claude(dest: Path, version: str = CLAUDE_CODE_VERSION) -> Path:
    """Install Claude Code into dest (no global install: no admin rights needed); return its bin folder."""
    npm = shutil.which("npm") or "npm"
    code = _run([npm, "i", "--prefix", str(dest), "--no-fund", "--no-audit",
                 f"@anthropic-ai/claude-code@{version}"]).returncode
    if code != 0:
        raise RuntimeError(f"npm install failed with exit code {code}")
    return Path(dest) / "node_modules" / ".bin"


def notice(level: str, text: str, ci: str) -> None:
    if ci == "github":
        print(f"::{'warning' if level == 'warning' else 'notice'}::{text}", flush=True)
    else:
        print(f"{'WARNING' if level == 'warning' else 'NOTE'}: {text}", flush=True)


def _review(template: str, repo: str, pr, plugin_dir: str, max_turns, discussion: Path | None = None,
            host: str = "github", permission_mode: str = "acceptEdits", timeout_s: float = DEFAULT_TIMEOUT_S,
            cwd: str | None = None, env: dict | None = None, prompt_via_stdin: bool = os.name == "nt") -> int:
    prompt = render_prompt(template, repo, pr, discussion, host)
    try:
        cmd = claude_command(prompt, plugin_dir, max_turns, permission_mode,
                             path=(env or os.environ).get("PATH"), prompt_via_stdin=prompt_via_stdin)
    except SystemExit as exc:
        return int(exc.code)
    code = _run(cmd, env=env, cwd=cwd, timeout_s=timeout_s,
                input_text=prompt if prompt_via_stdin else None).returncode
    if code == TIMEOUT_EXIT:
        print(f"Claude timed out after {timeout_s / 60:g}m", flush=True)
    return code


def _assay(*args: str) -> list[str]:
    return [sys.executable, "-m", "assay", *args]


def _publish_warnings(result: str) -> list[str]:
    """The warnings the action prints for an `assay ci publish` result."""
    try:
        data = json.loads(result)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict):
        data = {}
    warnings = []
    if data.get("ok") is not True:
        warnings.append(WARN_NOT_POSTED)
    elif data.get("completed") is False:
        warnings.append(WARN_NOT_COMPLETED)
    check = str(data.get("verdict_check") or "")
    if check.startswith("skipped"):
        warnings.append(check if "ASSAY_GITLAB_TOKEN" in check else WARN_VERDICT_SKIPPED)
    return warnings


def _all(args) -> int:
    """The whole PR check for CIs other than GitHub Actions. Never fails: a failed step becomes the comment."""
    temp = Path(tempfile.mkdtemp(prefix="assay-ci-"))
    env = dict(os.environ)
    env.setdefault("ASSAY_HOME", str(temp / "assay-home"))
    env["ASSAY_CI"] = "1"
    try:
        _pipeline(args, temp, env)
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    return 0


def _claude_env(env: dict) -> dict:
    """The Claude step's environment, scoped like the action's: no tracker options and no database URL."""
    return {k: v for k, v in env.items()
            if not k.upper().startswith("CLAUDE_PLUGIN_OPTION_") and k.upper() != "ASSAY_DATABASE_URL"}


def _discussion(args, temp: Path, env: dict) -> Path | None:
    """The PR discussion for the review, as the action's discussion step collects it, with the same policy inputs
    (ASSAY_ON_REPLY, ASSAY_ACCEPT_FROM, ASSAY_DISCUSSION_AUTHORS; the action's defaults). It is context, not a
    requirement: a failure is a notice and the review runs without it."""
    out = temp / "discussion.md"
    cmd = _assay("pr", "discussion", "--host", args.host,
                 *(["--host-url", args.host_url] if args.host_url else []),
                 "--repo", args.repo, "--pr", str(args.pr), "--out", str(out),
                 "--on-reply", env.get("ASSAY_ON_REPLY") or "keep",
                 "--accept-from", env.get("ASSAY_ACCEPT_FROM") or "",
                 "--authors", env.get("ASSAY_DISCUSSION_AUTHORS") or "collaborators")
    try:
        code = _run(cmd, env=env).returncode
    except Exception as exc:
        notice("warning", f"The PR discussion could not be collected ({type(exc).__name__}); the review runs "
                          "without it", args.ci)
        return None
    if code != 0:
        notice("warning", "The PR discussion could not be collected; the review runs without it", args.ci)
        return None
    return out


def _pipeline(args, temp: Path, env: dict) -> None:
    # Every step is guarded: a failure becomes a notice or the comment's failure text, never an exit.
    def failed(step: str, exc: Exception) -> None:
        notice("warning", f"{step} failed: {type(exc).__name__}: {exc}", args.ci)

    try:
        if _run([sys.executable, "-m", "pip", "install", args.assay_src]).returncode != 0:
            notice("warning", "Assay could not be installed with pip", args.ci)
    except Exception as exc:
        failed("pip install", exc)
    try:
        bin_dir = install_claude(temp / "claude-code")
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    except Exception as exc:
        # Like the action: without Claude the Claude step fails and the comment says the check could not complete.
        notice("warning", f"Claude Code could not be installed: {exc}", args.ci)

    failure = None
    try:
        prepared = _run(_assay("ci", "prepare", "--workspace", args.workspace, "--repo", args.repo,
                               "--pr", str(args.pr), "--head-sha", args.head_sha, "--host", args.host,
                               *(["--host-url", args.host_url] if args.host_url else [])),
                        env=env).returncode
    except Exception as exc:
        failed("Prepare", exc)
        prepared = 1
    if prepared != 0:
        failure = PREPARE_FAILURE
    else:
        discussion = _discussion(args, temp, env) if args.host != "github" else None
        try:
            template = Path(args.prompt_file).read_text(encoding="utf-8")
            reviewed = _review(template, args.repo, args.pr, args.assay_src, args.max_turns, discussion=discussion,
                               host=args.host, cwd=args.workspace, env=_claude_env(env))
        except Exception as exc:
            failed("Claude", exc)
            reviewed = 1
        if reviewed != 0:
            failure = CLAUDE_FAILURE

    publish = _assay("ci", "publish", "--out", args.out)
    if args.host_url:
        publish += ["--host-url", args.host_url]
    if failure:
        publish += ["--failure", failure]
    try:
        result = _run(publish, env=env, capture=True).stdout or ""
    except Exception as exc:
        failed("Publish", exc)
        result = ""
    print(result.rstrip("\n"), flush=True)
    for text in _publish_warnings(result):
        notice("warning", text, args.ci)

    try:
        _run(_assay("ci", "cleanup"), env=env)
    except Exception as exc:
        failed("Cleanup", exc)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="assay.ci_runner", description="Run Assay's PR check on any CI.")
    sub = parser.add_subparsers(dest="command", required=True)

    review = sub.add_parser("review", help="render the prompt and run Claude Code on the checked-out PR")
    review.add_argument("--repo", required=True)
    review.add_argument("--pr", required=True)
    review.add_argument("--prompt-file", required=True)
    review.add_argument("--plugin-dir", required=True)
    review.add_argument("--max-turns", required=True)
    review.add_argument("--discussion")
    review.add_argument("--host", default="github")
    review.add_argument("--permission-mode", default="acceptEdits")
    review.add_argument("--timeout-s", type=float, default=DEFAULT_TIMEOUT_S)

    install = sub.add_parser("install-claude", help="install Claude Code into a folder and print its bin folder")
    install.add_argument("--dest", required=True)

    full = sub.add_parser("all", help="the whole PR check for CIs other than GitHub Actions; always exits 0")
    full.add_argument("--assay-src", required=True, help="Assay's plugin folder")
    full.add_argument("--workspace", required=True)
    full.add_argument("--host", required=True)
    full.add_argument("--host-url", help="the code host's organization or collection URL (Azure)")
    full.add_argument("--repo", required=True)
    full.add_argument("--pr", required=True)
    full.add_argument("--head-sha", required=True)
    full.add_argument("--prompt-file", required=True)
    full.add_argument("--out", required=True)
    full.add_argument("--max-turns", default="80")
    full.add_argument("--ci", choices=["plain", "github"], default="plain")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if getattr(args, "repo", None) is not None:
        args.repo = host_repo(args.host, args.repo)  # one encoded form for prepare, the prompt and the discussion
    if args.command == "review":
        template = Path(args.prompt_file).read_text(encoding="utf-8")
        return _review(template, args.repo, args.pr, args.plugin_dir, args.max_turns,
                       discussion=Path(args.discussion) if args.discussion else None, host=args.host,
                       permission_mode=args.permission_mode, timeout_s=args.timeout_s)
    if args.command == "install-claude":
        try:
            print(install_claude(Path(args.dest)), flush=True)
        except RuntimeError as exc:
            print(f"install-claude: {exc}", file=sys.stderr)
            return 1
        return 0
    return _all(args)


if __name__ == "__main__":
    sys.exit(main())
