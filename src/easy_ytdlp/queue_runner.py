"""Subprocess runner and output/state helpers for the download queue."""
import re
import subprocess
import threading
from typing import Any, Callable

from .queue_models import DownloadTask, TaskKind, TaskStatus, parse_ytdlp_line

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mK]")
_INVALID_TITLES = {"", "NA", "N/A", "Unknown", "None"}


def wait_process_quietly(proc: subprocess.Popen) -> int:
    try:
        rc = proc.wait(timeout=3.0)
        return 0 if rc is None else int(rc)
    except Exception:
        return -1


def read_prefetch_title(proc: subprocess.Popen) -> str:
    if proc.stdout is None:
        return ""
    for raw_line in proc.stdout:
        line = _ANSI_RE.sub("", raw_line).strip()
        if not line or line in _INVALID_TITLES:
            continue
        if line.startswith(("ERROR:", "WARNING:")):
            continue
        return line
    return ""


def apply_parsed_output(task: DownloadTask, parsed: dict) -> None:
    """Mutate a DownloadTask from parsed yt-dlp output (caller must hold lock)."""
    if "percent" in parsed:
        task.progress_percent = parsed["percent"]
    if "speed" in parsed:
        task.speed = parsed["speed"]
    if "eta" in parsed:
        task.eta = parsed["eta"]
    if "stage" in parsed:
        task.stage = parsed["stage"]
    if "current_item" in parsed:
        task.current_item = parsed["current_item"]
    if "playlist_title" in parsed:
        task.title = parsed["playlist_title"]
        task.title_resolved = True
    if "title" in parsed:
        if task.kind == TaskKind.SINGLE:
            task.title = parsed["title"]
            task.title_resolved = True
        else:
            task.current_file_title = parsed["title"]
            if not task.title:
                task.title = parsed["title"]


def finalize_task_state(
    task: DownloadTask,
    reason: str | None,
    returncode: int,
    last_error: str,
) -> None:
    """Apply final task status without clobbering newer user transitions (lock held)."""
    task.speed = ""
    task.eta = ""
    if reason == "pause":
        if task.status in (TaskStatus.DOWNLOADING, TaskStatus.PAUSED):
            task.status = TaskStatus.PAUSED
            task.stage = "paused"
    elif reason == "stop":
        if task.status in (TaskStatus.DOWNLOADING, TaskStatus.STOPPED):
            task.status = TaskStatus.STOPPED
            task.progress_percent = 0.0
            task.stage = ""
    elif reason == "preempt":
        if task.status == TaskStatus.DOWNLOADING:
            task.status = TaskStatus.QUEUED
            task.stage = "queued"
    elif reason == "shutdown":
        if task.status == TaskStatus.DOWNLOADING:
            task.status = TaskStatus.PAUSED
            task.stage = "paused"
    elif task.status == TaskStatus.DOWNLOADING:
        if returncode == 0:
            task.status = TaskStatus.COMPLETED
            task.progress_percent = 100.0
            task.stage = "completed"
        else:
            task.status = TaskStatus.FAILED
            task.stage = "failed"
            task.error_message = last_error or f"Exit code {returncode}"


class QueueProcessRunner:
    """Runs metadata pre-fetch threads and active yt-dlp download subprocesses."""

    def __init__(
        self,
        popen_fn: Callable[[list[str]], subprocess.Popen],
        terminate_fn: Callable[[subprocess.Popen | None], None],
        download_cmd_builder: Callable[..., list[str]],
        prefetch_cmd_builder: Callable[..., list[str]],
        prefetch_timeout: float = 30.0,
    ) -> None:
        self._popen_fn = popen_fn
        self._terminate_fn = terminate_fn
        self._download_cmd_builder = download_cmd_builder
        self._prefetch_cmd_builder = prefetch_cmd_builder
        self._prefetch_timeout = prefetch_timeout
        self._prefetch_semaphore = threading.Semaphore(2)

    def terminate(self, proc: subprocess.Popen | None) -> None:
        if proc is not None:
            self._terminate_fn(proc)

    def start_prefetch(self, manager: Any, task_id: int) -> None:
        worker = threading.Thread(
            target=self._run_prefetch,
            args=(manager, task_id),
            name=f"easy-ytdlp-prefetch-{task_id}",
            daemon=True,
        )
        worker.start()

    def _run_prefetch(self, manager: Any, task_id: int) -> None:
        self._prefetch_semaphore.acquire()
        timer: threading.Timer | None = None
        proc: subprocess.Popen | None = None
        resolved_title = ""
        try:
            spec = manager._prepare_prefetch_cmd(task_id)
            if spec is None:
                return
            url, kind_val, profile_id = spec
            cmd = self._prefetch_cmd_builder(url, kind_val, profile_id=profile_id)
            proc = self._popen_fn(cmd)
            if not manager._register_prefetch_proc(task_id, proc):
                self.terminate(proc)
                return
            timer = threading.Timer(self._prefetch_timeout, self.terminate, args=(proc,))
            timer.daemon = True
            timer.start()
            resolved_title = read_prefetch_title(proc)
            wait_process_quietly(proc)
        except Exception:
            self.terminate(proc)
        finally:
            if timer is not None:
                timer.cancel()
            manager._finish_prefetch(task_id, resolved_title)
            self._prefetch_semaphore.release()

    def execute_task(self, manager: Any, task_id: int) -> None:
        prefetch_proc, cmd_args = manager._claim_task_for_download(task_id)
        if cmd_args is None:
            return
        self.terminate(prefetch_proc)
        if not manager._confirm_still_claimed(task_id):
            return
        proc = self._launch_download(manager, task_id, cmd_args)
        if proc is None:
            return
        last_error = self._consume_output(manager, task_id, proc)
        returncode = wait_process_quietly(proc)
        manager._finalize_active_task(task_id, returncode, last_error)

    def _launch_download(
        self, manager: Any, task_id: int, cmd_args: dict
    ) -> subprocess.Popen | None:
        try:
            cmd = self._download_cmd_builder(**cmd_args)
            proc = self._popen_fn(cmd)
        except Exception as exc:
            manager._finalize_active_task(task_id, -1, str(exc))
            return None
        if not manager._register_active_proc(task_id, proc):
            self.terminate(proc)
            return None
        return proc

    def _consume_output(
        self, manager: Any, task_id: int, proc: subprocess.Popen
    ) -> str:
        last_error = ""
        if proc.stdout is not None:
            for raw_line in proc.stdout:
                parsed = parse_ytdlp_line(raw_line)
                if not parsed:
                    continue
                if "error" in parsed:
                    last_error = parsed["error"]
                manager._on_parsed_line(task_id, parsed)
        return last_error
