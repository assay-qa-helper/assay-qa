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
    tpl = (ACTION_DIR / "prompt.md").read_text()
    d = tmp_path / "discussion.md"
    d.write_text("x")
    out = render_prompt(tpl, "acme/web", 42, d)
    assert out == tpl.replace("{discussion}", str(d)).replace("{repo}", "acme/web").replace("{pr}", "42") \
                     .replace("{host}", "GitHub").rstrip("\n")
    assert "GitHub or the tracker" in out          # the GitHub prompt text is unchanged


@pytest.mark.parametrize("kind", ["missing", "empty", "none"])
def test_render_drops_the_discussion_line_when_missing_or_empty(tmp_path, kind):
    tpl = (ACTION_DIR / "prompt.md").read_text()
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

def test_claude_command_shape(tmp_path, monkeypatch):
    claude = fake_tool(tmp_path / "bin", "claude", "")
    on_path(monkeypatch, tmp_path / "bin")
    cmd = claude_command("the prompt", "/plug", 80)
    assert Path(cmd[0]).resolve() == claude.resolve()
    assert cmd[1:] == ["-p", "the prompt", "--plugin-dir", "/plug", "--permission-mode", "acceptEdits",
                       "--allowedTools", "Bash,Read,Grep,Glob,Agent,Task,Skill,Write,Edit", "--max-turns", "80"]


def test_review_passes_the_exact_claude_arguments(tmp_path, monkeypatch):
    argv_file = tmp_path / "argv.json"
    fake_tool(tmp_path / "bin", "claude", argv_dumper(argv_file, code=3))
    on_path(monkeypatch, tmp_path / "bin")
    # one line: a Windows .cmd shim cannot pass a newline through %*
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Check {repo}#{pr}; do not post to {host}.\n", encoding="utf-8")
    code = ci_runner.main(["review", "--repo", "acme/web", "--pr", "42", "--prompt-file", str(prompt),
                           "--plugin-dir", str(tmp_path / "plug"), "--max-turns", "9",
                           "--permission-mode", "bypassPermissions"])
    assert code == 3                                  # Claude's exit code
    assert json.loads(argv_file.read_text(encoding="utf-8")) == [
        "-p", "Check acme/web#42; do not post to GitHub.", "--plugin-dir", str(tmp_path / "plug"),
        "--permission-mode", "bypassPermissions", "--allowedTools", "Bash,Read,Grep,Glob,Agent,Task,Skill,Write,Edit",
        "--max-turns", "9"]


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

    def fake_run(cmd, env=None, cwd=None, timeout_s=None, capture=False):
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
                        lambda cmd, env=None, cwd=None, timeout_s=None, capture=False:
                        subprocess.CompletedProcess(cmd, 124, None))
    prompt = tmp_path / "prompt.md"
    prompt.write_text("x", encoding="utf-8")
    ci_runner.main(["review", "--repo", "a/b", "--pr", "1", "--prompt-file", str(prompt),
                    "--plugin-dir", "p", "--max-turns", "5"])
    assert "Claude timed out after 20m" in capsys.readouterr().out


# ---------- run_with_timeout ----------

def test_run_with_timeout_returns_the_exit_code():
    assert run_with_timeout([sys.executable, "-c", "import sys; sys.exit(5)"], 30) == 5


def test_review_timeout_kills_the_process_tree(tmp_path):
    pid_file = tmp_path / "child.pid"
    grandchild = (f"import os, time\n"
                  f"open({str(pid_file) + '.tmp'!r}, 'w').write(str(os.getpid()))\n"
                  f"os.replace({str(pid_file) + '.tmp'!r}, {str(pid_file)!r})\n"
                  f"time.sleep(60)\n")
    claude = fake_tool(tmp_path / "bin", "claude",
                       f"import subprocess, sys, time\n"
                       f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
                       f"time.sleep(60)\n")
    start = time.monotonic()
    assert run_with_timeout([str(claude)], 2) == 124
    assert pid_file.exists(), "the grandchild did not start within the timeout"
    child_pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while pid_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not pid_alive(child_pid)
    assert time.monotonic() - start < 15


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
    assert f"@anthropic-ai/claude-code@{CLAUDE_CODE_VERSION}" in (ACTION_DIR / "action.yml").read_text()


def test_install_claude_fails_loudly(tmp_path, monkeypatch, capsys):
    fake_tool(tmp_path / "bin", "npm", "import sys\nsys.exit(1)\n")
    on_path(monkeypatch, tmp_path / "bin")
    with pytest.raises(RuntimeError, match="npm install failed"):
        install_claude(tmp_path / "cc")
    assert ci_runner.main(["install-claude", "--dest", str(tmp_path / "cc")]) == 1


def test_install_claude_command_prints_the_bin_dir(tmp_path, monkeypatch, capsys):
    fake_tool(tmp_path / "bin", "npm", "")
    on_path(monkeypatch, tmp_path / "bin")
    assert ci_runner.main(["install-claude", "--dest", str(tmp_path / "cc")]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "cc" / "node_modules" / ".bin")


# ---------- all ----------

class FakeRun:
    """Stands in for ci_runner._run: records each call and answers per step."""

    def __init__(self, prepare=0, claude=0, publish_out='{"ok": true, "completed": true}'):
        self.calls = []
        self.prepare, self.claude, self.publish_out = prepare, claude, publish_out

    def __call__(self, cmd, env=None, cwd=None, timeout_s=None, capture=False):
        self.calls.append({"cmd": list(cmd), "env": dict(env or {}), "cwd": cwd, "timeout_s": timeout_s})
        code, out = 0, None
        if cmd[1:4] == ["-m", "assay", "ci"] and cmd[4] == "prepare":
            code = self.prepare
        elif cmd[1:4] == ["-m", "assay", "ci"] and cmd[4] == "publish":
            out = self.publish_out
        elif "-p" in cmd:
            code = self.claude
        return subprocess.CompletedProcess(cmd, code, out)

    def step(self, name):
        return next(c for c in self.calls if name in c["cmd"])


def run_all(tmp_path, monkeypatch, fake, ci="plain", assay_home=None):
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
                           "--prompt-file", str(prompt), "--out", str(tmp_path / "out"), "--ci", ci])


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
    assert review["cmd"][1:3] == ["-p", "Review acme/web#42 on GitHub."]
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


# ---------- misc ----------

def test_notice_formats(capsys):
    notice("warning", "w1", "github")
    notice("notice", "n1", "github")
    notice("warning", "w2", "plain")
    notice("notice", "n2", "plain")
    assert capsys.readouterr().out.splitlines() == ["::warning::w1", "::notice::n1", "WARNING: w2", "NOTE: n2"]


def test_runner_imports_nothing_from_assay_at_module_level():
    src = Path(ci_runner.__file__).read_text()
    top = [line for line in src.splitlines() if line.startswith(("import ", "from "))]
    assert not [line for line in top if "assay" in line]


@pytest.mark.parametrize("how", ["module", "script"])
def test_runner_runs_as_module_and_as_script(how):
    target = ["-m", "assay.ci_runner"] if how == "module" else [str(ROOT / "plugin/assay/ci_runner.py")]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "plugin")} if how == "module" else None
    out = subprocess.run([sys.executable, *target, "--help"], capture_output=True, text=True, env=env, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert "review" in out.stdout and "install-claude" in out.stdout and "all" in out.stdout
