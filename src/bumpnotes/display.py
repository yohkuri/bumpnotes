"""Show text that other people wrote."""

import os
import re
import subprocess
import sys
from collections.abc import Sequence

from bumpnotes import commands

# Not every command needs these.
lazy from bumpnotes import layout, picker

# Ctrl-C ends it (-K), as it does elsewhere. A short text stays open too, and no line
# is cut off, even if a lesskey file, which comes before LESS, says something else. It
# does not wait for a key when it does not know the terminal (-d).
_LESS = ["/usr/bin/less", "-R", "-K", "-d", "-+E", "-+S", "-+N"]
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


# A heading, and the Markdown below it as it was written, or nothing.
type Block = tuple[str, str]


def clean(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", text)
    return _CONTROL.sub("", _ESCAPE_SEQUENCE.sub("", text))


def one_line(text: str) -> str:
    """Clean what has to stay on one line, and within one field of a row."""
    return " ".join(clean(text).split())


def show(blocks: Sequence[Block]) -> int:
    """Print the blocks, laid out if somebody looks at them. Give the exit status.

    On a terminal, a longer text opens in a pager. The picker always needs one for the
    full text, because it covers what was only printed.
    """
    blocks = [(clean(heading), text) for heading, text in blocks]
    terminal = sys.stdout.isatty()
    in_picker = picker.current_position() is not None
    if terminal or in_picker:
        text = layout.lay_out(blocks, _width(terminal))
    else:
        parts = (
            "\n".join(filter(None, (heading, clean(text)))) for heading, text in blocks
        )
        text = "\n\n".join(parts) + "\n"
    if terminal:
        return _page(text, always=in_picker)
    print(text, end="")
    return 0


def _width(terminal: bool) -> int:
    if terminal:
        width = os.get_terminal_size(sys.stdout.fileno()).columns
    else:
        # In the preview of fzf.
        width = int(os.environ.get("FZF_PREVIEW_COLUMNS") or 0)
    return width or 80


def _page(text: str, *, always: bool) -> int:
    """Show the text in less, until the user leaves it or closes the terminal.

    Unless it is always needed, less only prints what fits on the terminal.
    """
    command = [*_LESS, "-+F" if always else "-F"]
    with (
        commands.leave_interrupts(),
        subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            env=_less_environment(),
            encoding="utf-8",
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


def _less_environment() -> dict[str, str]:
    """Give the environment for less.

    Of what the user has set, only the mouse, the keys, and what less may do and store
    apply. The rest could show something else than the text, or close the pager at once.
    """
    mouse = " ".join(filter(None, _LESS_OPTION.findall(os.environ.get("LESS", ""))))
    env = {"LESS": mouse, "LESSCHARSET": "utf-8"}
    kept = ("LESSKEY", "LESSHIST", "LESSSECURE")
    return {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("LESS") or name.startswith(kept)
    } | env
