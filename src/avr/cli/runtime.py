"""Windows-compatible shutdown, output, and process-level execution locks."""

import asyncio
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from avr.domain.errors import AvrError


@contextmanager
def execution_lock(database_path: Path) -> Iterator[None]:
    """Allow one voter per database across Windows and POSIX processes."""
    try:
        with FileLock(str(database_path) + ".runner.lock", timeout=0):
            yield
    except Timeout:
        raise AvrError("another voter is running for this database") from None


@contextmanager
def shutdown_signals(stop: asyncio.Event) -> Iterator[None]:
    """Use signal.signal, also supported by Windows' Proactor event loop."""
    previous: dict[signal.Signals, Any] = {}
    loop = asyncio.get_running_loop()

    def request_stop(signum: int, frame: object) -> None:
        loop.call_soon_threadsafe(stop.set)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, request_stop)
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
