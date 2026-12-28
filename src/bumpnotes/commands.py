"""Run other commands for what they print."""

import math
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path


def run(
    command: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the command without input, and keep its output and exit status."""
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


def filtered(
    command: Sequence[str],
    text: str,
    env: Mapping[str, str],
    *,
    timeout: float = math.inf,
    stopped: threading.Event | None = None,
) -> str:
    """Give what the command makes of the text. It fails if the command does.

    It also fails, and ends the command, after the timeout or once it is stopped.
    """
    if stopped and stopped.is_set():
        raise subprocess.TimeoutExpired(command, timeout)
    end = time.monotonic() + timeout
    rest = text
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
    ) as process:
        try:
            while True:
                try:
                    left = min(0.1, end - time.monotonic())
                    output, _ = process.communicate(rest, timeout=left)
                    break
                except subprocess.TimeoutExpired as error:
                    if time.monotonic() >= end or (stopped and stopped.is_set()):
                        raise subprocess.TimeoutExpired(
                            command, timeout, error.output
                        ) from None
                    # It still has what it was given at first.
                    rest = ""
        except BaseException:
            process.kill()
            raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, output)
    return output


def interactive(command: Sequence[str], text: str) -> int:
    with leave_interrupts():
        return subprocess.run(command, input=text, encoding="utf-8").returncode


def attend(process: subprocess.Popen[str], text: str, look: Callable[[], None]) -> None:
    """Give the text to the process, and wait until it has ended.

    Until then, look around about once a second.
    """
    rest: str | None = text
    while True:
        look()
        try:
            process.communicate(rest, timeout=1)
        except subprocess.TimeoutExpired:
            # It goes on with the text by itself.
            rest = None
        else:
            return


def leave_interrupts() -> AbstractContextManager[None]:
    """Leave Ctrl-C to an interactive command, and outlast it."""
    # Ignoring it would pass on to the command.
    return handled(signal.SIGINT, lambda *_: None)


@contextmanager
def handled(number: signal.Signals, handler: Callable[..., None]) -> Generator[None]:
    """Handle a signal like this for a while."""
    before = signal.signal(number, handler)
    try:
        yield
    finally:
        signal.signal(number, before)


def timeout_message(command: str, seconds: int) -> str:
    return f"no answer from {command} in {seconds} seconds"


def status_message(command: str, returncode: int) -> str:
    return f"{command} had exit status {exit_status(returncode)}"


def exit_status(returncode: int) -> int:
    """Give the signal that ended a command the way a shell does."""
    return returncode if returncode >= 0 else 128 - returncode
