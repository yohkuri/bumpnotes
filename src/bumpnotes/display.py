"""Show text that other people wrote."""

import re
import shutil
import subprocess
import sys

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
    """Print Markdown, in a pager and with colors if bat is there.

    Give the exit status.
    """
    text = clean(text)
    if sys.stdout.isatty() and shutil.which("bat"):
        command = ["bat", "--language=markdown", "--style=plain"]
        return subprocess.run(command, input=text, encoding="utf-8").returncode
    print(text)
    return 0
