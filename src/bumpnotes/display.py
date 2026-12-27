"""Show text that other people wrote."""

import os
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from bumpnotes import commands, paths

# Only the picker needs these.
lazy from bumpnotes import picker, settings

_BAT = ["bat", "--language=markdown", "--style=plain"]
# Ctrl-C ends it (-K), as it does elsewhere. A short text stays open too, and no line
# is cut off, even if a lesskey file, which comes before LESS, says something else.
_LESS = ["/usr/bin/less", "-R", "-K", "-+F", "-+E", "-+S"]
# Reads the options from left to right, and keeps those for the mouse. In capitals,
# the wheel goes the other way. Names can be cut short.
_LESS_OPTION = re.compile(
    r"(--(?:mou(?:se?)?|MOU(?:SE?)?)(?![\w-])"
    r"|--wheel-l(?:i(?:n(?:es?)?)?)?[ =]*[0-9]+)"
    # A prompt, a pattern or a name can hold anything, up to a "$".
    r"|(?:--(?:pr|pat)[a-z]*|[pPkoOtT+])(?:\\.|[^$\\])*"
    r"|--[\w-]+(?:=[^\s$]*)?|D[^\s$]*|."
)

_ESCAPE_SEQUENCE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # colors and cursor movements
    r"|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)?"  # window titles and links
)
# Everything that controls the terminal, except tabs and line ends, and what
# changes the direction of the text. Joiners stay, because emoji need them.
# Half a surrogate pair cannot be printed.
_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
    r"\ud800-\udfff]"
)


def clean(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", text)
    return _CONTROL.sub("", _ESCAPE_SEQUENCE.sub("", text))


def show(text: str) -> int:
    """Print Markdown, with colors if bat is there. Give the exit status.

    On a terminal, bat opens a pager for a longer text. The picker always needs one
    for the full text, because it covers what was only printed.
    """
    text = clean(text) + "\n"
    terminal = sys.stdout.isatty()
    if picker.current_position() is not None:
        env = _picker_environment()
        text = _colored(text, env)
        if terminal:
            return _page(text, env)
    elif terminal and shutil.which("bat"):
        with suppress(OSError):
            # All lines, whatever the user has set. The rest of that applies.
            status = commands.interactive([*_BAT, "--line-range=1:"], text)
            if status in (0, -signal.SIGINT):
                return commands.exit_status(status)
        # Something is wrong with bat.
    print(text, end="")
    return 0


def _colored(text: str, env: Mapping[str, str]) -> str:
    """Give the text with the colors of bat, or as it is if that fails."""
    command = [*_BAT, "--no-config", "--paging=never", "--color=always"]
    with suppress(OSError):
        bat = subprocess.run(
            command,
            input=text,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
        )
        if bat.returncode == 0:
            return bat.stdout
    return text


def _page(text: str, env: Mapping[str, str]) -> int:
    """Show the text in less, until the user leaves it or closes the terminal."""
    with (
        commands.leave_interrupts(),
        subprocess.Popen(
            _LESS, stdin=subprocess.PIPE, env=env, encoding="utf-8"
        ) as less,
    ):
        try:
            # If the terminal was closed before less has opened it, less would wait for
            # a key that never comes.
            commands.attend(less, text, _check_terminal)
        except OSError:
            less.kill()
            raise
        return commands.exit_status(less.returncode)


def _check_terminal() -> None:
    """Fail once the terminal was closed."""
    os.write(sys.stdout.fileno(), b"")


def _picker_environment() -> dict[str, str]:
    """Give the environment for bat and less in the picker.

    Of what the user has set, only the theme and the mouse apply. The rest could
    show something else than the text, or close the pager at once.
    """
    config = os.environ.get("BAT_CONFIG_DIR")
    config = config or paths.base("XDG_CONFIG_HOME", ".config") / "bat"
    path = os.environ.get("BAT_CONFIG_PATH") or Path(config) / "config"
    # As for bat itself, this takes the place of the file.
    options = os.environ.get("BAT_OPTS")
    if options is None:
        options = settings.read(path)
    env = {}
    for option in settings.only(["--theme", "--theme-dark", "--theme-light"], options):
        name, _, value = option.removeprefix("--").partition("=")
        env[f"BAT_{name.upper().replace('-', '_')}"] = value
    for name, value in os.environ.items():
        # The themes of the user are in the cache of bat.
        if not name.startswith("BAT_") or name.startswith(("BAT_THEME", "BAT_CACHE")):
            env[name] = value
    mouse = " ".join(filter(None, _LESS_OPTION.findall(os.environ.get("LESS", ""))))
    env.update(LESS=mouse, LESSOPEN="", LESSCLOSE="")
    return env
