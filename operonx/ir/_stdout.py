"""Keep stdout for the one JSON document a command prints.

``operonx extract`` and ``operonx edit`` build the project's graphs, and a project
may print or log while they are built (operonx's LOGGER writes warnings to
stdout). A reader parses stdout as JSON, so while the project's code runs, fd 1
points at stderr; the document is written to the saved stdout afterwards.
"""

from __future__ import annotations

import contextlib
import os
import sys
from typing import IO, Iterator

__all__ = ["reserved_stdout"]


@contextlib.contextmanager
def reserved_stdout() -> Iterator[IO[str]]:
    """Inside the block, fd 1 and ``sys.stdout`` go to stderr; the stream yielded
    writes to the real stdout (UTF-8, whatever the console's code page)."""
    sys.stdout.flush()
    saved = os.dup(1)
    real = sys.stdout
    out = os.fdopen(os.dup(saved), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        yield out
    finally:
        try:
            out.flush()
        finally:
            out.close()
            sys.stderr.flush()
            sys.stdout = real
            os.dup2(saved, 1)
            os.close(saved)
