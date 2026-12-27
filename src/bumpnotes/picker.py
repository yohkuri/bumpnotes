"""Let the user pick an update with fzf, and read about it there."""

import os
import re
import shlex
import signal
import subprocess
import sys

from bumpnotes import commands, settings

# Set for the commands that run inside, to the position of the history that is shown.
_POSITION = "BUMPNOTES_IN_PICKER"

_KEYS = "enter: read, ctrl-o: open in the browser, esc: quit"
# Not whatever python is on PATH. Its path is in a variable, because fzf would
# replace what looks like a field in it. Nothing is imported from the current
# directory (-I).
_PYTHON = "BUMPNOTES_PYTHON"
_COMMAND = f'"${_PYTHON}" -I -m bumpnotes'
# The notes of the update before would stay until there is something else to show.
_PREVIEW = (
    f"echo 'fetching ...'; notes=$({_COMMAND} fetch {{1}} 2>&1); "
    "printf '\\033[2J%s\\n' \"$notes\""
)
# The preview can have failed where this succeeds.
_READ = f"execute({_COMMAND} fetch {{1}})+refresh-preview"
# fzf waits for this. In the background, it would end it when the user leaves. What
# went wrong is below the keys until the next time, and short enough to leave those
# and the name visible. Without a match, there is no number.
_OPEN = (
    f"transform:echo 'change-header:{_KEYS}'; [ {{1}} ] || exit 0; "
    f"{_COMMAND} open {{1}} 2>&1 | /usr/bin/fold -s -w 40 | /usr/bin/head -n 4"
)

_OPTIONS = [
    "--with-shell=/bin/sh -c",
    "--delimiter=\t",
    "--with-nth=2..",
    # Of equally good matches, the latest comes first.
    "--tiebreak=index",
    f"--preview={_PREVIEW}",
    # The limit is on the width of the preview, not on that of the terminal.
    "--preview-window=right,60%,wrap,<80(down,65%,wrap)",
    f"--bind=enter:{_READ}",
    f"--bind=double-click:{_READ}",
    f"--bind=ctrl-o:{_OPEN}",
    f"--header={_KEYS}",
]

# What comes after these options of fzf is text.
_TEXTS = re.compile(
    r"-[dfq]|--(?!no-)(?:delimiter|ellipsis|filter|footer|ghost|gutter|gutter-raw|header"
    r"|marker|marker-multi-line|pointer|prompt|query|separator|.*label|.*wrap-sign)"
)


def current_position() -> str | None:
    """Give the position that browse was given, in a command that it runs."""
    return os.environ.get(_POSITION) or None


def browse(rows: list[str], position: str) -> int:
    """Show the rows, the first one next to the prompt. Give the exit status.

    Each row starts with the number of its update and a tab. fzf leaves both out,
    and the number is all that the commands get from a row. The position tells
    them which history the numbers are from.
    """
    colors = []
    for options in (
        settings.read(os.environ.get("FZF_DEFAULT_OPTS_FILE")),
        os.environ.get("FZF_DEFAULT_OPTS", ""),
    ):
        colors += settings.only(
            ["--color"], options, flags=["--no-color"], texts=_TEXTS
        )
    env = os.environ | {
        "FZF_DEFAULT_OPTS_FILE": "",
        "FZF_DEFAULT_OPTS": shlex.join(colors),
        _POSITION: position,
        _PYTHON: sys.executable,
    }
    # Ctrl-C is for fzf, or the pager in it. fzf would stay behind, stopped, if this
    # ended before fzf has given the terminal back.
    told = []

    def pass_on() -> None:
        # Not in the handler: fzf can just have ended then, and its number can already
        # stand for another process.
        if told:
            told.clear()
            fzf.send_signal(signal.SIGHUP)

    with (
        commands.leave_interrupts(),
        # That the terminal closes can reach only this process.
        commands.handled(signal.SIGHUP, lambda *_: told.append(True)),
        subprocess.Popen(
            ["fzf", *_OPTIONS], stdin=subprocess.PIPE, env=env, encoding="utf-8"
        ) as fzf,
    ):
        commands.attend(fzf, "\n".join(rows), pass_on)
    # Esc and Ctrl-C are the usual ways to leave.
    return 0 if fzf.returncode == 130 else commands.exit_status(fzf.returncode)
