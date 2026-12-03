"""File helpers shared by the jobs that write media files."""

import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

GIB = 1024**3


def require_free_space(folder: Path, needed_bytes: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < needed_bytes:
        sys.exit(f"Only {free / GIB:.1f} GB free in {folder}, {needed_bytes / GIB:.1f} GB needed.")


@contextmanager
def write_atomically(dest: Path) -> Iterator[Path]:
    """Yield `<dest>.part` to write to. It becomes `dest` only if the block succeeds, and is deleted otherwise."""
    partial = dest.with_name(f"{dest.name}.part")
    try:
        yield partial
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)
