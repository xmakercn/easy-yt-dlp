"""Flicker-free ANSI in-place live progress updater using Python stdlib only."""
import os
import re
import shutil
import sys
import threading
import unicodedata
from typing import Any, Callable

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def display_width(text: str) -> int:
    """Return terminal column width of text after stripping ANSI escape codes."""
    plain = _ANSI_RE.sub("", text)
    width = 0
    for ch in plain:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def truncate_display(text: str, max_cols: int) -> str:
    """Truncate plain text to fit within max_cols terminal display columns."""
    if max_cols <= 0:
        return ""
    if display_width(text) <= max_cols:
        return text
    if max_cols < 4:
        return _take_columns(text, max_cols)
    return _take_columns(text, max_cols - 3) + "..."


def _take_columns(text: str, budget: int) -> str:
    out: list[str] = []
    used = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out)


def visual_row_count(text: str, cols: int) -> int:
    """Return how many terminal rows a single printed line occupies."""
    width = display_width(text)
    if width == 0:
        return 1
    safe_cols = max(1, cols)
    return (width - 1) // safe_cols + 1


def get_terminal_size() -> tuple[int, int]:
    """Return current terminal size as (cols, rows)."""
    size = shutil.get_terminal_size((80, 24))
    return size.columns, size.lines


def print_tracked_lines(lines: list[str], start_row: int) -> int:
    """Print lines and return the next 1-based terminal row index."""
    cols, _ = get_terminal_size()
    row = start_row
    for line in lines:
        print(line)
        row += visual_row_count(line, cols)
    return row


def is_live_tty(stream: Any = None) -> bool:
    """Return True when stdout/stdin support VT in-place cursor updates."""
    out = stream if stream is not None else sys.stdout
    if out is None or sys.stdin is None:
        return False
    if os.environ.get("TERM", "").lower() == "dumb":
        return False
    try:
        return bool(out.isatty() and sys.stdin.isatty())
    except Exception:
        return False


class LiveRegionUpdater:
    """Background thread that updates changed terminal rows via ANSI escapes."""

    def __init__(
        self,
        get_rows: Callable[[int], list[tuple[int, str]]],
        total_lines: int,
        interval: float = 0.3,
        stream: Any = None,
        force_tty: bool = False,
    ) -> None:
        self._get_rows = get_rows
        self._total_lines = total_lines
        self._interval = interval
        self._stream = stream if stream is not None else sys.stdout
        self._enabled = force_tty or is_live_tty(self._stream)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_rendered: dict[int, str] = {}

    def __enter__(self) -> "LiveRegionUpdater":
        if not self._enabled:
            return self
        try:
            cols, _ = get_terminal_size()
            self._last_rendered = dict(self._get_rows(cols))
        except Exception:
            self._last_rendered = {}
        self._thread = threading.Thread(
            target=self._loop,
            name="easy-ytdlp-live-display",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._render_diff()
            except Exception:
                pass

    def _render_diff(self) -> None:
        cols, term_height = get_terminal_size()
        scroll = max(0, self._total_lines - term_height)
        updates: list[str] = []
        for row, text in self._get_rows(cols):
            if self._last_rendered.get(row) == text:
                continue
            self._last_rendered[row] = text
            visual_row = row - scroll
            if 1 <= visual_row <= term_height:
                updates.append(f"\033[{visual_row};1H\033[2K{text}")
        if not updates:
            return
        payload = "\033[?25l\0337" + "".join(updates) + "\0338\033[?25h"
        self._stream.write(payload)
        self._stream.flush()


def prompt_with_live_updates(
    prompt_text: str,
    get_rows: Callable[[int], list[tuple[int, str]]],
    total_lines: int,
    interval: float = 0.3,
) -> str:
    """Display prompt and wait on native input() while updating progress in place."""
    if not is_live_tty():
        return input(prompt_text)
    sys.stdout.write(prompt_text)
    sys.stdout.flush()
    with LiveRegionUpdater(
        get_rows=get_rows,
        total_lines=total_lines,
        interval=interval,
    ):
        return input("")
