"""Background download queue manager with metadata pre-download."""
import subprocess
import threading
from typing import Callable

from .downloader import (
    build_download_cmd,
    build_prefetch_cmd,
    popen_utf8,
    terminate_process_tree,
)
from .i18n import t
from .queue_models import (
    DownloadTask,
    QueueSummary,
    TaskKind,
    TaskStatus,
    build_queue_summary,
    is_runnable_status as _is_runnable,
    is_unfinished_status as _is_unfinished,
)
from .queue_runner import QueueProcessRunner, apply_parsed_output, finalize_task_state


class DownloadQueueManager:
    """Thread-safe sequential download queue with non-head title pre-fetching."""

    def __init__(
        self, popen_fn: Callable[[list[str]], subprocess.Popen] = popen_utf8,
        terminate_fn: Callable[[subprocess.Popen | None], None] = terminate_process_tree,
        download_cmd_builder: Callable[..., list[str]] = build_download_cmd,
        prefetch_cmd_builder: Callable[..., list[str]] = build_prefetch_cmd,
        prefetch_timeout: float = 30.0,
    ) -> None:
        self._runner = QueueProcessRunner(
            popen_fn=popen_fn, terminate_fn=terminate_fn,
            download_cmd_builder=download_cmd_builder,
            prefetch_cmd_builder=prefetch_cmd_builder,
            prefetch_timeout=prefetch_timeout,
        )
        self._lock = threading.RLock()
        self._tasks: list[DownloadTask] = []
        self._next_id = 1
        self._active_proc: subprocess.Popen | None = None
        self._active_task_id: int | None = None
        self._active_cancel_reason: str | None = None
        self._prefetch_procs: dict[int, subprocess.Popen] = {}
        self._prefetch_cancelled: set[int] = set()
        self._wakeup = threading.Event()
        self._shutdown_flag = False
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="easy-ytdlp-queue-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    # ── public queries ───────────────────────────────────────────────────────

    def list_tasks(self) -> list[DownloadTask]:
        with self._lock:
            return [task.clone() for task in self._tasks]

    def get_summary(self) -> QueueSummary:
        with self._lock:
            return build_queue_summary(self._tasks)

    def has_unfinished_tasks(self) -> bool:
        with self._lock:
            return any(_is_unfinished(task.status) for task in self._tasks)

    # ── enqueue & queue operations ───────────────────────────────────────────

    def enqueue(
        self, url: str, kind: TaskKind | str, keep_audio: bool = False,
        start_index: int | None = None, end_index: int | None = None,
        items_spec: str | None = None, profile_id: str | None = None,
        output_root: str | None = None,
    ) -> DownloadTask:
        task_kind = kind if isinstance(kind, TaskKind) else TaskKind(kind)
        with self._lock:
            has_head = any(_is_unfinished(item.status) for item in self._tasks)
            task = DownloadTask(
                id=self._next_id, url=url, kind=task_kind, keep_audio=keep_audio,
                start_index=start_index, end_index=end_index, items_spec=items_spec,
                profile_id=profile_id, output_root=output_root,
                status=TaskStatus.PREFETCHING if has_head else TaskStatus.QUEUED,
                stage="prefetching" if has_head else "queued",
            )
            self._next_id += 1
            self._tasks.append(task)
            snapshot = task.clone()
            if has_head:
                self._prefetch_cancelled.discard(task.id)
                self._runner.start_prefetch(self, task.id)
            else:
                self._wakeup.set()
            return snapshot

    def move_task(self, from_pos: int, to_pos: int) -> tuple[bool, str]:
        with self._lock:
            n = len(self._tasks)
            if n == 0 or not (1 <= from_pos <= n) or not (1 <= to_pos <= n):
                return False, t("queue_invalid_pos")
            if from_pos == to_pos:
                return True, t("queue_order_unchanged")
            moved = self._tasks.pop(from_pos - 1)
            self._tasks.insert(to_pos - 1, moved)
            to_terminate = self._maybe_preempt_active()
            self._wakeup.set()
            name = moved.display_name
        self._runner.terminate(to_terminate)
        return True, t("queue_moved", name=name, pos=to_pos)

    def pause_task(self, pos: int) -> tuple[bool, str]:
        with self._lock:
            task = self._task_at(pos)
            if task is None:
                return False, t("queue_invalid_pos")
            if not _is_unfinished(task.status):
                return False, t("queue_cannot_pause", name=task.display_name)
            to_terminate = self._mark_paused_locked(task)
            name = task.display_name
        self._runner.terminate(to_terminate)
        return True, t("queue_paused", name=name)

    def pause_all(self) -> int:
        procs: list[subprocess.Popen] = []
        count = 0
        with self._lock:
            for task in self._tasks:
                if _is_unfinished(task.status):
                    proc = self._mark_paused_locked(task)
                    if proc is not None:
                        procs.append(proc)
                    count += 1
        for proc in procs:
            self._runner.terminate(proc)
        return count

    def resume_task(self, pos: int) -> tuple[bool, str]:
        with self._lock:
            task = self._task_at(pos)
            if task is None:
                return False, t("queue_invalid_pos")
            if task.status not in (TaskStatus.PAUSED, TaskStatus.STOPPED, TaskStatus.FAILED):
                return False, t("queue_cannot_resume", name=task.display_name)
            self._mark_resumed_locked(task)
            name = task.display_name
        return True, t("queue_resumed", name=name)

    def resume_all(self) -> int:
        count = 0
        with self._lock:
            for task in self._tasks:
                if task.status in (TaskStatus.PAUSED, TaskStatus.STOPPED, TaskStatus.FAILED):
                    self._mark_resumed_locked(task)
                    count += 1
        return count

    def stop_task(self, pos: int) -> tuple[bool, str]:
        to_terminate: subprocess.Popen | None = None
        with self._lock:
            task = self._task_at(pos)
            if task is None:
                return False, t("queue_invalid_pos")
            if task.status == TaskStatus.DOWNLOADING and self._active_task_id == task.id:
                self._active_cancel_reason = "stop"
                to_terminate = self._active_proc
            elif task.status == TaskStatus.PREFETCHING:
                to_terminate = self._pop_prefetch_to_cancel(task.id)
            task.status = TaskStatus.STOPPED
            task.progress_percent = 0.0
            task.speed = task.eta = task.stage = ""
            task.current_item = task.current_file_title = ""
            self._wakeup.set()
            name = task.display_name
        self._runner.terminate(to_terminate)
        return True, t("queue_stopped", name=name)

    def delete_task(self, pos: int) -> tuple[bool, str]:
        with self._lock:
            task = self._task_at(pos)
            if task is None:
                return False, t("queue_invalid_pos")
            if task.status == TaskStatus.DOWNLOADING and self._active_task_id == task.id:
                self._active_cancel_reason = "delete"
                to_terminate = self._active_proc
            else:
                to_terminate = self._pop_prefetch_to_cancel(task.id)
            self._tasks.remove(task)
            self._wakeup.set()
            name = task.display_name
        self._runner.terminate(to_terminate)
        return True, t("queue_deleted", name=name)

    def clear_completed(self) -> int:
        with self._lock:
            before = len(self._tasks)
            self._tasks = [task for task in self._tasks if task.status != TaskStatus.COMPLETED]
            return before - len(self._tasks)

    def shutdown(self) -> None:
        procs: list[subprocess.Popen] = []
        with self._lock:
            self._shutdown_flag = True
            if self._active_proc is not None:
                self._active_cancel_reason = "shutdown"
                procs.append(self._active_proc)
            for tid, proc in list(self._prefetch_procs.items()):
                self._prefetch_cancelled.add(tid)
                procs.append(proc)
            self._prefetch_procs.clear()
            self._wakeup.set()
        for proc in procs:
            self._runner.terminate(proc)
        if self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=2.0)

    # ── scheduler & runner hooks ─────────────────────────────────────────────

    def _scheduler_loop(self) -> None:
        while True:
            task_id = self._pick_next_task()
            if task_id is None:
                with self._lock:
                    if self._shutdown_flag:
                        return
                self._wakeup.wait(timeout=0.5)
                self._wakeup.clear()
                continue
            self._runner.execute_task(self, task_id)

    def _pick_next_task(self) -> int | None:
        with self._lock:
            if self._shutdown_flag or self._active_task_id is not None:
                return None
            return next((item.id for item in self._tasks if _is_runnable(item.status)), None)

    def _prepare_prefetch_cmd(self, task_id: int) -> tuple[str, str, str | None] | None:
        with self._lock:
            task = self._find_by_id(task_id)
            if not self._prefetch_allowed_locked(task_id, task):
                return None
            assert task is not None
            return task.url, task.kind.value, task.profile_id

    def _register_prefetch_proc(self, task_id: int, proc: subprocess.Popen) -> bool:
        with self._lock:
            task = self._find_by_id(task_id)
            if not self._prefetch_allowed_locked(task_id, task):
                return False
            self._prefetch_procs[task_id] = proc
            return True

    def _finish_prefetch(self, task_id: int, resolved_title: str) -> None:
        with self._lock:
            self._prefetch_procs.pop(task_id, None)
            if task_id in self._prefetch_cancelled:
                self._prefetch_cancelled.discard(task_id)
                return
            task = self._find_by_id(task_id)
            if task is not None and task.status == TaskStatus.PREFETCHING:
                if resolved_title:
                    task.title = resolved_title
                    task.title_resolved = True
                task.status = TaskStatus.QUEUED
                task.stage = "queued"
                self._wakeup.set()

    def _claim_task_for_download(
        self, task_id: int
    ) -> tuple[subprocess.Popen | None, dict | None]:
        with self._lock:
            task = self._find_by_id(task_id)
            if self._shutdown_flag or task is None or not _is_runnable(task.status):
                return None, None
            prefetch_proc = (
                self._pop_prefetch_to_cancel(task.id)
                if task.status == TaskStatus.PREFETCHING
                else None
            )
            task.status = TaskStatus.DOWNLOADING
            task.stage = "downloading"
            task.speed = task.eta = task.error_message = ""
            self._active_task_id = task_id
            self._active_cancel_reason = None
            return prefetch_proc, {
                "url": task.url,
                "kind": task.kind.value,
                "keep_audio": task.keep_audio,
                "start": task.start_index,
                "end": task.end_index,
                "items": task.items_spec,
                "profile_id": task.profile_id,
                "output_root": task.output_root,
            }

    def _confirm_still_claimed(self, task_id: int) -> bool:
        with self._lock:
            if self._shutdown_flag or self._active_cancel_reason is not None:
                self._finalize_active_task(task_id, -1, "")
                return False
            return self._active_task_id == task_id

    def _register_active_proc(self, task_id: int, proc: subprocess.Popen) -> bool:
        with self._lock:
            if (
                self._shutdown_flag
                or self._active_cancel_reason is not None
                or self._active_task_id != task_id
            ):
                self._finalize_active_task(task_id, -1, "")
                return False
            self._active_proc = proc
            return True

    def _on_parsed_line(self, task_id: int, parsed: dict) -> None:
        with self._lock:
            task = self._find_by_id(task_id)
            if task is not None and task.status == TaskStatus.DOWNLOADING:
                apply_parsed_output(task, parsed)

    def _finalize_active_task(self, task_id: int, returncode: int, last_error: str) -> None:
        with self._lock:
            reason = None
            if self._active_task_id == task_id:
                self._active_proc = None
                self._active_task_id = None
                reason = self._active_cancel_reason
                self._active_cancel_reason = None
            task = self._find_by_id(task_id)
            if reason == "delete" or task is None:
                self._wakeup.set()
                return
            finalize_task_state(task, reason, returncode, last_error)
            self._wakeup.set()

    # ── internal helpers ─────────────────────────────────────────────────────

    def _prefetch_allowed_locked(self, task_id: int, task: DownloadTask | None) -> bool:
        if (
            self._shutdown_flag
            or task is None
            or task_id in self._prefetch_cancelled
            or task.status != TaskStatus.PREFETCHING
        ):
            self._prefetch_cancelled.discard(task_id)
            return False
        return True

    def _find_by_id(self, task_id: int) -> DownloadTask | None:
        return next((task for task in self._tasks if task.id == task_id), None)

    def _task_at(self, pos: int) -> DownloadTask | None:
        return self._tasks[pos - 1] if 1 <= pos <= len(self._tasks) else None

    def _pop_prefetch_to_cancel(self, task_id: int) -> subprocess.Popen | None:
        self._prefetch_cancelled.add(task_id)
        return self._prefetch_procs.pop(task_id, None)

    def _maybe_preempt_active(self) -> subprocess.Popen | None:
        if self._active_task_id is None:
            return None
        active_idx = next(
            (i for i, item in enumerate(self._tasks) if item.id == self._active_task_id),
            None,
        )
        if active_idx is not None and any(_is_runnable(t.status) for t in self._tasks[:active_idx]):
            self._active_cancel_reason = "preempt"
            return self._active_proc
        return None

    def _mark_paused_locked(self, task: DownloadTask) -> subprocess.Popen | None:
        proc: subprocess.Popen | None = None
        if task.status == TaskStatus.DOWNLOADING and self._active_task_id == task.id:
            self._active_cancel_reason = "pause"
            proc = self._active_proc
        elif task.status == TaskStatus.PREFETCHING:
            proc = self._pop_prefetch_to_cancel(task.id)
        task.status = TaskStatus.PAUSED
        task.speed = task.eta = ""
        task.stage = "paused"
        self._wakeup.set()
        return proc

    def _mark_resumed_locked(self, task: DownloadTask) -> None:
        if task.status in (TaskStatus.STOPPED, TaskStatus.FAILED):
            task.progress_percent = 0.0
            task.error_message = task.current_item = task.current_file_title = ""
        other_active = any(item.id != task.id and _is_unfinished(item.status) for item in self._tasks)
        if not task.title_resolved and other_active:
            task.status = TaskStatus.PREFETCHING
            task.stage = "prefetching"
            self._prefetch_cancelled.discard(task.id)
            self._runner.start_prefetch(self, task.id)
        else:
            task.status = TaskStatus.QUEUED
            task.stage = "queued"
            self._wakeup.set()
