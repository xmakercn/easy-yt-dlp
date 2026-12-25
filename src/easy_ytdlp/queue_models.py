"""Data models and yt-dlp output parser for the download queue."""
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
import re
import time

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mK]")
_STD_PROG_RE = re.compile(
    r"\[download\]\s+(\d+(?:\.\d+)?)%(?:.*?at\s+(\S+))?(?:.*?ETA\s+(\S+))?"
)
_ITEM_RE = re.compile(r"\[download\]\s+Downloading\s+(?:item|video)\s+(\d+)\s+of\s+(\d+)")
_PLAYLIST_TITLE_RE = re.compile(r"\[download\]\s+Downloading playlist:\s+(.+)")
_DEST_RE = re.compile(r"\[download\]\s+Destination:\s+(.+)")
_ALREADY_RE = re.compile(r"\[download\]\s+(.+?)\s+has already been downloaded")
_ERROR_RE = re.compile(r"ERROR:\s*(.+)")
_FMT_SUFFIX_RE = re.compile(r"\.f\d+$")
_IGNORED_TOKENS = {"", "NA", "N/A", "Unknown", "unknown", "None"}


class TaskStatus(str, Enum):
    PREFETCHING = "prefetching"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"


class TaskKind(str, Enum):
    SINGLE = "single"
    PLAYLIST = "playlist"
    PLAYLIST_RANGE = "playlist_range"
    PLAYLIST_ITEMS = "playlist_items"


@dataclass
class DownloadTask:
    id: int
    url: str
    kind: TaskKind
    keep_audio: bool = False
    start_index: int | None = None
    end_index: int | None = None
    items_spec: str | None = None
    profile_id: str | None = None
    output_root: str | None = None
    title: str = ""
    title_resolved: bool = False
    current_file_title: str = ""
    status: TaskStatus = TaskStatus.QUEUED
    progress_percent: float = 0.0
    speed: str = ""
    eta: str = ""
    stage: str = ""
    current_item: str = ""
    error_message: str = ""
    created_at: float = field(default_factory=time.time)

    @property
    def display_name(self) -> str:
        if self.title:
            return self.title
        if len(self.url) <= 52:
            return self.url
        return self.url[:49] + "..."

    @property
    def active_file_name(self) -> str:
        if self.kind != TaskKind.SINGLE:
            return self.current_file_title or self.display_name
        return self.display_name

    def clone(self) -> "DownloadTask":
        return replace(self)


@dataclass
class QueueSummary:
    total: int
    completed: int
    downloading: int
    prefetching: int
    queued: int
    paused: int
    stopped: int
    failed: int
    active_task: DownloadTask | None


def is_runnable_status(status: TaskStatus) -> bool:
    return status in (TaskStatus.QUEUED, TaskStatus.PREFETCHING)


def is_unfinished_status(status: TaskStatus) -> bool:
    return status in (TaskStatus.DOWNLOADING, TaskStatus.PREFETCHING, TaskStatus.QUEUED)


def build_queue_summary(tasks: list[DownloadTask]) -> QueueSummary:
    counts = {s: 0 for s in TaskStatus}
    active: DownloadTask | None = None
    for task in tasks:
        counts[task.status] += 1
        if task.status == TaskStatus.DOWNLOADING:
            active = task.clone()
    return QueueSummary(
        total=len(tasks),
        completed=counts[TaskStatus.COMPLETED],
        downloading=counts[TaskStatus.DOWNLOADING],
        prefetching=counts[TaskStatus.PREFETCHING],
        queued=counts[TaskStatus.QUEUED],
        paused=counts[TaskStatus.PAUSED],
        stopped=counts[TaskStatus.STOPPED],
        failed=counts[TaskStatus.FAILED],
        active_task=active,
    )


def _clean_field(value: str) -> str:
    cleaned = value.strip()
    return "" if cleaned in _IGNORED_TOKENS else cleaned


def _parse_percent(raw: str) -> float | None:
    cleaned = _clean_field(raw).rstrip("%").strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return max(0.0, min(100.0, value))


def _stem_without_format(path_str: str) -> str:
    stem = Path(path_str.strip()).stem
    return _FMT_SUFFIX_RE.sub("", stem).strip()


def _parse_custom_progress(line: str) -> dict:
    parts = line.split("|", 4)
    result: dict = {"stage": "downloading"}
    if len(parts) >= 2:
        pct = _parse_percent(parts[1])
        if pct is not None:
            result["percent"] = pct
    if len(parts) >= 3:
        speed = _clean_field(parts[2])
        if speed:
            result["speed"] = speed
    if len(parts) >= 4:
        eta = _clean_field(parts[3])
        if eta:
            result["eta"] = eta
    if len(parts) >= 5:
        title = _clean_field(parts[4])
        if title:
            result["title"] = title
    return result


def _parse_custom_postprocess(line: str) -> dict:
    parts = line.split("|", 2)
    result: dict = {"stage": "postprocessing", "percent": 100.0}
    if len(parts) >= 3:
        title = _clean_field(parts[2])
        if title:
            result["title"] = title
    return result


def parse_ytdlp_line(raw_line: str) -> dict:
    """Parse one stdout line from yt-dlp into structured progress/title metadata."""
    line = _ANSI_RE.sub("", raw_line).strip()
    if not line:
        return {}
    if line.startswith("__EASY_PROG__|"):
        return _parse_custom_progress(line)
    if line.startswith("__EASY_POST__|"):
        return _parse_custom_postprocess(line)

    m = _STD_PROG_RE.search(line)
    if m:
        result: dict = {"stage": "downloading"}
        pct = _parse_percent(m.group(1))
        if pct is not None:
            result["percent"] = pct
        if m.group(2) and _clean_field(m.group(2)):
            result["speed"] = _clean_field(m.group(2))
        if m.group(3) and _clean_field(m.group(3)):
            result["eta"] = _clean_field(m.group(3))
        return result

    m = _ITEM_RE.search(line)
    if m:
        return {"current_item": f"{m.group(1)}/{m.group(2)}"}
    m = _PLAYLIST_TITLE_RE.search(line)
    if m:
        return {"playlist_title": m.group(1).strip()}
    m = _DEST_RE.search(line)
    if m:
        title = _stem_without_format(m.group(1))
        return {"title": title} if title else {}
    m = _ALREADY_RE.search(line)
    if m:
        title = _stem_without_format(m.group(1))
        out: dict = {"already_downloaded": True, "percent": 100.0}
        if title:
            out["title"] = title
        return out
    m = _ERROR_RE.search(line)
    if m:
        return {"error": m.group(1).strip()}
    return {}
