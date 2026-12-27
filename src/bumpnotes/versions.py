"""Put version strings in order."""

import re

PRERELEASES = (
    "alpha beta canary dev eap milestone next nightly preview pre rc snapshot".split()
)
# The last group is the digit that follows a word directly, if there is one.
_PART = re.compile(r"([0-9]+)|([a-z]+)(?=([0-9])?)")

type Key = tuple[tuple[int, int, str], ...]


def sort_key(version: str) -> Key:
    """Order versions with digits and letters split apart.

    3.10 follows 3.9 and 3.8a follows 3.8, but 3.8-beta and 3.8b1 come before
    3.8.
    """
    parts = []
    for number, word, digit in _PART.findall(without_v(version.lower())):
        if number:
            digits = number.lstrip("0")
            parts.append((3, len(digits), digits))
        elif word in PRERELEASES or (word in ("a", "b") and digit):
            parts.append((0, 0, word))
        else:
            parts.append((2, 0, word))
    # The end sorts after a prerelease and before anything else.
    return (*parts, (1, 0, ""))


def is_prerelease(key: Key) -> bool:
    return any(kind == 0 for kind, _, _ in key)


def without_v(version: str) -> str:
    return re.sub(r"^v(?=[0-9])", "", version)


def without_revision(name: str, version: str) -> str:
    """Leave out the revision that Homebrew appends to the version of a formula."""
    if name.startswith("formula:"):
        return re.sub(r"_[0-9]+$", "", version)
    return version
