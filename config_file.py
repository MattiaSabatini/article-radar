"""Publish complete settings files on Windows and Linux."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import contextmanager, nullcontext, suppress
from pathlib import Path

# The web server and background jobs may save settings from different threads.
lock = threading.RLock()


def read(path: Path) -> dict:
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(settings, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return settings


@contextmanager
def _staged(path: Path, content: bytes):
    """Write beside the destination so replacement never crosses filesystems."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False)
    temp = Path(f.name)
    try:
        with f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        yield temp  # Windows requires the file to be closed before replacement.
    finally:
        temp.unlink(missing_ok=True)


def _publish(temp: Path, path: Path) -> None:
    os.replace(temp, path)
    if os.name == "posix":
        # Also persist the directory entry where directory syncing is supported.
        with suppress(OSError):
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)


def replace(path: Path, content: bytes, *, expected: bytes | None = None) -> None:
    path = path.resolve()  # preserve symlinks to hand-maintained files
    with lock, _staged(path, content) as temp:
        # A spreadsheet editor doesn't participate in the app's journal lock.
        if expected is not None and path.read_bytes() != expected:
            return
        _publish(temp, path)


def write(path: Path, settings: dict, journals: tuple[Path, bytes] | None = None) -> None:
    """Stage both files before publishing either. Each replacement is atomic."""
    content = json.dumps(settings, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if journals is None:
        replace(path, content)
        return

    path = path.resolve()
    csv_path, csv_content = journals
    csv_path = csv_path.resolve()
    if csv_path == path:
        raise ValueError("Settings files must have distinct paths.")
    with lock, _staged(path, content) as pending:
        previous = csv_path.read_bytes() if csv_path.exists() else None
        if previous == csv_content:
            _publish(pending, path)
            return
        # Prepare the rollback copy before publishing so recovery needs no extra disk space.
        rollback = _staged(csv_path, previous) if previous is not None else nullcontext()
        with rollback as original:
            replace(csv_path, csv_content)
            try:
                _publish(pending, path)
            except BaseException:
                # Reverse the CSV update on a failed second rename. Respect external edits.
                if csv_path.exists() and csv_path.read_bytes() == csv_content:
                    if original is None:
                        csv_path.unlink()
                    else:
                        _publish(original, csv_path)
                raise
