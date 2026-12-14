"""A vendor CLI (glab, gh, az) is recognised by the gate however its executable is written: quoted, in capitals, with
`.exe`, escaped, through a path, after a line continuation or behind a wrapper. Gate patterns are matched against the
command and against a copy with each command word written plainly; a match on either is a match, so plain commands
get exactly the decisions they got before."""
import pytest

from assay import agent_bindings, config, hooks
from assay.errors import Unavailable
from assay.shell_forms import normalise
from assay.trackers import active

POLICY = hooks.load_policy()
SUB = {"agent_id": "a1", "agent_type": "general-purpose"}
KEY12 = "acme/notes#12"
APPROVE12 = "assay gate approve acme/notes#12 tracker_write"
NEED_KEY = "could not read which issue this command writes to"


def forms(cli: str) -> dict:
    """The ways of writing the executable `cli`, each followed by a space; True when the issue can still be read."""
    return {f'"{cli}"': True, f"'{cli}'": True, cli.upper(): True, cli.capitalize(): True, f"{cli}.exe": True,
            f"{cli[0]}\\{cli[1:]}": True, f"{cli[0]}''{cli[1:]}": True, f"/opt/homebrew/bin/{cli}": True,
            f"./{cli}": True, f"{cli} \\\n": True, f"env X=1 {cli}": False, f"command {cli}": True,
            f"sudo {cli}": True, f"X=1 {cli}": False, f"xargs {cli}": False,
            # ANSI-C and locale quoting: recognised, but the issue is not read from such a line (refused)
            f"{cli[:-2]}$'{cli[-2]}'{cli[-1]}": False, f"$'{cli}'": False, f'$"{cli}"': False,
            # wrappers named with a path, and wrappers with flags or arguments of their own
            f"/usr/bin/env {cli}": True, f"/usr/bin/sudo {cli}": True, f"nice -n 5 {cli}": True,
            f"timeout 30 {cli}": True, f"timeout -s KILL 30s {cli}": True, f"stdbuf -oL {cli}": True}


GLAB_WRITES = ("mr note 7 -m hi", "issue close 12 -R acme/notes")


def bash(cmd, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **extra}


def decide(payload, svc=None):
    def factory():
        if svc is None:
            raise Unavailable("local database could not start")
        return svc
    return hooks.pre_tool_use(payload, POLICY, factory)


def _bind(agent_id, agent):
    agent_bindings.write(agent_id, {"agent_run_id": "r-" + agent_id.ljust(34, "0")[:34], "agent": agent,
                                    "item": "ACME-12", "mode": None, "project": "ACME"})
    return {"agent_id": agent_id, "agent_type": "assay:" + agent}


@pytest.fixture
def gitlab(qa_home):
    config.set_value("active_project", "ACME")
    active.remember("ACME", "gitlab", "acme/notes")


# --- the normalised copy ----------------------------------------------------------------------------------------------

def test_shell_forms_is_on_the_hook_path_python_39_and_stdlib_only():
    import ast
    from pathlib import Path

    from assay import shell_forms
    from assay.trackers import keys

    for path in (Path(shell_forms.__file__), Path(keys.__file__)):
        tree = ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))
        if path.name == "shell_forms.py":
            imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
            imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
            assert imported <= {"__future__", "re"}, imported


