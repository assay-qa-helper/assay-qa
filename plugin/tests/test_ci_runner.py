import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from assay import ci_runner
from assay.ci_runner import (CLAUDE_CODE_VERSION, claude_command, install_claude, notice, render_prompt,
                             run_with_timeout)

ROOT = Path(__file__).parents[2]
ACTION_DIR = ROOT / ".github/actions/pr-check"
WINDOWS = os.name == "nt"


def fake_tool(bin_dir: Path, name: str, body: str) -> Path:
    """A fake command `name` on bin_dir: a Python script behind a shebang (POSIX) or a .cmd shim (Windows)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / f"{name}_fake.py"
    script.write_text(body, encoding="utf-8")
    if WINDOWS:
        shim = bin_dir / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        shim = bin_dir / name
        shim.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        shim.chmod(0o755)
    return shim


def argv_dumper(out: Path, code: int = 0) -> str:
    return (f"import json, sys\n"
            f"open({str(out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv[1:]))\n"
            f"sys.exit({code})\n")


def on_path(monkeypatch, bin_dir: Path):
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))


def pid_alive(pid: int) -> bool:
    if WINDOWS:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ---------- render_prompt ----------

def test_render_matches_the_bash_step_for_github(tmp_path):
    tpl = (ACTION_DIR / "prompt.md").read_text(encoding="utf-8")
    d = tmp_path / "discussion.md"
    d.write_text("x")
    out = render_prompt(tpl, "acme/web", 42, d)
    assert out == tpl.replace("{discussion}", str(d)).replace("{repo}", "acme/web").replace("{pr}", "42") \
                     .replace("{host}", "GitHub").rstrip("\n")
    assert "GitHub or the tracker" in out          # the GitHub prompt text is unchanged


@pytest.mark.parametrize("kind", ["missing", "empty", "none"])
def test_render_drops_the_discussion_line_when_missing_or_empty(tmp_path, kind):
    tpl = (ACTION_DIR / "prompt.md").read_text(encoding="utf-8")
    d = tmp_path / "discussion.md"
    if kind == "empty":
        d.write_text("")
    out = render_prompt(tpl, "acme/web", "7", None if kind == "none" else d)
    # bash: grep -v '{discussion}' then $(...) strips trailing newlines
    kept = "\n".join(line for line in tpl.split("\n") if "{discussion}" not in line)
    assert out == kept.replace("{repo}", "acme/web").replace("{pr}", "7").replace("{host}", "GitHub").rstrip("\n")
    assert "{discussion}" not in out and "Read the PR discussion" not in out
    assert "acme/web#7" in out


def test_render_uses_the_host_label_or_the_host_name():
    tpl = "post to {host} on {repo}#{pr}\n\n"
    assert render_prompt(tpl, "a/b", 1, None) == "post to GitHub on a/b#1"
    assert render_prompt(tpl, "a/b", 1, None, host="forgejo") == "post to forgejo on a/b#1"


# ---------- claude_command / review ----------

TOOLS = "Bash,Read,Grep,Glob,Agent,Task,Skill,Write,Edit"
# newlines, cmd.exe metacharacters and quotes: all must reach Claude intact
TRICKY = 'Check {repo}#{pr} on {host}.\nLine two: 100% ^caret "quoted" & | < > \'single\'\n\nLast line.\n'
TRICKY_RENDERED = TRICKY.replace("{repo}", "acme/web").replace("{pr}", "42").replace("{host}", "GitHub").rstrip("\n")


def claude_recorder(out: Path, code: int = 0) -> str:
    """A fake claude that records its argv, and its stdin when the prompt is not in argv."""
    return (f"import json, sys\n"
            f"argv = sys.argv[1:]\n"
            f"via_stdin = argv[1:2] == ['--plugin-dir']\n"
            f"stdin = sys.stdin.buffer.read().decode('utf-8') if via_stdin else None\n"
            f"open({str(out)!r}, 'w', encoding='utf-8').write(json.dumps({{'argv': argv, 'stdin': stdin}}))\n"
            f"sys.exit({code})\n")


@pytest.mark.parametrize("via_stdin", [False, True])
def test_claude_command_shape(tmp_path, monkeypatch, via_stdin):
    claude = fake_tool(tmp_path / "bin", "claude", "")
    on_path(monkeypatch, tmp_path / "bin")
    cmd = claude_command("the prompt\nline 2", "/plug", 80, prompt_via_stdin=via_stdin)
    assert Path(cmd[0]).resolve() == claude.resolve()
    assert cmd[1:] == ["-p", *([] if via_stdin else ["the prompt\nline 2"]), "--plugin-dir", "/plug",
                       "--permission-mode", "acceptEdits", "--allowedTools", TOOLS, "--max-turns", "80"]


def test_claude_command_sends_the_prompt_on_stdin_only_on_windows(tmp_path, monkeypatch):
    fake_tool(tmp_path / "bin", "claude", "")
    on_path(monkeypatch, tmp_path / "bin")
    assert ("the prompt" in claude_command("the prompt", "/plug", 80)) is (not WINDOWS)


def test_review_passes_the_exact_claude_arguments(tmp_path, monkeypatch):
    rec = tmp_path / "rec.json"
    fake_tool(tmp_path / "bin", "claude", claude_recorder(rec, code=3))
    on_path(monkeypatch, tmp_path / "bin")
    prompt = tmp_path / "prompt.md"
    prompt.write_text(TRICKY, encoding="utf-8")
    code = ci_runner.main(["review", "--repo", "acme/web", "--pr", "42", "--prompt-file", str(prompt),
                           "--plugin-dir", str(tmp_path / "plug"), "--max-turns", "9",
                           "--permission-mode", "bypassPermissions"])
    assert code == 3                                  # Claude's exit code
    got = json.loads(rec.read_text(encoding="utf-8"))
    # POSIX keeps the prompt in argv (the Linux run is unchanged); Windows sends it on stdin
    assert got["argv"] == ["-p", *([] if WINDOWS else [TRICKY_RENDERED]), "--plugin-dir", str(tmp_path / "plug"),
                           "--permission-mode", "bypassPermissions", "--allowedTools", TOOLS, "--max-turns", "9"]
    assert got["stdin"] == (TRICKY_RENDERED if WINDOWS else None)


def test_review_via_stdin_carries_the_whole_prompt(tmp_path, monkeypatch):
    rec = tmp_path / "rec.json"
    fake_tool(tmp_path / "bin", "claude", claude_recorder(rec))
    on_path(monkeypatch, tmp_path / "bin")
    assert ci_runner._review(TRICKY, "acme/web", 42, "plug", 9, prompt_via_stdin=True) == 0
    got = json.loads(rec.read_text(encoding="utf-8"))
    assert got["argv"] == ["-p", "--plugin-dir", "plug", "--permission-mode", "acceptEdits",
                           "--allowedTools", TOOLS, "--max-turns", "9"]
    assert got["stdin"] == TRICKY_RENDERED


def test_review_without_claude_exits_127(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    prompt = tmp_path / "prompt.md"
    prompt.write_text("x {repo}", encoding="utf-8")
    code = ci_runner.main(["review", "--repo", "a/b", "--pr", "1", "--prompt-file", str(prompt),
                           "--plugin-dir", "p", "--max-turns", "5"])
    assert code == 127
    assert "claude: command not found" in capsys.readouterr().err


def test_review_prints_the_timeout_in_minutes(tmp_path, monkeypatch, capsys):
    fake_tool(tmp_path / "bin", "claude", "")
    on_path(monkeypatch, tmp_path / "bin")
    seen = {}

    def fake_run(cmd, env=None, cwd=None, timeout_s=None, capture=False, input_text=None):
        seen["timeout_s"] = timeout_s
        return subprocess.CompletedProcess(cmd, 124, None)

    monkeypatch.setattr(ci_runner, "_run", fake_run)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("x", encoding="utf-8")
    code = ci_runner.main(["review", "--repo", "a/b", "--pr", "1", "--prompt-file", str(prompt),
                           "--plugin-dir", "p", "--max-turns", "5", "--timeout-s", "600"])
    assert code == 124 and seen["timeout_s"] == 600
    assert "Claude timed out after 10m" in capsys.readouterr().out


def test_review_timeout_defaults_to_20_minutes(tmp_path, monkeypatch, capsys):
    fake_tool(tmp_path / "bin", "claude", "")
    on_path(monkeypatch, tmp_path / "bin")
    monkeypatch.setattr(ci_runner, "_run",
                        lambda cmd, env=None, cwd=None, timeout_s=None, capture=False, input_text=None:
                        subprocess.CompletedProcess(cmd, 124, None))
    prompt = tmp_path / "prompt.md"
    prompt.write_text("x", encoding="utf-8")
    ci_runner.main(["review", "--repo", "a/b", "--pr", "1", "--prompt-file", str(prompt),
                    "--plugin-dir", "p", "--max-turns", "5"])
    assert "Claude timed out after 20m" in capsys.readouterr().out


# ---------- run_with_timeout ----------

def test_run_with_timeout_returns_the_exit_code():
    assert run_with_timeout([sys.executable, "-c", "import sys; sys.exit(5)"], 30) == 5


def tree_claude(tmp_path):
    """A fake claude that starts a grandchild; the grandchild writes its pid to a file, and both sleep 60 s."""
    pid_file = tmp_path / "child.pid"
    grandchild = (f"import os, time\n"
                  f"open({str(pid_file) + '.tmp'!r}, 'w').write(str(os.getpid()))\n"
                  f"os.replace({str(pid_file) + '.tmp'!r}, {str(pid_file)!r})\n"
                  f"time.sleep(60)\n")
    claude = fake_tool(tmp_path / "bin", "claude",
                       f"import subprocess, sys, time\n"
                       f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
                       f"time.sleep(60)\n")
    return claude, pid_file


def wait_for(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.1)
    return predicate()


def assert_gone(pid_file: Path):
    assert wait_for(pid_file.exists, 10), "the grandchild never wrote its pid"
    child_pid = int(pid_file.read_text(encoding="utf-8"))
    assert wait_for(lambda: not pid_alive(child_pid), 5), "the grandchild outlived the kill"


def test_review_timeout_kills_the_process_tree(tmp_path):
    claude, pid_file = tree_claude(tmp_path)
    start = time.monotonic()
    # 5 s, not 2: slow Windows runners need the time to start two Pythons before the timeout fires
    assert run_with_timeout([str(claude)], 5) == 124
    assert_gone(pid_file)
    assert time.monotonic() - start < 15


def test_an_interrupted_runner_kills_the_process_tree(tmp_path, monkeypatch):
    claude, pid_file = tree_claude(tmp_path)
    real_popen = subprocess.Popen

    class Interrupted(real_popen):
        def communicate(self, *args, **kwargs):
            if self.args == [str(claude)]:            # only the fake claude; taskkill on Windows runs normally
                wait_for(pid_file.exists, 10)
                raise KeyboardInterrupt
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(ci_runner.subprocess, "Popen", Interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_with_timeout([str(claude)], 30)
    assert_gone(pid_file)


@pytest.mark.skipif(WINDOWS, reason="SIGTERM to the own process ends it outright on Windows; no handler exists there")
def test_sigterm_to_the_runner_kills_the_process_tree(tmp_path):
    import signal
    import threading

    claude, pid_file = tree_claude(tmp_path)
    before = signal.getsignal(signal.SIGTERM)

    def cancel():
        wait_for(pid_file.exists, 10)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=cancel, daemon=True).start()
    with pytest.raises(SystemExit) as exc:
        run_with_timeout([str(claude)], 30)
    assert exc.value.code == 143
    assert_gone(pid_file)
    assert signal.getsignal(signal.SIGTERM) == before       # the runner's handler is gone again


@pytest.mark.skipif(WINDOWS, reason="SIGTERM to the own process ends it outright on Windows; no handler exists there")
def test_a_second_sigterm_cannot_interrupt_the_tree_kill(monkeypatch):
    import signal

    before = signal.getsignal(signal.SIGTERM)
    real_popen, real_kill_tree = subprocess.Popen, ci_runner._kill_tree
    during = []

    class Interrupted(real_popen):
        def communicate(self, *args, **kwargs):
            raise KeyboardInterrupt

    def kill_tree(proc):
        during.append(signal.getsignal(signal.SIGTERM))
        os.kill(os.getpid(), signal.SIGTERM)                # a second cancel while the tree is being killed
        time.sleep(0.2)
        real_kill_tree(proc)
        during.append(proc.returncode)

    monkeypatch.setattr(ci_runner.subprocess, "Popen", Interrupted)
    monkeypatch.setattr(ci_runner, "_kill_tree", kill_tree)
    with pytest.raises(KeyboardInterrupt):                  # not SystemExit(143) from inside the kill
        run_with_timeout([sys.executable, "-c", "import time; time.sleep(30)"], 30)
    assert during[0] == signal.SIG_IGN and during[1] is not None  # the kill ran to the end
    assert signal.getsignal(signal.SIGTERM) == before


@pytest.mark.skipif(WINDOWS, reason="Windows has no signals that end a process with a negative exit code")
def test_a_signal_killed_child_exits_128_plus_the_signal():
    kill_self = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    assert run_with_timeout([sys.executable, "-c", kill_self], 30) == 137
    assert ci_runner._run([sys.executable, "-c", kill_self]).returncode == 137


# ---------- install_claude ----------

def test_install_claude_uses_a_prefix_not_global(tmp_path, monkeypatch):
    argv_file = tmp_path / "npm-argv.json"
    fake_tool(tmp_path / "bin", "npm", argv_dumper(argv_file))
    on_path(monkeypatch, tmp_path / "bin")
    bin_dir = install_claude(tmp_path / "cc")
    argv = json.loads(argv_file.read_text(encoding="utf-8"))
    assert "-g" not in argv and "--global" not in argv and argv[argv.index("--prefix") + 1] == str(tmp_path / "cc")
    assert argv == ["i", "--prefix", str(tmp_path / "cc"), "--no-fund", "--no-audit",
                    f"@anthropic-ai/claude-code@{CLAUDE_CODE_VERSION}"]
    assert bin_dir == tmp_path / "cc" / "node_modules" / ".bin"


def test_claude_code_version_matches_the_action():
    assert CLAUDE_CODE_VERSION == "2.1.341"
    action = (ACTION_DIR / "action.yml").read_text(encoding="utf-8")
    assert f"@anthropic-ai/claude-code@{CLAUDE_CODE_VERSION}" in action


def test_install_claude_fails_loudly(tmp_path, monkeypatch, capsys):
    fake_tool(tmp_path / "bin", "npm", "import sys\nsys.exit(1)\n")
    on_path(monkeypatch, tmp_path / "bin")
    with pytest.raises(RuntimeError, match="npm install failed"):
        install_claude(tmp_path / "cc")
    capsys.readouterr()
    assert ci_runner.main(["install-claude", "--dest", str(tmp_path / "cc")]) == 1
    assert "install-claude: npm install failed with exit code 1" in capsys.readouterr().err


def test_install_claude_command_prints_the_bin_dir(tmp_path, monkeypatch, capsys):
    fake_tool(tmp_path / "bin", "npm", "")
    on_path(monkeypatch, tmp_path / "bin")
    assert ci_runner.main(["install-claude", "--dest", str(tmp_path / "cc")]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "cc" / "node_modules" / ".bin")


# ---------- all ----------

class FakeRun:
    """Stands in for ci_runner._run: records each call and answers per step."""

    def __init__(self, prepare=0, claude=0, pip=0, publish_out='{"ok": true, "completed": true}', raises=None):
        self.calls = []
        self.prepare, self.claude, self.pip, self.publish_out = prepare, claude, pip, publish_out
        self.raises = raises or {}                    # step name in the command -> exception to raise

    def __call__(self, cmd, env=None, cwd=None, timeout_s=None, capture=False, input_text=None):
        self.calls.append({"cmd": list(cmd), "env": dict(env or {}), "cwd": cwd, "timeout_s": timeout_s,
                           "input_text": input_text})
        for name, exc in self.raises.items():
            if name in cmd:
                raise exc
        code, out = 0, None
        if cmd[1:3] == ["-m", "pip"]:
            code = self.pip
        elif cmd[1:4] == ["-m", "assay", "ci"] and cmd[4] == "prepare":
            code = self.prepare
        elif cmd[1:4] == ["-m", "assay", "ci"] and cmd[4] == "publish":
            out = self.publish_out
        elif "-p" in cmd:
            code = self.claude
        return subprocess.CompletedProcess(cmd, code, out)

    def step(self, name):
        return next(c for c in self.calls if name in c["cmd"])


def run_all(tmp_path, monkeypatch, fake, ci="plain", assay_home=None, prompt_file=None):
    fake_tool(tmp_path / "bin", "claude", "")
    fake_tool(tmp_path / "bin", "npm", "")
    on_path(monkeypatch, tmp_path / "bin")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir(exist_ok=True)
    if assay_home:
        monkeypatch.setenv("ASSAY_HOME", assay_home)
    else:
        monkeypatch.delenv("ASSAY_HOME", raising=False)
    monkeypatch.setattr(ci_runner, "_run", fake)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Review {repo}#{pr} on {host}.\n", encoding="utf-8")
    return ci_runner.main(["all", "--assay-src", str(tmp_path / "src"), "--workspace", str(tmp_path / "ws"),
                           "--host", "github", "--repo", "acme/web", "--pr", "42", "--head-sha", "abc123",
                           "--prompt-file", str(prompt_file or prompt), "--out", str(tmp_path / "out"), "--ci", ci])


def test_all_never_fails_and_publishes_the_failure(tmp_path, monkeypatch):
    fake = FakeRun(prepare=1)
    assert run_all(tmp_path, monkeypatch, fake) == 0
    assert not [c for c in fake.calls if "-p" in c["cmd"]]          # no review after a failed prepare
    publish = fake.step("publish")["cmd"]
    assert publish[publish.index("--failure") + 1] == "Prepare step failure"
    assert fake.calls[-1]["cmd"] == [sys.executable, "-m", "assay", "ci", "cleanup"]


def test_all_runs_the_steps_in_order(tmp_path, monkeypatch):
    fake = FakeRun()
    assert run_all(tmp_path, monkeypatch, fake) == 0
    cmds = [c["cmd"] for c in fake.calls]
    assert cmds[0] == [sys.executable, "-m", "pip", "install", str(tmp_path / "src")]
    assert Path(cmds[1][0]).stem == "npm"
    prefix = Path(cmds[1][3])
    assert prefix.name == "claude-code" and prefix.parent.parent == tmp_path / "tmp"
    assert cmds[1][1:] == ["i", "--prefix", str(prefix), "--no-fund", "--no-audit",
                           f"@anthropic-ai/claude-code@{CLAUDE_CODE_VERSION}"]
    assert cmds[2] == [sys.executable, "-m", "assay", "ci", "prepare", "--workspace", str(tmp_path / "ws"),
                       "--repo", "acme/web", "--pr", "42", "--head-sha", "abc123", "--host", "github"]
    review = fake.calls[3]
    rendered = "Review acme/web#42 on GitHub."
    if WINDOWS:
        assert review["cmd"][1:3] == ["-p", "--plugin-dir"] and review["input_text"] == rendered
    else:
        assert review["cmd"][1:3] == ["-p", rendered] and review["input_text"] is None
    assert review["cmd"][review["cmd"].index("--plugin-dir") + 1] == str(tmp_path / "src")
    assert review["cmd"][review["cmd"].index("--max-turns") + 1] == "80"
    assert review["cwd"] == str(tmp_path / "ws") and review["timeout_s"] == 1200
    assert cmds[4] == [sys.executable, "-m", "assay", "ci", "publish", "--out", str(tmp_path / "out")]
    assert cmds[5] == [sys.executable, "-m", "assay", "ci", "cleanup"]
    for call in fake.calls[2:]:
        assert call["env"]["ASSAY_CI"] == "1"
        assert Path(call["env"]["ASSAY_HOME"]).name == "assay-home"
        bin_dir = call["env"]["PATH"].split(os.pathsep)[0]
        assert Path(bin_dir).parts[-3:] == ("claude-code", "node_modules", ".bin")


def test_all_with_a_missing_prompt_file_publishes_a_claude_failure(tmp_path, monkeypatch, capsys):
    fake = FakeRun()
    assert run_all(tmp_path, monkeypatch, fake, prompt_file=tmp_path / "nope.md") == 0
    publish = fake.step("publish")["cmd"]
    assert publish[publish.index("--failure") + 1] == "Claude step failure"
    assert fake.calls[-1]["cmd"][-1] == "cleanup"
    assert "WARNING: Claude failed: FileNotFoundError" in capsys.readouterr().out


def test_all_with_a_prepare_that_cannot_start_publishes_a_prepare_failure(tmp_path, monkeypatch, capsys):
    fake = FakeRun(raises={"prepare": PermissionError("not executable")})
    assert run_all(tmp_path, monkeypatch, fake) == 0
    publish = fake.step("publish")["cmd"]
    assert publish[publish.index("--failure") + 1] == "Prepare step failure"
    assert fake.calls[-1]["cmd"][-1] == "cleanup"
    assert "WARNING: Prepare failed: PermissionError: not executable" in capsys.readouterr().out


def test_all_survives_publish_and_cleanup_that_cannot_start(tmp_path, monkeypatch, capsys):
    fake = FakeRun(raises={"publish": OSError("boom"), "cleanup": OSError("bang")})
    assert run_all(tmp_path, monkeypatch, fake) == 0
    out = capsys.readouterr().out
    assert "WARNING: Publish failed: OSError: boom" in out
    assert "WARNING: Assay could not post the PR check comment" in out
    assert "WARNING: Cleanup failed: OSError: bang" in out


def test_all_warns_when_pip_install_fails(tmp_path, monkeypatch, capsys):
    assert run_all(tmp_path, monkeypatch, FakeRun(pip=1)) == 0
    assert "WARNING: Assay could not be installed with pip" in capsys.readouterr().out


def test_all_scopes_claudes_environment_like_the_action(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN", "tracker-secret")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_PROJECT_KEY", "WEB")
    monkeypatch.setenv("ASSAY_DATABASE_URL", "postgresql://db")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    fake = FakeRun()
    run_all(tmp_path, monkeypatch, fake)
    review = next(c for c in fake.calls if "-p" in c["cmd"])["env"]
    assert not [k for k in review if k.startswith("CLAUDE_PLUGIN_OPTION_")]
    assert "ASSAY_DATABASE_URL" not in review
    assert review["GITHUB_TOKEN"] == "gh-token" and review["ANTHROPIC_API_KEY"] == "sk-test"
    assert review["ASSAY_CI"] == "1" and Path(review["ASSAY_HOME"]).name == "assay-home"
    assert review["PATH"].split(os.pathsep)[0].endswith(".bin")
    for step in ("prepare", "publish"):                  # the other steps keep them
        env = fake.step(step)["env"]
        assert env["CLAUDE_PLUGIN_OPTION_TRACKER_TOKEN"] == "tracker-secret"
        assert env["ASSAY_DATABASE_URL"] == "postgresql://db"


def test_all_keeps_a_given_assay_home(tmp_path, monkeypatch):
    fake = FakeRun()
    run_all(tmp_path, monkeypatch, fake, assay_home=str(tmp_path / "home"))
    assert fake.step("prepare")["env"]["ASSAY_HOME"] == str(tmp_path / "home")


def test_all_publishes_a_claude_failure(tmp_path, monkeypatch, capsys):
    fake = FakeRun(claude=124)
    assert run_all(tmp_path, monkeypatch, fake) == 0
    publish = fake.step("publish")["cmd"]
    assert publish[publish.index("--failure") + 1] == "Claude step failure"
    assert "Claude timed out after 20m" in capsys.readouterr().out


def test_all_without_claude_publishes_a_claude_failure(tmp_path, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(ci_runner.shutil, "which", lambda name, path=None: None)
    assert run_all(tmp_path, monkeypatch, fake) == 0
    publish = fake.step("publish")["cmd"]
    assert publish[publish.index("--failure") + 1] == "Claude step failure"


@pytest.mark.parametrize("ci,warn", [("plain", "WARNING: "), ("github", "::warning::")])
@pytest.mark.parametrize("out,expected", [
    ('{"ok": true, "completed": true, "verdict_check": "pending"}', []),
    ('{"ok": false, "error": {"code": "invalid"}}', ["Assay could not post the PR check comment"]),
    ("not json", ["Assay could not post the PR check comment"]),
    ('{"ok": true, "completed": false}', ["Assay PR check could not complete"]),
    ('{"ok": true, "completed": true, "verdict_check": "skipped (no statuses: write)"}',
     ["Assay verdict status skipped: add `statuses: write` to the workflow permissions"]),
    ('{"ok": true, "completed": false, "verdict_check": "skipped"}',
     ["Assay PR check could not complete",
      "Assay verdict status skipped: add `statuses: write` to the workflow permissions"]),
])
def test_all_prints_the_publish_warnings(tmp_path, monkeypatch, capsys, ci, warn, out, expected):
    assert run_all(tmp_path, monkeypatch, FakeRun(publish_out=out), ci=ci) == 0
    printed = capsys.readouterr().out
    assert out in printed                                         # the publish result is echoed, as the action does
    assert [line[len(warn):] for line in printed.splitlines() if line.startswith(warn)] == expected


def test_all_survives_a_failing_install(tmp_path, monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(ci_runner, "install_claude", lambda dest: (_ for _ in ()).throw(RuntimeError("npm boom")))
    assert run_all(tmp_path, monkeypatch, fake) == 0
    assert fake.step("publish")
    assert fake.calls[-1]["cmd"][-1] == "cleanup"


# ---------- host-formatted ref and the Azure discussion ----------

# main's rendered GitHub prompt for ("o/r", 3, no discussion), copied as a literal
MAIN_GITHUB_PROMPT = (
    "Run Assay's PR check on o/r#3. The pull request's code is checked out in the current folder. This is an "
    "autonomous CI run: Assay is already set up by `assay ci prepare` (database, project, tracker, code repo) — do not "
    "create or change projects or settings. Do not ask questions and do not post anything to GitHub or the tracker; "
    "the workflow posts the comment itself. If an `assay` command reports a setup, database or tracker problem, do not "
    "work around it: continue the check with what you have where the skill allows it, otherwise stop and print the "
    "problem. Stop after the pr_check artifact is saved and print its key and version.")
AZ_ORG = "https://dev.azure.com/acme"


def test_github_prompt_byte_identical():
    tpl = (ACTION_DIR / "prompt.md").read_text(encoding="utf-8")
    assert render_prompt(tpl, "o/r", 3, None) == MAIN_GITHUB_PROMPT


def test_azure_prompt_uses_bang_ref():
    assert render_prompt("Check {ref} on {host}.\n", "P/r", 12, None, host="azure") == "Check P/r!12 on Azure Repos."
    assert render_prompt("Check {ref}.", "o/r", 3, None) == "Check o/r#3."
    assert render_prompt("Check {ref}.", "g/r", 5, None, host="gitlab") == "Check g/r!5."    # default separator
    tpl = (ACTION_DIR / "prompt.md").read_text(encoding="utf-8")
    out = render_prompt(tpl, "P/r", 12, None, host="azure")
    assert out.startswith("Run Assay's PR check on P/r!12. ") and "P/r#12" not in out
    assert "do not post anything to Azure Repos or the tracker" in out


class DiscussionRun(FakeRun):
    """FakeRun that also answers `assay pr discussion`, writing its --out file."""

    def __init__(self, discussion=0, **kw):
        super().__init__(**kw)
        self.discussion = discussion

    def __call__(self, cmd, env=None, cwd=None, timeout_s=None, capture=False, input_text=None):
        if cmd[1:5] == ["-m", "assay", "pr", "discussion"]:
            self.calls.append({"cmd": list(cmd), "env": dict(env or {}), "cwd": cwd, "timeout_s": timeout_s,
                               "input_text": input_text})
            if self.discussion == 0:
                Path(cmd[cmd.index("--out") + 1]).write_text("# PR discussion\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, self.discussion, None)
        return super().__call__(cmd, env=env, cwd=cwd, timeout_s=timeout_s, capture=capture, input_text=input_text)


def run_azure(tmp_path, monkeypatch, fake, host_url=AZ_ORG):
    fake_tool(tmp_path / "bin", "claude", "")
    fake_tool(tmp_path / "bin", "npm", "")
    on_path(monkeypatch, tmp_path / "bin")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir(exist_ok=True)
    monkeypatch.delenv("ASSAY_HOME", raising=False)
    monkeypatch.setattr(ci_runner, "_run", fake)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Review {ref} on {host}.\nRead the PR discussion in {discussion}.\n", encoding="utf-8")
    return ci_runner.main(["all", "--assay-src", str(tmp_path / "src"), "--workspace", str(tmp_path / "ws"),
                           "--host", "azure", *(["--host-url", host_url] if host_url else []), "--repo", "P/r",
                           "--pr", "12", "--head-sha", "abc123", "--prompt-file", str(prompt),
                           "--out", str(tmp_path / "out")])


def review_prompt(fake):
    call = next(c for c in fake.calls if "-p" in c["cmd"])
    return call["input_text"] or call["cmd"][call["cmd"].index("-p") + 1]


def test_runner_collects_discussion_for_azure(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSAY_ON_REPLY", "accept")
    monkeypatch.setenv("ASSAY_ACCEPT_FROM", "dev@acme.com")
    monkeypatch.setenv("ASSAY_DISCUSSION_AUTHORS", "all")
    fake = DiscussionRun()
    assert run_azure(tmp_path, monkeypatch, fake) == 0
    names = [c["cmd"][4] if c["cmd"][1:3] == ["-m", "assay"] else "?" for c in fake.calls]
    assert names.index("prepare") < names.index("discussion") < [i for i, c in enumerate(fake.calls)
                                                                 if "-p" in c["cmd"]][0]
    cmd = fake.step("discussion")["cmd"]
    out = cmd[cmd.index("--out") + 1]
    assert Path(out).name == "discussion.md" and Path(out).parent.parent == tmp_path / "tmp"
    assert cmd == [sys.executable, "-m", "assay", "pr", "discussion", "--host", "azure", "--host-url", AZ_ORG,
                   "--repo", "P/r", "--pr", "12", "--out", out, "--on-reply", "accept",
                   "--accept-from", "dev@acme.com", "--authors", "all"]
    assert fake.step("discussion")["env"]["ASSAY_CI"] == "1"
    assert review_prompt(fake) == f"Review P/r!12 on Azure Repos.\nRead the PR discussion in {out}."


def test_runner_discussion_defaults_and_no_host_url(tmp_path, monkeypatch):
    for name in ("ASSAY_ON_REPLY", "ASSAY_ACCEPT_FROM", "ASSAY_DISCUSSION_AUTHORS"):
        monkeypatch.delenv(name, raising=False)
    fake = DiscussionRun()
    assert run_azure(tmp_path, monkeypatch, fake, host_url=None) == 0
    cmd = fake.step("discussion")["cmd"]
    assert "--host-url" not in cmd
    assert cmd[cmd.index("--on-reply"):] == ["--on-reply", "keep", "--accept-from", "", "--authors", "collaborators"]


@pytest.mark.parametrize("how", ["exit", "raise"])
def test_runner_discussion_failure_is_a_notice(tmp_path, monkeypatch, capsys, how):
    fake = DiscussionRun(discussion=1) if how == "exit" else FakeRun(raises={"discussion": OSError("boom")})
    assert run_azure(tmp_path, monkeypatch, fake) == 0
    printed = capsys.readouterr().out
    assert "WARNING: " in printed and "discussion" in printed.lower()
    assert review_prompt(fake) == "Review P/r!12 on Azure Repos."         # the review runs without the discussion
    publish = fake.step("publish")["cmd"]
    assert "--failure" not in publish


def test_runner_collects_no_discussion_after_a_failed_prepare(tmp_path, monkeypatch):
    fake = DiscussionRun(prepare=1)
    assert run_azure(tmp_path, monkeypatch, fake) == 0
    assert not [c for c in fake.calls if "discussion" in c["cmd"]]


# ---------- misc ----------

def test_notice_formats(capsys):
    notice("warning", "w1", "github")
    notice("notice", "n1", "github")
    notice("warning", "w2", "plain")
    notice("notice", "n2", "plain")
    assert capsys.readouterr().out.splitlines() == ["::warning::w1", "::notice::n1", "WARNING: w2", "NOTE: n2"]


def test_runner_imports_nothing_from_assay_at_module_level():
    src = Path(ci_runner.__file__).read_text(encoding="utf-8")
    top = [line for line in src.splitlines() if line.startswith(("import ", "from "))]
    assert not [line for line in top if "assay" in line]


@pytest.mark.parametrize("how", ["module", "script"])
def test_runner_runs_as_module_and_as_script(how):
    target = ["-m", "assay.ci_runner"] if how == "module" else [str(ROOT / "plugin/assay/ci_runner.py")]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "plugin")} if how == "module" else None
    out = subprocess.run([sys.executable, *target, "--help"], capture_output=True, text=True, env=env, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert "review" in out.stdout and "install-claude" in out.stdout and "all" in out.stdout
