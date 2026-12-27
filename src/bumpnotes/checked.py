"""Keep JSON in a form that shows when it was damaged."""

import json
from hashlib import sha256
from typing import Any

_LENGTH = len(b'{"sha256": "", "content": ') + 64


class DamagedError(Exception):
    """This is not what was written."""


def dump(content: Any) -> bytes:
    return _wrap(json.dumps(content, indent=1).encode())


def load(data: bytes) -> Any:
    content = data[_LENGTH:-2]
    if data != _wrap(content):
        raise DamagedError
    return json.loads(content)


def _wrap(content: bytes) -> bytes:
    digest = sha256(content).hexdigest().encode()
    return b'{"sha256": "%s", "content": %s}\n' % (digest, content)