def test_normalise_writes_each_command_word_plainly_and_leaves_arguments_alone():
    cases = {
        '"glab" issue view 1': "glab issue view 1",
        "GLAB.EXE mr note 7 -m 'Hi THERE'": "glab mr note 7 -m 'Hi THERE'",
        "g\\lab issue close 12": "glab issue close 12",
        "gl''ab issue close 12": "glab issue close 12",
        "/opt/homebrew/bin/GLAB issue close 12": "/opt/homebrew/bin/glab issue close 12",
        "glab \\\n issue view 1": "glab  issue view 1",
        "X=1 Y='a b' GH pr create": "X=1 Y='a b' gh pr create",
        "sudo -u root env -u HOME X=1 AZ repos pr create": "sudo -u root env -u HOME X=1 az repos pr create",
        "echo 13 | xargs -n 1 GLAB issue close": "echo 13 | xargs -n 1 glab issue close",
        "echo GLAB issue close 12": "echo GLAB issue close 12",
        'echo "$(GLAB issue close 12)" && `Gh pr create`': 'echo "$(glab issue close 12)" && `gh pr create`',
        "(cd x; 'Assay' gate approve A-1 tracker_write)": "(cd x; assay gate approve A-1 tracker_write)",
        "time nohup command exec GLAB mr merge 7": "time nohup command exec glab mr merge 7",
        "if GLAB issue close 1; then echo ok; fi": "if glab issue close 1; then echo ok; fi",
        "glab issue view 12 2>&1 | GLAB mr list": "glab issue view 12 2>&1 | glab mr list",
        "Make build": "Make build",  # other programs are unquoted but keep their case
        '"python3" -c 1': "python3 -c 1",
        "gl$'a'b issue close 12": "glab issue close 12",
        "$'\\x67lab' issue close 12": "glab issue close 12",
        '$"GLAB" mr note 7': "glab mr note 7",
        "$'it\\'s' x; GLAB mr list": "it's x; glab mr list",
        "/usr/bin/env GLAB issue close 12": "/usr/bin/env glab issue close 12",
        "timeout -s KILL 30s nice -n 5 stdbuf -oL GH pr create": "timeout -s KILL 30s nice -n 5 stdbuf -oL gh pr create",
        "ionice -c 3 caffeinate -t 60 AZ repos pr create": "ionice -c 3 caffeinate -t 60 az repos pr create",
    }
    for raw, expected in cases.items():
        assert normalise(raw) == expected, raw


def test_normalise_leaves_plain_commands_unchanged():
    for cmd in ("glab issue view 12", "gh pr view 7 --json title", "az boards work-item show --id 5",
                "glab issue note 12 -m 'a; GLAB b'", 'git log --grep "glab issue close"', "assay gate approve X-1 t",
                "glab issue -m \"x\ny\" note 12", "echo 'unbalanced"):
        assert normalise(cmd) == cmd, cmd


# --- every executable form is denied where glab writes are denied -----------------------------------------------------

def test_obfuscated_glab_writes_are_denied_to_ci_the_tech_analyst_and_a_subagent(gitlab, monkeypatch):
    ta = _bind("ta1", "tech-analyst")
    for form in forms("glab"):
        for args in GLAB_WRITES:
            cmd = f"{form} {args}"
            assert not decide(bash(cmd, **ta)).allow, ("tech-analyst", cmd)
            assert not decide(bash(cmd, **SUB)).allow, ("subagent", cmd)
    monkeypatch.setenv("ASSAY_CI", "1")
    for form in forms("glab"):
        for args in GLAB_WRITES:
            assert not decide(bash(f"{form} {args}")).allow, ("ci", form, args)


def test_obfuscated_glab_issue_write_is_gated_on_its_issue_in_the_main_session(gitlab, svc, project):
    svc.open_session("ACME", KEY12, "A", "analysis")
    for form, readable in forms("glab").items():
        d = decide(bash(f"{form} issue close 12 -R acme/notes"), svc)
        assert not d.allow, form
        assert (APPROVE12 if readable else NEED_KEY) in d.message, (form, d.message)
    svc.approve_gate(KEY12, "tracker_write")
    for form, readable in forms("glab").items():
        assert decide(bash(f"{form} issue close 12 -R acme/notes"), svc).allow is readable, form


def test_obfuscated_gh_and_az_writes_are_denied_to_the_tech_analyst_and_ci(gitlab, monkeypatch):
    ta = _bind("ta2", "tech-analyst")
    commands = [f"{form} pr create --title x" for form in forms("gh")]
    commands += [f"{form} repos pr create --title x" for form in forms("az")]
    for cmd in commands:
        assert not decide(bash(cmd, **ta)).allow, cmd
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd in commands:
        assert not decide(bash(cmd)).allow, cmd


