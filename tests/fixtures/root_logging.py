"""Keep a script's logging setup out of the next test."""

from collections.abc import Generator
from contextlib import contextmanager
import logging


@contextmanager
def root_logging_unchanged() -> Generator[None]:
    """Undo ``setup_script_logger``, which binds the root logger to this test's stderr."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
