"""The last Assay release: every session starts with a notice that Assay is now Evisay and how to move over."""
from pathlib import Path

from assay import hooks

NOTICE = ("Assay is now Evisay. Your data stays where it is. To move: /plugin marketplace add evisay/evisay, then "
          "/plugin install evisay@evisay, then /plugin uninstall assay@assay. "
          "Details: https://github.com/evisay/evisay/blob/main/docs/migrating-to-evisay.md")
README = Path(__file__).resolve().parents[2] / "README.md"


def test_the_notice_is_the_exact_text():
    assert hooks.MOVED_NOTICE == NOTICE


def test_every_session_start_names_the_move(monkeypatch):
    for inner in ("", "Assay: project ACME, browser driver cli, database ok (local)"):
        monkeypatch.setattr(hooks, "_session_start", lambda env=None, text=inner: text)
        out = hooks.session_start(env={})
        assert out.startswith(NOTICE)
        assert out == NOTICE + ("\n" + inner if inner else "")  # nothing else changes


def test_the_hook_prints_the_notice_even_when_the_start_fails(monkeypatch):
    def broken(env=None):
        raise RuntimeError("database down")

    monkeypatch.setattr(hooks, "_session_start", broken)
    assert hooks.session_start(env={}) .startswith(NOTICE)


def test_readme_opens_with_the_notice():
    paragraphs = README.read_text(encoding="utf-8").split("\n\n")
    assert NOTICE in paragraphs[1]


class _Tty:
    def __init__(self, tty):
        self.tty, self.text = tty, ""

    def isatty(self):
        return self.tty

    def write(self, s):
        self.text += s

    def flush(self):
        pass


def test_the_command_in_a_terminal_names_the_move(monkeypatch, capsys):
    from assay import cli

    err = _Tty(True)
    monkeypatch.setattr(cli.sys, "stderr", err)
    cli.main(["--help-json"])
    assert NOTICE in err.text
    assert '"ok": true' in capsys.readouterr().out  # the command's own output is unchanged


def test_hooks_and_scripts_get_no_notice_from_the_command(monkeypatch):
    from assay import cli

    for tty, argv in ((False, ["--help-json"]), (True, ["hook", "nothing"])):
        err = _Tty(tty)
        monkeypatch.setattr(cli.sys, "stderr", err)
        cli.main(argv)
        assert NOTICE not in err.text, argv
