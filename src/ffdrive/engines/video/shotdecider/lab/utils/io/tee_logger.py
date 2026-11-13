"""Dual-stream console output interceptor (`stdout` + `stderr` -> terminal + `console_output.txt`)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TextIO


class _TeeStream:
    """Forwards writes to both the active terminal stream and a persistent UTF-8 log file."""

    def __init__(self, primary: TextIO, log_file: TextIO) -> None:
        self._primary = primary
        self._log_file = log_file

    def write(self, data: str) -> int:
        written = self._primary.write(data)
        self._log_file.write(data)
        if "\n" in data:
            self._log_file.flush()
        return written

    def flush(self) -> None:
        self._primary.flush()
        self._log_file.flush()

    def __getattr__(self, name: str):
        return getattr(self._primary, name)


@contextmanager
def capture_console_output(log_path: Path) -> Iterator[Path]:
    """Mirror all `print()` and standard error output into `log_path` while preserving live console display."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    orig_out, orig_err = sys.stdout, sys.stderr

    with log_path.open("a", encoding="utf-8", errors="replace") as log_f:
        header = f"=== Console Capture Started: {datetime.now().isoformat(timespec='seconds')} ===\n"
        log_f.write(header)
        log_f.flush()

        sys.stdout = _TeeStream(orig_out, log_f)  # type: ignore[assignment]
        sys.stderr = _TeeStream(orig_err, log_f)  # type: ignore[assignment]
        try:
            yield log_path
        finally:
            footer = f"\n=== Console Capture Finished: {datetime.now().isoformat(timespec='seconds')} ===\n"
            log_f.write(footer)
            log_f.flush()
            sys.stdout = orig_out
            sys.stderr = orig_err