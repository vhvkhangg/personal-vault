"""Hold back work that a write would start on another thread.

Database connections belong to a thread: while a restore writes to its copy, a new thread
would open the live database instead. Work held back is not queued; whoever holds it back
knows who does it later.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_is_held = ContextVar("background_work_held", default=False)


@contextmanager
def hold_background_work() -> Iterator[None]:
    token = _is_held.set(True)
    try:
        yield
    finally:
        _is_held.reset(token)


def is_background_work_held() -> bool:
    return _is_held.get()
