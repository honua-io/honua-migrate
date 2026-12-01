"""Collect local elapsed times for completed and interrupted migration steps."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic


@contextmanager
def timed(seconds: dict[str, float], step: str) -> Iterator[None]:
    start = monotonic()
    try:
        yield
    finally:
        seconds[step] = round(monotonic() - start, 3)
