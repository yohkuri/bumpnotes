"""Find the directories that bumpnotes keeps its files in."""

import os
from pathlib import Path


def base(variable: str, default: str) -> Path:
    """Give the directory that the variable names.

    The default goes from the home directory.
    """
    return Path(os.environ.get(variable) or Path.home() / default)


def directory(variable: str, default: str) -> Path:
    """Give the one of bumpnotes below that."""
    return base(variable, default) / "bumpnotes"