def test_obfuscated_reads_stay_allowed_for_the_tech_analyst(gitlab):
    ta = _bind("ta3", "tech-analyst")
    for cmd in ('"glab" issue view 1 -R acme/notes', "GLAB issue view 1 -R acme/notes", "glab.exe mr diff 7",
                "/opt/homebrew/bin/glab ci status", "'gh' pr view 7", "AZ repos pr show --id 3"):
        assert decide(bash(cmd, **ta)).allow, cmd


# --- plain commands: the decisions of commit 2d32ca9, unchanged ------------------------------------------------------

# command: (tech-analyst, general subagent, CI, main session), in a GitLab-tracker project with the database down
PLAIN = {
    "gh pr view 7": (True, True, True, True),
    "gh pr create --title x": (False, True, False, True),
    "gh issue list": (True, True, True, True),
    "gh api repos/a/b/issues": (False, True, False, True),
    "gh pr comment 7 -b hi": (False, True, False, True),
    "az repos pr show --id 3": (True, True, True, True),
    "az repos pr create --title x": (False, False, False, True),
    "az boards work-item show --id 5": (True, True, True, True),
    "az boards work-item update --id 5 --state Done": (False, False, False, True),
    "glab mr view 7": (True, True, True, True),
    "glab mr note 7 -m hi": (False, False, False, True),
    "glab issue view 12": (True, True, True, True),
    "glab issue close 12": (False, False, False, False),
    "glab ci status": (True, True, True, True),
    "glab api projects/acme%2Fnotes/issues/12": (False, False, False, True),
}


def test_plain_gh_az_and_glab_commands_keep_their_decisions(gitlab, monkeypatch):
    ta = _bind("ta4", "tech-analyst")
    for cmd, (want_ta, want_sub, want_ci, want_main) in PLAIN.items():
        assert decide(bash(cmd, **ta)).allow is want_ta, ("tech-analyst", cmd)
        assert decide(bash(cmd, **SUB)).allow is want_sub, ("subagent", cmd)
        assert decide(bash(cmd)).allow is want_main, ("main", cmd)
    monkeypatch.setenv("ASSAY_CI", "1")
    for cmd, (_ta, _sub, want_ci, _main) in PLAIN.items():
        assert decide(bash(cmd)).allow is want_ci, ("ci", cmd)


# command: (main session in a Jira-tracker project, in an Azure-tracker project), with the database down
PLAIN_OTHER_TRACKERS = {
    "glab issue close 12": (True, True),
    "gh pr create --title x": (True, True),
    "az boards work-item update --id 5": (True, False),
    "az boards work-item show --id 5": (True, True),
    "glab api -X POST projects/x/issues/1/notes": (True, True),
}


def test_plain_commands_keep_their_decisions_in_jira_and_azure_projects(qa_home):
    config.set_value("active_project", "ACME")
    for column, ttype in enumerate(("jira", "azure")):
        active.remember("ACME", ttype)
        for cmd, wants in PLAIN_OTHER_TRACKERS.items():
            assert decide(bash(cmd)).allow is wants[column], (ttype, cmd)


# --- long commands stay cheap -----------------------------------------------------------------------------------------

def test_long_commands_are_decided_quickly_in_a_gitlab_main_session(gitlab):
    import time

    for cmd in ("echo " + "x" * 200_000, "glab api " + "projects/" * 20000,
                "cat <<'EOF' > n.md\n" + "glab issue view 12 -R a/b and glab api x projects/a\n" * 2000 + "EOF"):
        hooks._command_forms.cache_clear()
        start = time.perf_counter()
        decide(bash(cmd))
        elapsed = time.perf_counter() - start
        assert elapsed < 0.5, (cmd[:40], elapsed)
