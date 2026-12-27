"""Take over what the user has set for other commands."""

import re
import shlex
from collections.abc import Collection
from itertools import pairwise
from pathlib import Path

# A comment starts at the start of a word only: "#" also starts a color. The last part
# is for a quote that is not closed.
_WORD = re.compile(r"""#.*|(?:[^\s'"\\]|\\.|'[^']*'|"(?:\\.|[^"\\])*")+|\S""")


def read(path: str | Path | None) -> str:
    """Give the text of a file with options, or nothing without one."""
    try:
        text = Path(path).read_text(encoding="utf-8") if path else ""
    except OSError, ValueError:
        return ""
    # It could not be passed on.
    return "" if "\0" in text else text


def only(
    names: Collection[str],
    options: str,
    *,
    flags: Collection[str] = (),
    texts: re.Pattern[str] | None = None,
) -> list[str]:
    """Give the options with these names, each together with its value.

    Any other one could change what the command does, and not only how it looks.
    There are none if the command could not read them either. The flags are options
    without a value. What comes after the names that match texts is not an option,
    even if it looks like one.
    """
    try:
        words = [
            "".join(shlex.split(word))
            for word in _WORD.findall(options)
            if not word.startswith("#")
        ]
    except ValueError:
        return []
    words.append("-")
    chosen = []
    is_text = False
    for word, after in pairwise(words):
        name, equals, _ = word.partition("=")
        if is_text:
            is_text = False
        elif word in flags:
            chosen.append(word)
        elif name in names:
            has_value = equals or after.startswith("-")
            chosen.append(word if has_value else f"{word}={after}")
        elif texts and not equals:
            is_text = texts.fullmatch(name) is not None
    return chosen
