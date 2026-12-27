"""Run other commands for what they print."""

import subprocess
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import Event

# Every command imports this module, but not every one uses threads.
lazy from concurrent.futures import ThreadPoolExecutor

_interrupted = Event()


@contextmanager
def pool(workers: int | None = None) -> Generator[ThreadPoolExecutor]:
    """Give threads that run no further command after Ctrl-C.

    Only the main thread hears of it, and has to wait for the others.
    """
    with ThreadPoolExecutor(workers) as pool:
        try:
            yield pool
            pool.shutdown()
        except KeyboardInterrupt:
            _interrupted.set()
            raise


def run(
    command: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the command without input, and keep its output and exit status."""
    if _interrupted.is_set():
        raise KeyboardInterrupt
    return subprocess.run(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
